"""Tests for the trimming proxy that sits between Pi and Google's real Workspace MCP servers.

Google is played by `FakeUpstream`, a small app reached in-process. It serves the long
original definitions from the capture, echoes every other call, and remembers what reached it.

Where a test needs a trim it writes its own rule, on `docs.update_doc`, so that nothing here
depends on which request types the real rule files name.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from typer.testing import CliRunner

from tweval import contract
from tweval import env as ref_env
from tweval.proxy import _rewritten_events, create_proxy_app, proxy_mcp_json

SECRET = "Bearer ya29.a-real-persons-token"
PRIVATE_TEXT = "the-private-words-of-a-mail"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": SECRET,
    "Mcp-Session-Id": "session-from-client",
    "Mcp-Protocol-Version": "2025-06-18",
}
SERVER_KEYS = [server.key for server in contract.servers()]

# Three request types of `docs.update_doc`, and the lines the capture opens two of them with.
KEPT = "insertText"
KEPT_OPENING = "- `insertText`: Inserts text at the specified location."
ALSO_KEPT = "updateTextStyle"
CUT_OPENING = "- `replaceAllText`: Replaces all instances of the specified text."

# A description of the kind a rule applies to, small enough to read in a test.
REQUESTS = """Updates a thing.

The list of possible updates is:

- `alpha`: Does alpha.
  Schema:
    - `a` (string, required): The a.
- `beta`: Does beta.
  Schema:
    - `b` (integer, optional): The b.

Call it once."""


class FakeUpstream:
    """Stands in for Google. Each attribute switches on one way a real server may answer."""

    def __init__(self) -> None:
        self.as_events = False  # answer with `text/event-stream`, not `application/json`
        self.status = 200
        self.page_size: int | None = None  # paginate `tools/list`
        self.reworded: dict[str, list[dict[str, Any]]] = {}  # tools that differ from the capture
        self.canned: bytes | None = None  # answer every POST with exactly these bytes
        self.canned_type = "application/json"
        self.requests: list[tuple[str, dict[str, str], bytes]] = []  # method, headers, body
        self.sent: list[bytes] = []  # every answer body, as sent
        self.parts: list[bytes] = []  # the last batch answer, one message at a time
        route = Route("/{server_key}/mcp", self._handle, methods=["POST", "GET", "DELETE"])
        self.app = Starlette(routes=[route])

    def _tools(self, server_key: str) -> list[dict[str, Any]]:
        return self.reworded.get(server_key, contract.tools(server_key))

    def _answer(self, server_key: str, message: dict[str, Any]) -> dict[str, Any]:
        if message.get("method") != "tools/list":
            return {"jsonrpc": "2.0", "id": message.get("id"), "result": {"echo": message}}
        listed = self._tools(server_key)
        result: dict[str, Any] = {"tools": listed}
        if self.page_size is not None:
            start = int((message.get("params") or {}).get("cursor") or 0)
            result = {"tools": listed[start : start + self.page_size]}
            if start + self.page_size < len(listed):
                result["nextCursor"] = str(start + self.page_size)
        return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}

    def _body(self, server_key: str, payload: Any) -> bytes:
        """The answer bytes, spaced unlike anything the proxy would write itself."""
        if not isinstance(payload, list):
            answer = self._answer(server_key, payload)
            if self.as_events:
                compact = json.dumps(answer, ensure_ascii=False).encode("utf-8")
                return b"event: message\r\nid: 1\r\ndata: " + compact + b"\r\n\r\n"
            return json.dumps(answer, indent=1, ensure_ascii=False).encode("utf-8")
        # A batch may be answered in any order, so answer it backwards.
        self.parts = [
            json.dumps(self._answer(server_key, message), indent=2).encode("utf-8")
            for message in reversed(payload)
        ]
        return b"[\n " + b" ,\n ".join(self.parts) + b"\n]"

    async def _handle(self, request: Request) -> Response:
        raw = await request.body()
        self.requests.append((request.method, dict(request.headers), raw))
        if request.method != "POST":
            return Response(b"no stream here", status_code=405, media_type="text/plain")
        kind = "text/event-stream" if self.as_events else "application/json"
        body = self._body(request.path_params["server_key"], json.loads(raw))
        if self.canned is not None:
            kind, body = self.canned_type, self.canned
        self.sent.append(body)
        headers = {"Mcp-Session-Id": "session-from-upstream"}
        return Response(body, status_code=self.status, media_type=kind, headers=headers)


def _proxy_app(client: httpx.AsyncClient) -> Starlette:
    upstreams = {key: f"http://upstream.test/{key}/mcp" for key in SERVER_KEYS}
    return create_proxy_app(upstreams=upstreams, client=client)


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
async def proxy(upstream: FakeUpstream) -> AsyncIterator[httpx.AsyncClient]:
    """A client talking to the proxy, which in turn talks to the fake upstream."""
    to_upstream = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream.app))
    transport = httpx.ASGITransport(app=_proxy_app(to_upstream))
    async with (
        to_upstream,
        httpx.AsyncClient(transport=transport, base_url="http://proxy.test") as client,
    ):
        yield client


def _call(method: str, call_id: Any = 1, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": call_id, "method": method, "params": params}


def _message(response: httpx.Response) -> Any:
    """The JSON-RPC message in an answer, whichever of the two forms it arrived in."""
    if response.headers["content-type"].startswith("text/event-stream"):
        data = [line[5:] for line in response.text.splitlines() if line.startswith("data:")]
        return json.loads("\n".join(data))
    return response.json()


def _rule(monkeypatch, tmp_path, server_key: str, rules: dict[str, list[str]]) -> None:
    """Replace the real trim rules with one temporary file, as `_rule` in `test_contract` does."""
    payload = {tool: {"describe_in_full": names} for tool, names in rules.items()}
    (tmp_path / f"{server_key}.json").write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(contract, "TRIM_DIR", tmp_path)


def _docs() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A copy of the captured Docs tools, and the `update_doc` among them."""
    listed = copy.deepcopy(contract.tools("docs"))
    return listed, next(tool for tool in listed if tool["name"] == "update_doc")


