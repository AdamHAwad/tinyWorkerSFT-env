"""Select exactly the shared runtime files needed by this local fixture runner."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import sysconfig
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SERVICES = ("calendar", "chat", "docs", "drive", "gmail", "people", "sheets", "slides", "tasks")
RUNTIME = {
    "contract/servers.json",
    *(f"contract/tools/{s}.json" for s in SERVICES),
    *(f"contract/trim/{s}.json" for s in ("docs", "sheets", "slides")),
    *(f"src/tweval/{s}.py" for s in ("__init__", "contract", "ids", "state", "worlds")),
    *(f"src/tweval/mock/{s}.py" for s in ("__init__", "_helpers", "app", "core", *SERVICES)),
}


def check_baseline() -> dict:
    baseline = json.loads((HERE / "baseline.json").read_text(encoding="utf-8"))
    if set(baseline["sha256"]) != RUNTIME:
        raise ValueError("Unexpected runtime dependency list.")
    for rel, expected in baseline["sha256"].items():
        path = ROOT / rel
        if (
            not path.is_file()
            or path.resolve() != path
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError(f"Missing or changed shared dependency {rel}. Review the baseline.")
    # Extra trim rules would also change what a model sees.
    for service in SERVICES:
        trim = ROOT / "contract/trim" / f"{service}.json"
        if trim.exists() and str(trim.relative_to(ROOT)) not in baseline["sha256"]:
            raise ValueError("Unexpected trim rule. Review the baseline.")
    return baseline


def guard(event: str, args: tuple) -> None:
    if event in {
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "socket.sendto",
        "os.system",
    }:
        raise PermissionError("This workflow is offline.")
    if event == "open" and isinstance(args[0], str):
        path = Path(args[0])
        if path.name == ".env" or path.name.startswith(".env."):
            raise PermissionError("No dotenv inputs.")
        if (path.is_relative_to(ROOT / "src") or path.is_relative_to(ROOT / "contract")) and str(
            path.relative_to(ROOT)
        ) not in RUNTIME:
            raise PermissionError("Unapproved shared runtime file.")
    if event == "import" and str(args[0]).startswith("tweval."):
        module = args[0].split(".")[1]
        if module not in {"contract", "ids", "state", "worlds", "mock"}:
            raise PermissionError("Module outside synthesis runtime.")


def launch() -> int:
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise ValueError("Start with synthesis/run.")
    if sys.version_info < (3, 11):  # noqa: UP036 - launcher can precede package setup
        raise ValueError("Python 3.11+ required.")
    prefix = str(Path(sys.executable).parent.parent)
    packages = sysconfig.get_path("purelib", vars={"base": prefix, "platbase": prefix})
    # Do not process .pth files or depend on an editable install in this checkout.
    sys.path[:0] = [str(HERE), str(ROOT / "src"), packages]
    sys.addaudithook(guard)
    baseline = check_baseline()
    with tempfile.TemporaryDirectory(prefix="ws-synthetic-") as home:
        os.environ["HOME"] = home
        sys.pycache_prefix = home
        os.chdir(home)
        try:
            from workspace_synth.cli import main

            return main(HERE, baseline)
        finally:
            os.chdir(HERE)


if __name__ == "__main__":
    try:
        raise SystemExit(launch())
    except (ValueError, RuntimeError, OSError, ImportError) as exc:
        print(f"Synthesis stopped. {exc}", file=sys.stderr)
        raise SystemExit(2) from None
