"""The tool contract: what Google's Workspace MCP servers offer, and what the model is shown.

Two layers, kept apart on purpose.

**Upstream.** `contract/servers.json` lists Google's official servers. `contract/tools/<server>.json`
holds each server's `tools/list` response exactly as Google returned it. `check_drift` compares
those files with the live servers, so the copy can never go stale silently.

**Served.** Three of Google's tools are an entire editing API squeezed into one description:
the tool that edits a Doc documents 48 kinds of request and runs to about 9,600 tokens, a
seventh of a small model's context. `served_tools` shortens those, and that result is what the
mock serves, what the environment fingerprint covers, and what the trimming proxy
(`tweval.proxy`) puts in front of a model talking to Google's real servers. One function,
`apply_trim`, does the shortening for all three, so training, testing, and real use cannot see
different text.

A trim deletes. It never rewrites.

- A trim is a rule, not text: `contract/trim/<server>.json` names, for a tool, the request types
  to keep in full. Every other request type keeps Google's first line (its name and what it
  does) and loses its field list. One fixed sentence, `TRIM_NOTE`, says so.
- So every line the model reads is a line Google wrote, in Google's order. Nothing is
  paraphrased, abbreviated, or put into a notation of ours. An earlier version rewrote the
  descriptions into a compact notation; reviewers found it faithful, and the small model
  misread it badly (it copied a placeholder word from the legend into its requests).
- Because the rule is applied to whatever text Google currently serves, a reworded description
  needs no new trim. A rule only goes stale if Google removes or renames a request type it
  names, and `trim_problems` reports that.
- Names, types, inputs, and structure are never touched, so a call that is valid against the
  served definition is valid against Google's, and the other way round.
- Every served tool must fit `TOOL_BUDGET_CHARS`.

Tool discovery on the official servers is public, so no credentials are needed or sent.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

CONTRACT_DIR = Path(__file__).resolve().parents[2] / "contract"
SERVERS_FILE = CONTRACT_DIR / "servers.json"
TOOLS_DIR = CONTRACT_DIR / "tools"
TRIM_DIR = CONTRACT_DIR / "trim"

# The most one tool may put in front of the model: its description plus its input definition,
# in characters. About 4,000 tokens, about 6% of the small model's 65,536-token context.
# Characters, not tokens, so the rule does not depend on any one model's tokenizer.
TOOL_BUDGET_CHARS = 16_000

# The one sentence a trim adds, placed just before the list of request types.
TRIM_NOTE = (
    "Only the request types that show a Schema below are documented here. "
    "The others are listed by name only; their fields are not shown."
)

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


def not_adopted() -> list[dict[str, str]]:
    """Official servers that exist but are deliberately left out, each with the reason."""
    data = json.loads(SERVERS_FILE.read_text(encoding="utf-8"))
    return list(data.get("not_adopted", []))


def watch_not_adopted(timeout: float = 30.0) -> dict[str, list[str] | None]:
    """The tools each left-out server lists publicly today, or None if it lists none.

    Whether Google has made a server generally available cannot be read from the server
    itself; that takes a look at Google's reference page. What this can show is that a
    preview server has started to publish tools, or has changed them, which is the prompt to
    go and look.
    """
    seen: dict[str, list[str] | None] = {}
    with httpx.Client(timeout=timeout) as client:
        for entry in not_adopted():
            try:
                listed = _rpc(client, entry["url"], "tools/list").get("tools") or []
            except (httpx.HTTPError, KeyError, ValueError):
                listed = []
            seen[entry["key"]] = sorted(tool["name"] for tool in listed) or None
    return seen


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


class TrimError(ValueError):
    """A trim rule that does not fit the definitions it is applied to."""


def model_facing_chars(tool: dict[str, Any]) -> int:
    """How much of a tool definition the model reads: the description and the input definition."""
    return len(tool.get("description") or "") + len(_canonical(tool.get("inputSchema") or {}))


_REQUEST_START = re.compile(r"^- `([A-Za-z][A-Za-z0-9_]*)`")


@dataclass(frozen=True)
class RequestList:
    """A description that documents a list of request types, split into its parts.

    Google writes these as an opening paragraph, then one block per request type (a line
    ``- `name`: what it does.`` followed by indented lines giving its fields), then sometimes
    closing notes.
    """

    preamble: tuple[str, ...]
    blocks: tuple[tuple[str, tuple[str, ...]], ...]
    tail: tuple[str, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.blocks)


def split_request_list(description: str) -> RequestList:
    """Split a description into opening text, one block per request type, and closing notes."""
    lines = description.split("\n")
    starts = [i for i, line in enumerate(lines) if _REQUEST_START.match(line)]
    if not starts:
        raise TrimError("the description does not contain a list of request types")
    blocks: list[tuple[str, tuple[str, ...]]] = []
    tail_at = len(lines)
    for begin, until in zip(starts, [*starts[1:], len(lines)], strict=True):
        chunk = lines[begin:until]
        if until == len(lines):
            # The last block ends at the first line that is not part of its indented fields.
            end = next(
                (i for i, line in enumerate(chunk) if i and line.strip() and line[0] != " "),
                len(chunk),
            )
            while end > 1 and not chunk[end - 1].strip():
                end -= 1
            tail_at, chunk = begin + end, chunk[:end]
        name = _REQUEST_START.match(chunk[0]).group(1)  # type: ignore[union-attr]
        blocks.append((name, tuple(chunk)))
    return RequestList(tuple(lines[: starts[0]]), tuple(blocks), tuple(lines[tail_at:]))


def trim_request_list(description: str, describe_in_full: Iterable[str]) -> str:
    """Keep the named request types as Google wrote them and cut the rest to their first line.

    Raises `TrimError` if a named request type is not in the description. If every request
    type is named, the description is returned unchanged.
    """
    parts = split_request_list(description)
    keep = set(describe_in_full)
    unknown = sorted(keep - set(parts.names))
    if unknown:
        raise TrimError(f"request types that the description does not list: {unknown}")
    if keep == set(parts.names):
        return description
    opening = list(parts.preamble)
    blanks = 0
    while opening and not opening[-1].strip():
        opening.pop()
        blanks += 1
    out = [*opening, TRIM_NOTE, *([""] * blanks)]
    for name, block in parts.blocks:
        out.extend(block if name in keep else block[:1])
    out.extend(parts.tail)
    return "\n".join(out)


def load_trim(server_key: str) -> dict[str, tuple[str, ...]]:
    """The trim rules for one server: `{tool name: request types to describe in full}`."""
    path = TRIM_DIR / f"{server_key}.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {tool: tuple(rule["describe_in_full"]) for tool, rule in data.items()}


# For experiments only: serve Google's definitions untouched, to measure what trimming changes.
# The fingerprint follows automatically, because it is computed from what is served.
_TRIMMING_ENABLED = True


def set_trimming(enabled: bool) -> None:
    """Turn trimming off (or back on) for this process. Use only to compare the two."""
    global _TRIMMING_ENABLED
    _TRIMMING_ENABLED = enabled


def trimming_enabled() -> bool:
    return _TRIMMING_ENABLED


def apply_trim(
    server_key: str,
    upstream: list[dict[str, Any]],
    *,
    tolerated: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Return `upstream` with this server's trim rules applied.

    This is the only place definitions are shortened. The mock, the fingerprint, and the proxy
    all call it.

    By default it is strict and raises `TrimError` when a rule does not fit the definitions:
    that is what the eval and the tests want. A live proxy wants the opposite, because Google
    can change a tool at any moment and a model in the middle of someone's work should keep
    getting the closest thing to what it was trained on. Passing a `tolerated` list switches
    to that behaviour: a rule is applied as far as it still fits (request types it names that
    no longer exist are ignored), a rule that cannot be applied at all is skipped, and each
    such case is appended to the list so the caller can report it.
    """
    served = copy.deepcopy(upstream)
    if not _TRIMMING_ENABLED:
        return served
    by_name = {tool["name"]: tool for tool in served}

    def problem(message: str) -> None:
        if tolerated is None:
            raise TrimError(message)
        tolerated.append(message)

    for tool_name, describe_in_full in load_trim(server_key).items():
        where = f"{server_key}.{tool_name}"
        if tool_name not in by_name:
            problem(f"{where}: trimmed tool is not in the contract")
            continue
        tool = by_name[tool_name]
        try:
            listed = set(split_request_list(tool.get("description") or "").names)
        except TrimError as exc:
            problem(f"{where}: {exc}")
            continue
        gone = sorted(set(describe_in_full) - listed)
        if gone:
            problem(f"{where}: request types that the description does not list: {gone}")
        tool["description"] = trim_request_list(
            tool["description"], [name for name in describe_in_full if name in listed]
        )
    return served