def _description(listed: list[dict[str, Any]], name: str = "update_doc") -> str:
    return next(tool["description"] for tool in listed if tool["name"] == name)


def _others(listed: list[dict[str, Any]], name: str = "update_doc") -> list[dict[str, Any]]:
    return [tool for tool in listed if tool["name"] != name]


def _keep_one_request(monkeypatch, tmp_path) -> str:
    """Trim `docs.update_doc` to one request type in full. Returns the description to expect."""
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": [KEPT]})
    return contract.trim_request_list(_docs()[1]["description"], [KEPT])


def _without_request(description: str, name: str) -> str:
    """`description` as it would read if Google stopped listing the request type `name`."""
    parts = contract.split_request_list(description)
    assert name in parts.names
    blocks = [line for listed, block in parts.blocks if listed != name for line in block]
    return "\n".join([*parts.preamble, *blocks, *parts.tail])


def _tool(name: str, description: str) -> dict[str, Any]:
    return {"name": name, "description": description, "inputSchema": {"type": "object"}}


async def _stale(proxy: httpx.AsyncClient, server_key: str) -> list[str]:
    return (await proxy.get("/_health")).json()["stale_trims"][server_key]


async def _untrimmed(proxy: httpx.AsyncClient, server_key: str) -> list[str]:
    return (await proxy.get("/_health")).json()["untrimmed_answers"][server_key]


# --- The one rewrite ---


