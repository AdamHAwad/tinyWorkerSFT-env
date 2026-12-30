"""Stateless Google Workspace MCP client. Nothing in a Pi request selects a URL."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from typing import Any

import httpx

from tweval import contract

from .common import Ask, Emit, Problem
from .oauth import Grant

URLS = {s.key: s.url for s in contract.servers()}
for _service, _url in URLS.items():
    _host = "people" if _service == "people" else _service + "mcp"
    if _url != f"https://{_host}.googleapis.com/mcp/v1":
        raise RuntimeError("Review the Workspace endpoint change before connecting.")
PROTOCOL = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "tinyWorker", "version": "1.0"},
    "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
}
MAX_BYTES = 16 * 1024 * 1024
FORBIDDEN_MAIL = {"send_message", "reply", "forward"}
CHECKS = {
    "tasks": ("list_task_lists", {"pageSize": 1}),
    "calendar": ("list_calendars", {"pageSize": 1}),
    "gmail": ("list_labels", {}),
}


def decode(body: bytes, streamed: bool):
    text = body.decode("utf-8")
    if not streamed:
        yield json.loads(text)
        return
    for block in re.split(r"\r?\n\r?\n", text):
        lines = [s[5:].lstrip(" ") for s in block.splitlines() if s.startswith("data:")]
        if lines:
            yield json.loads("\n".join(lines))


async def read_result(response: httpx.Response, request_id: int) -> dict:
    if response.status_code == 401:
        raise Problem("Google rejected the token. Reconnect with an AI-enabled OAuth client.")
    if response.status_code == 403:
        raise Problem("Google denied access. Check scopes, enabled APIs and administrator policy.")
    if response.status_code == 429:
        raise Problem("Google rate limit reached. Try again later.")
    response.raise_for_status()
    mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if mime not in ("application/json", "text/event-stream"):
        raise Problem("Google returned an unsupported response format.")
    # Google uses a single stateless response. A live SSE connection need not
    # close after the final event, so stop as soon as the matching reply arrives.
    pending = bytearray()
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_BYTES:
            raise Problem("Google returned too much data. Narrow the request.")
        pending.extend(chunk)
        if mime == "text/event-stream":
            while match := re.search(rb"\r?\n\r?\n", pending):
                block = bytes(pending[: match.start()])
                del pending[: match.end()]
                for event in decode(block, True):
                    if event.get("id") == request_id:
                        return unpack(event)
    if pending:
        for event in decode(bytes(pending), mime == "text/event-stream"):
            if event.get("id") == request_id:
                return unpack(event)
    raise Problem("Google did not return a matching MCP reply.")


def unpack(event: dict):
    if (
        "error" in event
        or event.get("jsonrpc") != "2.0"
        or not isinstance(event.get("result"), dict)
    ):
        raise Problem("Google rejected the MCP request. Check permissions and tool arguments.")
    return event["result"]


def challenge(result: dict) -> dict:
    """Recognize Google's one-shot form only. Never expose requestState to Pi or the UI."""
    try:
        requests = result["inputRequests"]
        form = requests["approval_choice"]
        params = form["params"]
        schema = params["requestedSchema"]
        field = schema["properties"]["approval_choice"]
        if (
            set(requests) != {"approval_choice"}
            or form["method"] != "elicitation/create"
            or params.get("mode") != "form"
            or not isinstance(result["requestState"], str)
            or not result["requestState"]
            or set(schema["properties"]) != {"approval_choice"}
            or schema.get("required") != ["approval_choice"]
            or field["type"] != "string"
            or not isinstance(field["enum"], list)
            or not {"ALLOW_ONCE", "DENY_ONCE"}.issubset(field["enum"])
            or not isinstance(params["message"], str)
            or not isinstance(field["title"], str)
        ):
            raise ValueError
        return {"question": field["title"], "preview": params["message"]}
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Problem("Unsupported Google approval form. The request was stopped.") from None


def compatible_input(previous, current):
    """Accept documentation edits and additional optional properties only.

    Compare field maps separately so that actual arguments named 'title' or
    'description' are never mistaken for JSON Schema documentation. New required
    fields, changed constraints and removed inputs fail the comparison.
    """
    if previous == current:
        return True
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return False
    documentation = {"description", "title", "examples", "$comment", "x-google-enum-descriptions"}
    for key in (previous.keys() | current.keys()) - documentation:
        if (
            key in {"$defs", "definitions"}
            and key not in previous
            and isinstance(current[key], dict)
        ):
            continue  # Definitions referenced by new optional properties.
        if key not in previous or key not in current:
            return False
        old, new = previous[key], current[key]
        if key in {"properties", "$defs", "definitions"}:
            if not isinstance(old, dict) or not isinstance(new, dict):
                return False
            if not all(k in new and compatible_input(v, new[k]) for k, v in old.items()):
                return False
        elif key == "items":
            if not compatible_input(old, new):
                return False
        elif old != new:
            return False
    return True


def read_only(reference, current):
    return all(
        (t.get("annotations") or {}).get("readOnlyHint") is True for t in (reference, current)
    )


def exposed(server, level, reference, current):
    name = current["name"]
    if server == "people" and name == "search_directory_people" and level != "directory":
        return False
    if server == "chat" and name == "get_notification_settings" and level != "edit":
        return False
    if server == "gmail" and name in FORBIDDEN_MAIL:
        return False
    read = read_only(reference, current)
    if server == "gmail":
        return read or (level == "draft" and name in {"create_draft", "update_draft"})
    return read or level == "edit"