def served_tools(server_key: str) -> list[dict[str, Any]]:
    """One server's tool definitions as the model is shown them: upstream, with trims applied."""
    return apply_trim(server_key, tools(server_key))


def all_served_tools() -> dict[str, list[dict[str, Any]]]:
    return {s.key: served_tools(s.key) for s in servers()}


def trim_problems() -> list[str]:
    """Everything wrong with the trim rules as they stand. Empty means they are safe to serve.

    Checks that every rule applies (the tool exists and still lists every request type the
    rule names) and that every served tool fits the budget.
    """
    problems: list[str] = []
    for server in servers():
        try:
            served = apply_trim(server.key, tools(server.key))
        except TrimError as exc:
            problems.append(str(exc))
            continue
        for tool in served:
            size = model_facing_chars(tool)
            if size > TOOL_BUDGET_CHARS:
                problems.append(
                    f"{server.key}.{tool['name']}: {size} characters, "
                    f"over the budget of {TOOL_BUDGET_CHARS}"
                )
    return problems


def contract_hash() -> str:
    """SHA-256 of the served tool definitions, over exactly the fields the drift check compares.

    Two runs showed the model the same tools if and only if this value is equal. It is part of
    the environment fingerprint, so adopting a new capture or changing a trim is a visible,
    deliberate change.
    """
    pinned = {
        key: sorted(
            ({f: tool.get(f) for f in TOOL_FIELDS} for tool in ts), key=lambda tool: tool["name"]
        )
        for key, ts in all_served_tools().items()
    }
    return hashlib.sha256(_canonical(pinned).encode("utf-8")).hexdigest()


def upstream_hash() -> str:
    """SHA-256 of Google's definitions as captured, before any trimming."""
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