@pytest.mark.parametrize("server_key", SERVER_KEYS)
@pytest.mark.parametrize("as_events", [False, True], ids=["json", "event-stream"])
async def test_tools_list_is_served_as_the_mock_serves_it(upstream, proxy, server_key, as_events):
    upstream.as_events = as_events
    response = await proxy.post(f"/{server_key}/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.status_code == 200
    expected = contract.apply_trim(server_key, contract.tools(server_key), tolerated=[])
    message = _message(response)
    assert message["result"]["tools"] == expected
    assert message["id"] == 1 and message["jsonrpc"] == "2.0"
    assert await _stale(proxy, server_key) == []
    assert await _untrimmed(proxy, server_key) == []


async def test_a_trimmed_json_answer_has_the_right_length(upstream, proxy, monkeypatch, tmp_path):
    short = _keep_one_request(monkeypatch, tmp_path)
    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)

    served = response.json()["result"]["tools"]
    assert _description(served) == short
    assert KEPT_OPENING + "\n  Schema:" in short, "the named request type keeps its fields"
    assert CUT_OPENING + "\n" + KEPT_OPENING in short, "the one before it keeps its first line"
    assert short.count(contract.TRIM_NOTE) == 1
    assert _others(served) == _others(contract.tools("docs"))
    assert len(response.content) < len(upstream.sent[-1]), "the answer did get shorter"
    assert int(response.headers["content-length"]) == len(response.content)
    assert response.headers["content-type"] == "application/json"
    assert response.headers["mcp-session-id"] == "session-from-upstream"