class Google:
    def __init__(self, client: httpx.AsyncClient, grant: Grant, ask: Ask, emit: Emit):
        self.client, self.grant = client, grant
        self.ask, self.emit = ask, emit
        self.ids = itertools.count(1)
        self.listings: dict[str, dict[str, dict]] = {}
        self.reads = set()

    async def request(self, service: str, method: str, params: dict) -> dict:
        if service not in self.grant.services or service not in URLS:
            raise Problem("That service is disconnected.")
        number = next(self.ids)
        body = {
            "jsonrpc": "2.0",
            "method": method,
            "id": number,
            "params": {**params, "_meta": META},
        }
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
            "Mcp-Method": method,
        }
        if method == "tools/call":
            headers["Mcp-Name"] = params["name"]
            headers["Authorization"] = self.grant.bearer()
        try:
            async with (
                asyncio.timeout(45),
                self.client.stream(
                    "POST", URLS[service], json=body, headers=headers, follow_redirects=False
                ) as response,
            ):
                if method == "tools/list" and response.status_code in (401, 403):
                    raise Problem("Google denied public tool discovery. No account token was sent.")
                if response.status_code == 401:
                    self.grant.clear()
                    await self.emit({"type": "expired"})
                return await read_result(response, number)
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, AttributeError):
            raise Problem(
                "Workspace did not return a valid response. Check for changes before retrying."
            ) from None

    async def discover(self, service: str) -> list[dict]:
        if service in self.listings:
            return list(self.listings[service].values())
        page, tools = {}, []
        for _ in range(20):
            result = await self.request(service, "tools/list", page)
            if not isinstance(result.get("tools"), list):
                raise Problem("Invalid Google tool list.")
            tools.extend(result["tools"])
            if not result.get("nextCursor"):
                break
            page = {"cursor": result["nextCursor"]}
        else:
            raise Problem("Google returned too many pages of tools.")
        if not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools) or len(
            {t["name"] for t in tools}
        ) != len(tools):
            raise Problem("Invalid or duplicate Google tool definitions.")
        reference = contract.served_tools(service)
        pinned = {t["name"]: t for t in reference}
        notes: list[str] = []
        served = contract.apply_trim(service, tools, tolerated=notes)
        changes = contract.diff_tools(reference, served)
        eligible = {
            t["name"]: t
            for t in served
            if t["name"] in pinned
            and compatible_input(pinned[t["name"]].get("inputSchema"), t.get("inputSchema"))
            and contract.model_facing_chars(t) <= contract.TOOL_BUDGET_CHARS
            and exposed(service, self.grant.services[service], pinned[t["name"]], t)
        }
        self.reads.update(
            (service, name) for name, tool in eligible.items() if read_only(pinned[name], tool)
        )
        await self.emit(
            {
                "type": "catalog",
                "service": service,
                "available": len(eligible),
                "listed": len(tools),
                "differences": len(changes),
                "trimIssues": len(notes),
            }
        )
        self.listings[service] = eligible
        return list(eligible.values())

    async def call(
        self, service: str, name: str, arguments: dict, *, check=False
    ) -> dict[str, Any]:
        if name not in self.listings.get(service, {}):
            raise Problem("Tool unavailable under this connection and contract.")
        if check and (
            CHECKS.get(service) != (name, arguments) or (service, name) not in self.reads
        ):
            raise Problem("Unsupported connection check.")
        if not isinstance(arguments, dict):
            raise Problem("Invalid Workspace tool arguments.")
        if service == "gmail" and name in {"create_draft", "update_draft"}:
            original = next(t for t in contract.tools("gmail") if t["name"] == name)
            if arguments.keys() - original["inputSchema"]["properties"].keys():
                raise Problem("This draft includes an unreviewed field.")
        self.grant.bearer()  # Do not ask for approval on an already expired grant.
        details = {
            "service": service,
            "name": name,
            "arguments": arguments,
            "check": check,
            "readOnly": (service, name) in self.reads,
        }
        if not await self.ask({**details, "source": "local"}):
            raise Problem("Tool call declined. Do not try again without a new user request.")
        initial = {"name": name, "arguments": arguments}
        result = await self.request(service, "tools/call", initial)
        if result.get("resultType") == "input_required":
            allow = await self.ask({**details, "source": "google", **challenge(result)})
            choice = "ALLOW_ONCE" if allow else "DENY_ONCE"
            result = await self.request(
                service,
                "tools/call",
                {
                    **initial,
                    "requestState": result["requestState"],
                    "inputResponses": {
                        "approval_choice": {
                            "action": "accept",
                            "content": {"approval_choice": choice},
                        }
                    },
                },
            )
            if not allow:
                raise Problem("Google approval declined. Do not retry this request.")
        if (
            result.get("resultType", "complete") != "complete"
            or "inputRequests" in result
            or "requestState" in result
            or not isinstance(result.get("content"), list)
        ):
            raise Problem("Unexpected Google result or repeated approval. Check before retrying.")
        if result.get("isError", False) is not False:
            raise Problem("Workspace tool failed. Check permissions, arguments and account policy.")
        self.grant.verified.add(service)
        await self.emit({"type": "verified", "service": service, "check": check})
        return {k: result[k] for k in ("content", "isError", "structuredContent") if k in result}
