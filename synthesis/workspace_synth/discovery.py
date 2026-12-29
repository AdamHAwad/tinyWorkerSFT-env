"""Deferred exposure for deterministic fixtures and the optional installed Pi search tool."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
from pathlib import Path

from .catalog import Catalog, Result
from .common import encode


class Discovery:
    """A fixture query is exactly a service followed by the action, with limit one."""

    mode = "fixture"

    def __init__(self, catalog: Catalog):
        self.index = {
            name.replace("mcp__", "", 1).replace("__", " ").replace("_", " "): name
            for name in catalog.tools
        }
        self.definition = {
            "name": "tool_search",
            "description": "Find one tool using the service and action words.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"const": 1}},
                "required": ["query"],
            },
        }

    def search(self, args: dict, active: tuple[str, ...]) -> Result:
        if (
            not isinstance(args.get("query"), str)
            or not args["query"].strip()
            or set(args) - {"query", "limit"}
            or type(args.get("limit", 1)) is not int
            or args.get("limit", 1) != 1
        ):
            return Result("Expected a service and action with limit 1.", True)
        return self.lookup(args, active)

    def lookup(self, args: dict, active: tuple[str, ...]) -> Result:
        name = self.index.get(" ".join(args["query"].casefold().split()))
        if not name or name in active:
            return Result("No matching tools found.")
        return Result(f"Available for the next call: {name}", loaded=(name,))

    def close(self) -> None:
        pass


class PiDiscovery(Discovery):
    """Call the pure JS extension offline. Namespace descriptions are intentionally omitted."""

    mode = "pi-search-1.7.0"

    def __init__(self, catalog: Catalog):
        super().__init__(catalog)
        if not os.getenv("SYNTH_PI") or not os.getenv("SYNTH_NODE"):
            raise ValueError("Pi and Node must already be installed for --discovery pi.")
        package = Path(os.environ["SYNTH_PI"]).resolve().parents[2]
        meta = json.loads((package / "package.json").read_text())
        if (meta["name"], meta["version"]) != ("@earendil-works/pi-coding-agent", "1.7.0"):
            raise ValueError("Only Pi 1.7.0's local search extension was checked.")
        module = package / "dist/extensions/tool-search/tool.js"
        bridge = Path(__file__).resolve().parents[1] / "pi-search.mjs"
        self.proc = subprocess.Popen(
            [
                os.environ["SYNTH_NODE"],
                "--permission",
                f"--allow-fs-read={package}",
                f"--allow-fs-read={bridge}",
                str(bridge),
                str(module),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={"HOME": os.environ["HOME"], "LC_ALL": "C", "TZ": "UTC"},
        )
        self.cache: dict[tuple, Result] = {}
        try:
            self.definition = self._ask(
                {
                    "tools": [
                        {
                            "name": name,
                            "description": spec["description"],
                            "parameters": spec["inputSchema"],
                            "namespace": {"name": name.rsplit("__", 1)[0]},
                            "exposure": "deferred",
                        }
                        for name, spec in catalog.definitions.items()
                    ]
                }
            )
        except BaseException:
            self.close()
            raise

    def _ask(self, value: dict) -> dict:
        self.proc.stdin.write(encode(value) + "\n")
        self.proc.stdin.flush()
        with selectors.DefaultSelector() as sel:
            sel.register(self.proc.stdout, selectors.EVENT_READ)
            if not sel.select(timeout=20):
                raise RuntimeError("Pi search timed out.")
            line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("The Pi extension exited. Check the installed Node and Pi versions.")
        return json.loads(line)

    def lookup(self, args: dict, active: tuple[str, ...]) -> Result:
        key = (encode(args), active)
        if key not in self.cache:
            data = self._ask({"args": args, "active": active})
            self.cache[key] = Result(data["text"], loaded=tuple(data["loaded"]))
        return self.cache[key]

    def probe(self, messages: list[dict]) -> list[dict]:
        return self._ask({"probe": messages})["events"]

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait()
        finally:
            self.proc.stdout.close()