@pytest.mark.parametrize("as_events", [False, True], ids=["json", "event-stream"])
async def test_a_list_with_nothing_to_shorten_keeps_its_bytes(
    upstream, proxy, monkeypatch, tmp_path, as_events
):
    monkeypatch.setattr(contract, "TRIM_DIR", tmp_path)  # no trims for any server
    upstream.as_events = as_events
    response = await proxy.post("/people/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.content == upstream.sent[-1]
    assert await _untrimmed(proxy, "people") == []


async def test_a_trimmed_event_keeps_its_other_fields(upstream, proxy, monkeypatch, tmp_path):
    short = _keep_one_request(monkeypatch, tmp_path)
    upstream.as_events = True
    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.headers["content-type"].startswith("text/event-stream")
    assert "content-length" not in response.headers, "the length changed, so none is claimed"
    assert response.content.startswith(b"event: message\r\nid: 1\r\ndata: {")
    assert response.content.endswith(b"}\r\n\r\n")
    assert _description(_message(response)["result"]["tools"]) == short


async def test_the_list_is_asked_for_uncompressed_and_nothing_else_is(upstream, proxy):
    wanted = {**HEADERS, "Accept-Encoding": "gzip, br"}
    await proxy.post("/tasks/mcp", json=_call("tools/list"), headers=wanted)
    await proxy.post("/tasks/mcp", json=_call("tools/call", name="x"), headers=wanted)

    listing, calling = (headers for _, headers, _ in upstream.requests)
    assert listing["accept-encoding"] == "identity", "the proxy must be able to read the list"
    assert calling["accept-encoding"] == "gzip, br"


async def test_only_the_list_in_a_batch_is_rewritten(upstream, proxy, monkeypatch, tmp_path):
    short = _keep_one_request(monkeypatch, tmp_path)
    batch = [
        _call("tools/list", call_id="list"),
        _call("tools/call", call_id=2, name="x", arguments={"q": "naïve"}),
    ]
    response = await proxy.post("/docs/mcp", json=batch, headers=HEADERS)

    call_answer, list_answer = upstream.parts
    assert response.content.startswith(b"[\n " + call_answer + b" ,\n ")
    assert response.content.endswith(b"\n]")
    assert list_answer not in response.content
    by_id = {message["id"]: message for message in response.json()}
    assert by_id[2] == json.loads(call_answer)
    expected = contract.apply_trim("docs", contract.tools("docs"), tolerated=[])
    assert by_id["list"]["result"]["tools"] == expected
    assert _description(expected) == short
    assert int(response.headers["content-length"]) == len(response.content)


async def test_each_page_of_a_long_list_is_trimmed(upstream, proxy, monkeypatch, tmp_path):
    listed = [
        _tool("first", REQUESTS),
        _tool("second", "Reads a thing."),
        _tool("third", "Lists the things."),
        _tool("last", REQUESTS),
    ]
    upstream.reworded["tasks"] = listed
    upstream.page_size = 2
    # The rule for `first` fits. The one for `last` names a request type that is not listed.
    _rule(monkeypatch, tmp_path, "tasks", {"first": ["beta"], "last": ["beta", "delta"]})
    beta_in_full = contract.trim_request_list(REQUESTS, ["beta"])
    assert "- `alpha`: Does alpha.\n- `beta`: Does beta.\n  Schema:" in beta_in_full

    page = (await proxy.post("/tasks/mcp", json=_call("tools/list"), headers=HEADERS)).json()
    assert [tool["name"] for tool in page["result"]["tools"]] == ["first", "second"]
    assert page["result"]["tools"][0]["description"] == beta_in_full
    assert page["result"]["tools"][1] == listed[1]
    assert await _stale(proxy, "tasks") == [], "a tool on a later page is not a problem"

    cursor = page["result"]["nextCursor"]
    page = (
        await proxy.post("/tasks/mcp", json=_call("tools/list", cursor=cursor), headers=HEADERS)
    ).json()
    assert "nextCursor" not in page["result"]
    assert [tool["name"] for tool in page["result"]["tools"]] == ["third", "last"]
    assert page["result"]["tools"][0] == listed[2]
    assert page["result"]["tools"][1]["description"] == beta_in_full, "as far as the rule fits"
    (reported,) = await _stale(proxy, "tasks")
    assert reported.startswith("tasks.last:") and "delta" in reported

    await proxy.post("/tasks/mcp", json=_call("tools/list"), headers=HEADERS)
    assert await _stale(proxy, "tasks") == [], "a new listing starts the record afresh"


async def test_a_reworded_upstream_is_trimmed_by_the_same_rule_and_nothing_is_stale(
    upstream, proxy, monkeypatch, tmp_path
):
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": [KEPT, ALSO_KEPT]})
    reworded, tool = _docs()
    new_kept_opening = "- `insertText`: Puts text at the chosen place."
    new_cut_opening = "- `replaceAllText`: Swaps every instance of the given text."
    tool["description"] = (
        tool["description"]
        .replace(KEPT_OPENING, new_kept_opening)
        .replace(CUT_OPENING, new_cut_opening)
    )
    assert new_kept_opening in tool["description"] and new_cut_opening in tool["description"]
    upstream.reworded["docs"] = reworded

    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)

    served = response.json()["result"]["tools"]
    assert served == contract.apply_trim("docs", reworded, tolerated=[])
    text = _description(served)
    # The model reads Google's new words: for the request type kept in full, and for a cut one.
    assert new_kept_opening + "\n  Schema:" in text
    assert new_cut_opening + "\n" + new_kept_opening in text
    assert KEPT_OPENING not in text and CUT_OPENING not in text
    assert f"- `{ALSO_KEPT}`: Updates the text style at the specified range.\n  Schema:" in text
    assert text.count(contract.TRIM_NOTE) == 1
    assert len(text) < len(tool["description"])
    assert _others(served) == _others(reworded)
    # A rule names request types, not words, so new words do not make it stale.
    health = (await proxy.get("/_health")).json()
    # Nothing went stale, but the model is now reading text it was not trained on, and the
    # proxy says which tool that is without quoting any of it.
    (noted,) = health["stale_trims"]["docs"]
    assert noted == "docs.update_doc: Google's definition differs from the captured one"
    assert all(health["stale_trims"][key] == [] for key in SERVER_KEYS if key != "docs")
    assert health["untrimmed_answers"] == {key: [] for key in SERVER_KEYS}


