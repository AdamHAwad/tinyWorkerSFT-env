"""Bounded batches with stable ordering, isolated splits, and reproducible local receipts."""

from __future__ import annotations

import re
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from .catalog import Catalog
from .common import digest, encode
from .discovery import Discovery
from .episode import run_episode
from .intake import normalized
from .quality import assess
from .requests import FAMILIES, instructions, request
from .teacher import FixtureTeacher
from .trace import assistant_turns, project
from .world import build_world, profile

SCHEMA = "workspace-synthetic-review/v1"
OUTPUTS = ("trajectories.jsonl", "validation.jsonl", "review.jsonl", "holds.jsonl", "tools.jsonl")


@dataclass(frozen=True)
class Plan:
    start: int = 0
    count: int = 10
    family: str = "all"
    discovery: str = "fixture"

    def __post_init__(self):
        if (
            type(self.start) is not int
            or type(self.count) is not int
            or self.start < 0
            or self.count < 1
            or self.start + self.count > 500
        ):
            raise ValueError("Select a non-empty interval inside profiles 0 through 499.")
        if self.family not in (*FAMILIES, "all") or self.discovery not in ("pi", "fixture"):
            raise ValueError("Unsupported batch plan.")


class Stream:
    def __init__(self, file: BinaryIO | None):
        self.file = file
        self.hash = sha256()
        self.rows = 0

    def emit(self, row: dict):
        data = (encode(row) + "\n").encode()
        self.hash.update(data)
        self.rows += 1
        if self.file:
            self.file.write(data)

    def receipt(self) -> dict:
        return {"sha256": self.hash.hexdigest(), "rows": self.rows}


def output_path(here: Path, name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", name):
        raise ValueError("Use a new run name of 1 to 48 letters, digits, hyphens or underscores.")
    path = here / "runs" / name
    if path.resolve() != path:
        raise ValueError("Run paths cannot use symlinks.")
    return path


async def generate(
    plan: Plan, catalog: Catalog, discovery: Discovery, baseline: dict, dest: Path | None = None
) -> dict:
    if dest:
        dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    with ExitStack() as stack:
        streams = {
            name: Stream(stack.enter_context((dest / name).open("xb")) if dest else None)
            for name in OUTPUTS
        }
        counts = Counter()
        coverage = {
            k: Counter() for k in ("role", "zone", "account", "style", "split", "stock_status")
        }
        usage, reasons = Counter(), Counter()
        seen, loaded = set(), set()
        definitions = {"tool_search": discovery.definition}
        definitions.update({name: catalog.declaration(name) for name in catalog.tools})
        families = FAMILIES if plan.family == "all" else (plan.family,)
        for index in range(plan.start, plan.start + plan.count):
            p = profile(index)
            for key, hist in coverage.items():
                hist[getattr(p, key)] += 1
            requests = [request(p, family) for family in families]
            base = build_world(p, tuple(t for req in requests for t in req.turns))
            before = base.snapshot()
            ws_digest = digest(before)
            for req in requests:
                opening = normalized(req.opening)
                if opening in seen:
                    raise ValueError("Duplicate request across this batch.")
                seen.add(opening)
                world = base.clone()
                log = await run_episode(
                    catalog, discovery, world, req, instructions(p), FixtureTeacher()
                )
                check = assess(p, req, before, world, log)
                item_id = digest(
                    [SCHEMA, req.fingerprint, ws_digest, discovery.mode, baseline["served"]]
                )
                counts["attempts"] += 1
                counts["calls_including_search"] += log.calls
                counts["outcome_ok"] += int(not check.outcome)
                if not check.eligible:
                    counts["held"] += 1
                    reasons.update(check.trajectory + check.outcome)
                    streams["holds.jsonl"].emit({"id": item_id, **asdict(check)})
                    continue
                counts["eligible_" + req.split] += 1
                counts["multi_turn"] += int(len(req.turns) > 1)
                usage.update(a.qualified_name for a in world.audit_log)
                loaded.update(name for names in log.exposed.values() for name in names)
                record = {
                    "id": item_id,
                    "schema": SCHEMA,
                    "request_sha256": req.fingerprint,
                    "origin": req.source,
                    "profile": p.key,
                    "split": req.split,
                    "family": req.family,
                    "wording": req.wording,
                    "before": ws_digest,
                    "after": digest(world.snapshot()),
                    "discovery": discovery.mode,
                    "actor": "scripted-visible-inputs/v1",
                    "contract": baseline["served"],
                    "messages": log.messages,
                    "load_after_result": log.exposed,
                }
                if req.split == "validation":
                    streams["validation.jsonl"].emit(record)
                else:
                    streams["trajectories.jsonl"].emit(record)
                    view = project(log)
                    counts["assistant_targets"] += len(assistant_turns(view, definitions))
                    streams["review.jsonl"].emit({"id": item_id, **view})
        streams["tools.jsonl"].emit(discovery.definition)
        for name in sorted(loaded):
            streams["tools.jsonl"].emit(catalog.declaration(name))
        manifest = {
            "schema": SCHEMA,
            "status": "synthetic_review_only",
            "base": baseline["base"],
            "contract": baseline["served"],
            "plan": asdict(plan),
            "counts": dict(counts),
            "coverage": coverage,
            "tool_calls": usage,
            "hold_reasons": reasons,
            "files": {name: stream.receipt() for name, stream in streams.items()},
        }
    if dest:
        # Manifest is the completion marker. A partially written run cannot be replayed as complete.
        with (dest / "manifest.json").open("xb") as f:
            f.write((encode(manifest) + "\n").encode())
    return manifest


def read_receipt(root: Path) -> tuple[Plan, dict]:
    """Only validate outputs under an explicit local run. Never load a transcript as input."""
    import json

    files = {p.name for p in root.iterdir()}
    if files != {*OUTPUTS, "manifest.json"}:
        raise ValueError("Incomplete run or unexpected output files.")
    for name in files:
        if (
            (root / name).is_symlink()
            or not (root / name).is_file()
            or (root / name).stat().st_nlink != 1
        ):
            raise ValueError("Unsafe run file.")
    if (root / "manifest.json").stat().st_size > 65536:
        raise ValueError("Invalid receipt.")
    receipt = json.loads((root / "manifest.json").read_bytes())
    if not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA:
        raise ValueError("Unexpected run schema.")
    try:
        plan = Plan(**receipt["plan"])
        for name in OUTPUTS:
            with (root / name).open("rb") as f:
                h = sha256()
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(block)
            if receipt["files"][name]["sha256"] != h.hexdigest():
                raise ValueError(f"File changed since generation: {name}")
    except (TypeError, KeyError) as exc:
        raise ValueError("Incomplete receipt.") from exc
    return plan, receipt
