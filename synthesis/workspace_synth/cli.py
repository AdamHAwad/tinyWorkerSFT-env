"""Commands for the local synthesis workspace."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import unittest
from contextlib import closing
from pathlib import Path

from .batch import Plan, generate, output_path, read_receipt
from .catalog import Catalog
from .common import encode
from .discovery import Discovery, PiDiscovery
from .episode import run_episode
from .quality import assess
from .requests import FAMILIES, instructions, request
from .teacher import FixtureTeacher
from .trace import from_pi_events
from .world import build_world, profile


async def example(args, catalog: Catalog, discovery: Discovery) -> int:
    """Human-readable view of one newly authored example. Does not open any saved trace."""
    p = profile(args.profile)
    req = request(p, args.family)
    world = build_world(p, req.turns)
    initial = world.snapshot()
    log = await run_episode(catalog, discovery, world, req, instructions(p), FixtureTeacher())
    review = assess(p, req, initial, world, log)
    print(f"Synthetic {p.split} example   {p.role}   {p.zone}   {discovery.mode}")
    for n, message in enumerate(log.messages):
        role = message["role"]
        if role in {"system", "user"}:
            text = message["content"]
        else:
            block = message["content"][0]
            if block["type"] == "toolCall":
                text = f"{block['id']}  {block['name']}  {encode(block['arguments'])}"
            elif role == "toolResult":
                body = block["text"]
                if not args.full and len(body) > 145:
                    body = body[:140] + " [...]"
                text = f"{message['toolCallId']}  {body}"
            else:
                text = block["text"]
        print(f"{n:02}  {role:<11}  {text}")
    print(f"Outcome   {review.outcome or 'pass'}")
    print(f"Trajectory   {review.trajectory or 'pass'}")
    return int(not review.eligible)


async def execute(args: argparse.Namespace, here: Path, baseline: dict) -> int:
    timer = time.perf_counter()
    original = dest = None
    if args.action == "replay":
        plan, original = read_receipt(output_path(here, args.name))
    elif args.action == "demo":
        plan = Plan(args.start, args.count, args.family, args.discovery)
        dest = output_path(here, args.save) if args.save else None
    else:
        plan = Plan(discovery=args.discovery)
    catalog = await Catalog.load(baseline)
    with closing((PiDiscovery if plan.discovery == "pi" else Discovery)(catalog)) as discovery:
        if args.action == "example":
            return await example(args, catalog, discovery)
        if args.action == "doctor":
            report = await catalog.doctor()
            if isinstance(discovery, PiDiscovery):
                declarations = {name: catalog.declaration(name) for name in catalog.tools}
                declarations["tool_search"] = discovery.definition
                p = profile(72)
                world = build_world(p)
                for family in FAMILIES:
                    log = await run_episode(
                        catalog,
                        discovery,
                        world.clone(),
                        request(p, family),
                        instructions(p),
                        FixtureTeacher(),
                    )
                    events = discovery.probe(log.messages)
                    if log != from_pi_events(instructions(p), events, declarations):
                        raise ValueError(f"Pi changed the synthetic interaction for {family}.")
                report["pi_core_round_trips"] = len(FAMILIES)
            misses = {}
            for query, name in discovery.index.items():
                hit = discovery.search({"query": query, "limit": 1}, ()).loaded
                if hit != (name,):
                    misses[query] = list(hit)
            report.update(
                base=baseline["base"], discovery=discovery.mode, search_top_one_misses=misses
            )
            print(json.dumps(report, indent=2))
            return 0
        start = time.perf_counter()
        result = await generate(plan, catalog, discovery, baseline, dest)
        seconds = time.perf_counter() - start
    if original is not None and encode(original) != encode(result):
        raise ValueError("Regeneration differs from the recorded plan, batch or file digests.")
    print(
        json.dumps(
            {
                "mode": discovery.mode,
                "profiles": plan.count,
                "counts": result["counts"],
                "hold_reasons": result["hold_reasons"],
                "rows": {name: info["rows"] for name, info in result["files"].items()},
                "distinct": {k: len(v) for k, v in result["coverage"].items()},
                "seconds_catalog_and_batch": round(time.perf_counter() - timer, 3),
                "attempts_per_second_after_setup": round(result["counts"]["attempts"] / seconds, 2),
                "run": dest.name if dest else None,
                "replay_match": True if original is not None else None,
            },
            indent=2,
        )
    )
    return 1 if result["counts"].get("held") else 0


def main(here: Path, baseline: dict) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("doctor", help="Check local contract and tool discovery")
    demo = commands.add_parser("demo", help="Generate a synthetic review batch")
    show = commands.add_parser("example", help="Walk through one fresh synthetic interaction")
    show.add_argument("--profile", type=int, default=72)
    show.add_argument("--family", choices=FAMILIES, default="draft")
    show.add_argument("--full", action="store_true", help="Show unabridged tool results")
    for command in (check, demo, show):
        command.add_argument("--discovery", choices=("fixture", "pi"), default="fixture")
    demo.add_argument("--start", type=int, default=0)
    demo.add_argument("--count", type=int, default=10)
    demo.add_argument("--family", choices=(*FAMILIES, "all"), default="all")
    demo.add_argument("--save", metavar="NAME", help="Create a new run under synthesis/runs/")
    replay = commands.add_parser("replay", help="Regenerate a saved batch and compare file digests")
    replay.add_argument("name")
    commands.add_parser("test", help="Run only the independent synthetic tests")
    args = parser.parse_args()
    if args.action == "test":
        tests = unittest.defaultTestLoader.discover(str(here / "tests"))
        if not tests.countTestCases():
            raise ValueError("No synthetic tests found.")
        return int(not unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful())
    return asyncio.run(execute(args, here, baseline))