async def test_a_request_type_google_removed_is_reported_and_the_rest_is_still_trimmed(
    upstream, proxy, monkeypatch, tmp_path
):
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": [KEPT, ALSO_KEPT]})
    changed, tool = _docs()
    new_kept_opening = "- `insertText`: Puts text at the chosen place."
    tool["description"] = _without_request(
        tool["description"].replace(KEPT_OPENING, new_kept_opening), ALSO_KEPT
    )
    upstream.reworded["docs"] = changed

    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)

    served = response.json()["result"]["tools"]
    assert served == contract.apply_trim("docs", changed, tolerated=[])
    text = _description(served)
    assert text == contract.trim_request_list(tool["description"], [KEPT])
    assert new_kept_opening + "\n  Schema:" in text
    assert f"`{ALSO_KEPT}`" not in text
    assert _others(served) == _others(changed)
    health = (await proxy.get("/_health")).json()
    reported, differs = health["stale_trims"]["docs"]
    assert differs == "docs.update_doc: Google's definition differs from the captured one"
    assert reported.startswith("docs.update_doc:") and "does not list" in reported
    assert ALSO_KEPT in reported and KEPT not in reported
    assert all(health["stale_trims"][key] == [] for key in SERVER_KEYS if key != "docs")
    assert health["untrimmed_answers"]["docs"] == []

    del upstream.reworded["docs"]
    await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)
    assert await _stale(proxy, "docs") == [], "a rule that fits again stops being reported"


async def test_a_description_that_lost_its_request_list_is_served_as_it_came_and_reported(
    upstream, proxy, monkeypatch, tmp_path
):
    _rule(monkeypatch, tmp_path, "docs", {"update_doc": [KEPT]})
    changed, tool = _docs()
    tool["description"] = "Updates a document. See the reference for the requests it accepts."
    upstream.reworded["docs"] = changed

    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.content == upstream.sent[-1], "there is nothing the rule can shorten"
    reported, differs = await _stale(proxy, "docs")
    assert differs == "docs.update_doc: Google's definition differs from the captured one"
    assert reported.startswith("docs.update_doc:")
    assert "does not contain a list of request types" in reported


# --- Everything else passes through ---


async def test_a_tool_call_passes_through_byte_for_byte(upstream, proxy):
    upstream.status = 429
    sent = (
        b'{"jsonrpc": "2.0",  "id": 7,\n "method": "tools/call",'
        b' "params": {"name": "search_threads", "arguments": {"query": "caf\xc3\xa9"}}}'
    )
    response = await proxy.post("/gmail/mcp", content=sent, headers=HEADERS)

    method, received, body = upstream.requests[-1]
    assert (method, body) == ("POST", sent)
    assert received["authorization"] == SECRET
    assert received["mcp-session-id"] == "session-from-client"
    assert received["mcp-protocol-version"] == "2025-06-18"
    assert received["accept"] == HEADERS["Accept"]
    assert received["content-type"] == "application/json"
    assert received["host"] == "upstream.test", "the client's Host is not passed on"

    assert response.status_code == 429
    assert response.content == upstream.sent[-1]
    assert response.headers["mcp-session-id"] == "session-from-upstream"
    assert response.headers["content-type"] == "application/json"


@pytest.mark.parametrize("as_events", [False, True], ids=["json", "event-stream"])
async def test_a_call_answer_that_looks_like_a_tool_list_is_left_alone(
    upstream, proxy, monkeypatch, tmp_path, as_events
):
    _keep_one_request(monkeypatch, tmp_path)
    looks_like_a_list = {"jsonrpc": "2.0", "id": 1, "result": {"tools": contract.tools("docs")}}
    upstream.canned = json.dumps(looks_like_a_list, indent=1).encode("utf-8")
    if as_events:
        upstream.canned_type = "text/event-stream"
        upstream.canned = b"data: " + json.dumps(looks_like_a_list).encode("utf-8") + b"\n\n"

    response = await proxy.post("/docs/mcp", json=_call("tools/call", name="x"), headers=HEADERS)

    assert response.content == upstream.canned


