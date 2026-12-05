"""The upstream tool contract: Google's official Workspace MCP servers, captured verbatim.

`contract/servers.json` lists the official servers. `contract/tools/<server>.json` holds each
server's `tools/list` response exactly as Google returned it. The mock is generated from and
tested against these files, and `check_drift` compares them with the live servers so the
snapshot can never go stale silently.

Tool discovery on the official servers is public, so no credentials are needed or sent.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

CONTRACT_DIR = Path(__file__).resolve().parents[2] / "contract"
SERVERS_FILE = CONTRACT_DIR / "servers.json"
TOOLS_DIR = CONTRACT_DIR / "tools"

# The fields of a tool definition that the mock must reproduce exactly.
TOOL_FIELDS = ("name", "description", "inputSchema", "outputSchema", "annotations")

_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "User-Agent": "mcp-schema-probe/1.0",
}


@dataclass(frozen=True)
class Server:
    key: str
    url: str
    self_url: str | None

    @property
    def tool_prefix(self) -> str:
        """The prefix Pi gives this server's tools, e.g. `mcp__gmail__`."""
        return f"mcp__{self.key}__"


def servers() -> list[Server]:
    data = json.loads(SERVERS_FILE.read_text(encoding="utf-8"))
    return [Server(s["key"], s["url"], s.get("self_url")) for s in data["servers"]]


def load_capture(server_key: str) -> dict[str, Any]:
    return json.loads((TOOLS_DIR / f"{server_key}.json").read_text(encoding="utf-8"))


def tools(server_key: str) -> list[dict[str, Any]]:
    """The verbatim tool definitions for one server, in upstream order."""
    return load_capture(server_key)["tools"]


def all_tools() -> dict[str, list[dict[str, Any]]]:
    return {s.key: tools(s.key) for s in servers()}


def qualified_names() -> list[str]:
    """Every tool as `<server>.<tool>`, the identifier used for coverage accounting."""
    return [f"{key}.{t['name']}" for key, ts in all_tools().items() for t in ts]


def _rpc(client: httpx.Client, url: str, method: str) -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}
    if method == "initialize":
        body["params"] = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "mcp-schema-probe", "version": "1.0"},
        }
    response = client.post(url, json=body, headers=_HEADERS)
    response.raise_for_status()
    text = response.text
    # Streamable HTTP servers may answer as a single server-sent event.
    event = re.search(r"^data: (.*)$", text, re.MULTILINE)
    payload = json.loads(event.group(1) if event else text)
    if "error" in payload:
        raise RuntimeError(f"{url} {method} failed: {payload['error']}")
    return payload["result"]


def fetch_live(server: Server, client: httpx.Client) -> dict[str, Any]:
    """Fetch one server's current definition from Google."""
    init = _rpc(client, server.url, "initialize")
    live_tools = _rpc(client, server.url, "tools/list")["tools"]
    approval_gated: list[str] = []
    if server.self_url:
        self_names = {t["name"] for t in _rpc(client, server.self_url, "tools/list")["tools"]}
        approval_gated = [t["name"] for t in live_tools if t["name"] not in self_names]
    return {
        "server": server.key,
        "url": server.url,
        "protocol_version": init.get("protocolVersion"),
        "server_info": init.get("serverInfo"),
        # Tools Google omits from the pre-approved `/mcp/v1self` endpoint.
        "approval_gated": approval_gated,
        "tools": live_tools,
    }


def capture(timeout: float = 30.0) -> dict[str, int]:
    """Overwrite the stored contract with the live one. Returns tool counts per server."""
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    with httpx.Client(timeout=timeout) as client:
        for server in servers():
            live = fetch_live(server, client)
            path = TOOLS_DIR / f"{server.key}.json"
            path.write_text(json.dumps(live, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            counts[server.key] = len(live["tools"])
    return counts


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def contract_hash() -> str:
    """SHA-256 of the stored tool definitions, over exactly the fields the drift check compares.

    Two runs saw the same tools if and only if this value is equal. It is part of the
    environment fingerprint, so adopting a new capture is a visible, deliberate change.
    """
    pinned = {
        key: sorted(
            ({f: tool.get(f) for f in TOOL_FIELDS} for tool in ts), key=lambda tool: tool["name"]
        )
        for key, ts in all_tools().items()
    }
    return hashlib.sha256(_canonical(pinned).encode("utf-8")).hexdigest()


def diff_tools(stored: list[dict[str, Any]], live: list[dict[str, Any]]) -> list[str]:
    """Human-readable differences between two tool lists. Empty means identical."""
    old = {t["name"]: t for t in stored}
    new = {t["name"]: t for t in live}
    problems = [f"added upstream: {name}" for name in sorted(new.keys() - old.keys())]
    problems += [f"removed upstream: {name}" for name in sorted(old.keys() - new.keys())]
    for name in sorted(old.keys() & new.keys()):
        changed = [
            f for f in TOOL_FIELDS if _canonical(old[name].get(f)) != _canonical(new[name].get(f))
        ]
        if changed:
            problems.append(f"changed upstream: {name} ({', '.join(changed)})")
    return problems


def check_drift(timeout: float = 30.0) -> dict[str, list[str]]:
    """Compare the stored contract with Google's live servers. Empty lists mean no drift."""
    report: dict[str, list[str]] = {}
    with httpx.Client(timeout=timeout) as client:
        for server in servers():
            live = fetch_live(server, client)
            report[server.key] = diff_tools(tools(server.key), live["tools"])
    return report