async def test_get_and_delete_are_forwarded_with_their_status(upstream, proxy):
    for method in ("GET", "DELETE"):
        response = await proxy.request(method, "/drive/mcp", headers=HEADERS)
        assert response.status_code == 405
        assert response.content == b"no stream here"
        seen_method, received, body = upstream.requests[-1]
        assert (seen_method, body) == (method, b"")
        assert received["authorization"] == SECRET
        assert received["mcp-session-id"] == "session-from-client"


async def test_only_the_official_servers_are_served(proxy):
    response = await proxy.post("/notes/mcp", json=_call("tools/list"), headers=HEADERS)
    assert response.status_code == 404


# --- Never break a call ---


@pytest.mark.parametrize("status", [200, 502])
@pytest.mark.parametrize("kind", ["application/json", "text/event-stream", "text/html"])
async def test_an_unreadable_list_answer_is_forwarded_unchanged(upstream, proxy, status, kind):
    upstream.status = status
    upstream.canned_type = kind
    upstream.canned = f"data: <html>{PRIVATE_TEXT}</html> not JSON at all\n\n".encode()

    response = await proxy.post("/gmail/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.status_code == status
    assert response.content == upstream.canned
    assert response.headers["content-type"].startswith(kind)
    reasons = await _untrimmed(proxy, "gmail")
    # An error page from Google is not a failure of the proxy to trim, so it is not recorded.
    assert len(reasons) == (0 if (status, kind) == (502, "text/html") else 1)
    assert PRIVATE_TEXT not in json.dumps(reasons)


async def test_a_failure_while_trimming_forwards_the_original(upstream, proxy, monkeypatch):
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"boom {PRIVATE_TEXT}")

    monkeypatch.setattr(contract, "apply_trim", broken)
    response = await proxy.post("/gmail/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.status_code == 200
    assert response.content == upstream.sent[-1]
    assert response.json()["result"]["tools"] == contract.tools("gmail")
    (reason,) = await _untrimmed(proxy, "gmail")
    assert "RuntimeError" in reason and PRIVATE_TEXT not in reason


async def test_an_error_answer_to_a_list_is_passed_on_as_it_is(upstream, proxy):
    upstream.status = 401
    upstream.canned = b'{"jsonrpc": "2.0", "id": 1, "error": {"code": -32001, "message": "no"}}'
    response = await proxy.post("/gmail/mcp", json=_call("tools/list"), headers=HEADERS)

    assert (response.status_code, response.content) == (401, upstream.canned)
    assert await _untrimmed(proxy, "gmail") == [], "there was nothing to trim"


async def test_an_upstream_that_cannot_be_reached_is_a_gateway_error():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    to_upstream = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    transport = httpx.ASGITransport(app=_proxy_app(to_upstream))
    async with httpx.AsyncClient(transport=transport, base_url="http://proxy.test") as client:
        response = await client.post("/gmail/mcp", json=_call("tools/list"), headers=HEADERS)

    assert response.status_code == 502
    assert response.json() == {"error": "gmail: upstream did not answer (ConnectError)"}


# --- Streaming ---


class _HeldStream(httpx.AsyncByteStream):
    """An event stream that sends one event, then stays open until the test releases it."""

    def __init__(self, first: bytes, rest: bytes) -> None:
        self.first = first
        self.rest = rest
        self.release = asyncio.Event()
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.first
        await self.release.wait()
        yield self.rest

    async def aclose(self) -> None:
        self.closed = True


class _RawCall:
    """One request made straight to the app, so the test sees each piece as it is sent."""

    def __init__(self, app: Starlette, path: str, message: dict[str, Any]) -> None:
        self._body: bytes | None = json.dumps(message).encode("utf-8")
        self.sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.hang_up = asyncio.Event()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "server": ("proxy.test", 80),
            "client": ("127.0.0.1", 50000),
        }
        self.done = asyncio.ensure_future(app(scope, self._receive, self.sent.put))

    async def _receive(self) -> dict[str, Any]:
        if self._body is not None:
            body, self._body = self._body, None
            return {"type": "http.request", "body": body, "more_body": False}
        await self.hang_up.wait()
        return {"type": "http.disconnect"}

    async def next(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.sent.get(), timeout=5)


def _held(first: bytes, rest: bytes) -> tuple[_HeldStream, Starlette]:
    stream = _HeldStream(first, rest)

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    return stream, _proxy_app(httpx.AsyncClient(transport=httpx.MockTransport(answer)))


@pytest.mark.parametrize("method", ["tools/call", "tools/list"])
async def test_an_event_is_relayed_as_soon_as_it_arrives(method):
    progress = b'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
    answer = b'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n'
    stream, app = _held(progress, answer)
    call = _RawCall(app, "/gmail/mcp", _call(method))

    start = await call.next()
    assert (start["type"], start["status"]) == ("http.response.start", 200)
    first = await call.next()
    assert first["body"] == progress and first["more_body"] is True
    assert not stream.release.is_set(), "sent on while the upstream stream was still open"
    assert not call.done.done()

    stream.release.set()
    assert (await call.next())["body"] == answer
    assert (await call.next()) == {"type": "http.response.body", "body": b"", "more_body": False}
    await asyncio.wait_for(call.done, timeout=5)
    assert stream.closed


async def test_a_client_that_hangs_up_closes_the_upstream_stream():
    stream, app = _held(b"data: {}\n\n", b"never sent")
    call = _RawCall(app, "/gmail/mcp", _call("tools/call"))
    await call.next()
    await call.next()

    call.hang_up.set()
    await asyncio.wait_for(call.done, timeout=5)
    assert stream.closed, "an idle connection to Google is not left open"
    assert not stream.release.is_set()


async def test_events_are_found_whatever_the_line_endings_and_chunking():
    events = [b"data: one\r\n\r\n", b": comment\n\n", b"event: x\rdata: two\r\r", b"data: tail"]
    whole = b"".join(events)

    for size in range(1, len(whole) + 1):

        async def chunks(size: int = size) -> AsyncIterator[bytes]:
            for start in range(0, len(whole), size):
                yield whole[start : start + size]

        found = [event async for event in _rewritten_events(chunks(), lambda event: event)]
        assert found == events, f"split into chunks of {size}"


# --- Health, privacy, and configuration ---


async def test_health_reports_the_upstreams_and_the_served_hash(proxy, monkeypatch, tmp_path):
    # With no trims at all nothing is stale, but the long tools are over the budget.
    monkeypatch.setattr(contract, "TRIM_DIR", tmp_path)
    health = (await proxy.get("/_health")).json()

    problems = health.pop("trim_problems")
    assert problems == contract.trim_problems()
    assert problems and all("over the budget" in problem for problem in problems)
    assert health == {
        "status": "ok",
        "servers": {key: f"http://upstream.test/{key}/mcp" for key in SERVER_KEYS},
        "contract_sha256": contract.contract_hash(),
        "stale_trims": {key: [] for key in SERVER_KEYS},
        "untrimmed_answers": {key: [] for key in SERVER_KEYS},
    }


def test_the_upstreams_default_to_google():
    app = create_proxy_app(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: None)))
    paths = {route.path for route in app.routes}
    assert paths == {"/_health", *(f"/{key}/mcp" for key in SERVER_KEYS)}


async def test_the_proxy_starts_and_serves_while_the_trims_are_broken(
    upstream, proxy, monkeypatch, tmp_path
):
    # Against the capture this rule names a request type and a tool that do not exist.
    rules = {"update_doc": [KEPT, "noSuchRequest"], "no_such_tool": ["x"]}
    _rule(monkeypatch, tmp_path, "docs", rules)

    health = (await proxy.get("/_health")).json()
    assert health["status"] == "ok"
    assert health["contract_sha256"] is None, "there is no hash of definitions that cannot be built"
    assert health["trim_problems"] == contract.trim_problems()
    assert any("noSuchRequest" in problem for problem in health["trim_problems"])

    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)
    served = response.json()["result"]["tools"]
    kept_in_full = contract.trim_request_list(_docs()[1]["description"], [KEPT])
    assert _description(served) == kept_in_full, "the rule is applied as far as it fits"
    assert _others(served) == _others(contract.tools("docs"))
    (reported,) = await _stale(proxy, "docs")
    assert "update_doc" in reported and "noSuchRequest" in reported

    _rule(monkeypatch, tmp_path, "docs", {"no_such_tool": ["x"]})
    health = (await proxy.get("/_health")).json()
    assert health["contract_sha256"] is None
    assert any("no_such_tool" in problem for problem in health["trim_problems"])
    response = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)
    assert response.content == upstream.sent[-1]


async def test_credentials_and_bodies_are_never_logged_or_returned(
    upstream, proxy, monkeypatch, tmp_path, caplog
):
    caplog.set_level(logging.DEBUG)
    _keep_one_request(monkeypatch, tmp_path)
    # The list that makes the rule stale carries the private words too, where a rule reads.
    changed, tool = _docs()
    tool["description"] = _without_request(tool["description"], KEPT).replace(
        CUT_OPENING, f"- `replaceAllText`: {PRIVATE_TEXT}."
    )
    upstream.reworded["docs"] = changed
    private = {"name": "create_draft", "arguments": {"body": PRIVATE_TEXT}}

    listed = await proxy.post("/docs/mcp", json=_call("tools/list"), headers=HEADERS)
    assert PRIVATE_TEXT in listed.text, "the list itself goes to the client, as Google sent it"
    await proxy.post("/gmail/mcp", json=_call("tools/call", **private), headers=HEADERS)
    await proxy.get("/gmail/mcp", headers=HEADERS)
    upstream.canned = f"<html>{PRIVATE_TEXT}</html>".encode()
    await proxy.post("/gmail/mcp", json=_call("tools/list"), headers=HEADERS)
    health = await proxy.get("/_health", headers=HEADERS)

    assert await _stale(proxy, "docs") and await _untrimmed(proxy, "gmail")
    assert "do not fit" in caplog.text and "forwarded unchanged" in caplog.text
    token = SECRET.removeprefix("Bearer ")
    for text in (caplog.text, health.text, json.dumps(dict(health.headers))):
        assert token not in text
        assert PRIVATE_TEXT not in text
        assert "session-from-client" not in text


def test_the_pi_configuration_points_all_nine_servers_at_the_proxy():
    config = proxy_mcp_json("http://127.0.0.1:8766/")
    servers = config["mcpServers"]

    assert list(servers) == SERVER_KEYS and len(servers) == 9
    for key, entry in servers.items():
        assert entry["url"] == f"http://127.0.0.1:8766/{key}/mcp"
        assert entry["exposure"] == "deferred"
        assert entry["timeout"] == ref_env.MCP_REQUEST_TIMEOUT_SECONDS
        assert entry["description"] == ref_env.MCP_SERVER_DESCRIPTIONS[key]
    assert "authorization" not in json.dumps(config).lower()

    # Everything but the address and the mock's episode header matches what the eval gives Pi.
    for_the_mock = ref_env.build_mcp_json("http://127.0.0.1:8766", "episode")
    for entry in for_the_mock["mcpServers"].values():
        del entry["headers"]
    assert config == for_the_mock


def test_the_command_line_prints_the_configuration():
    from tweval.cli import app

    result = CliRunner().invoke(app, ["proxy", "config", "--base-url", "http://localhost:9000"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == proxy_mcp_json("http://localhost:9000")
