"""The trimming proxy: shortens Google's tool text for a model that talks to the real Google.

In testing and training the model talks to the offline mock, which serves Google's tool
definitions with the long descriptions shortened (see `tweval.contract`). In real use it talks
to Google's own servers, which serve the long originals. This proxy sits between Pi and Google
and shortens them by the same rules, so the model reads the same text in both places for as
long as Google serves what was captured.

**What it changes: one thing.** The answer to `tools/list`. The tools in it are passed through
`contract.apply_trim`, the same function the mock and the environment fingerprint use, and
nothing else about the answer is altered. To be able to read that answer, the proxy asks
Google to send it uncompressed (`Accept-Encoding: identity`), on `tools/list` requests only.

**What it never does.**

- It never modifies a tool call, its result, or any other message. Those are relayed as the
  bytes arrive, without being collected first, so a long event stream stays a stream.
- It never breaks a call to keep the text short. If a list answer cannot be read, or trimming
  fails for any reason, the answer from Google is forwarded as it came and the reason is kept
  for `/_health`.
- It never holds credentials. `Authorization` comes from the client on every request and is
  passed on. The proxy has none of its own and adds no header or cookie of its own.
- It never logs or stores a request or response body, or the `Authorization` header. They
  carry a person's mail.

Google can change a description at any time. A trim is a rule, not text: it names the request
types of a tool to keep in full, and it is applied to whatever Google serves at that moment.
So a rewording reaches the model in Google's new words, with the same request types kept, and
nothing is reported. A rule stops fitting only when something it names is gone: a request
type, the list of request types, or the tool. The proxy then applies the rule as far as it
still fits and lists what did not under `stale_trims` in `/_health`. A trimmed tool that is
missing from one page of a paginated list is not reported, because it may be on another page;
noticing a tool that Google removed, or a description it reworded, is the job of
`tw contract check`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from tweval import contract
from tweval import env as ref_env

logger = logging.getLogger(__name__)

# How long Google may take to start answering, or to finish a tool list. Far longer than any
# client waits (Pi gives up after `MCP_REQUEST_TIMEOUT_SECONDS`), so it never cuts a live call
# short; it only stops a request to a hung server from being held open for ever. Once an
# answer is being relayed there is no limit, because an idle event stream is normal.
UPSTREAM_ANSWER_TIMEOUT_SECONDS: float = 300.0

# How many reasons for an untrimmed list answer are remembered per server.
REMEMBERED_REASONS: int = 20

# Headers that describe one connection, not the message, and so are not passed on (RFC 9110).
_HOP_BY_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    }
)
# Also left off the request to Google: httpx writes both for the upstream address and body.
_REQUEST_ONLY = frozenset({b"host", b"content-length"})

_JSON = "application/json"
_EVENT_STREAM = "text/event-stream"
# The blank line that ends a server-sent event. Each group is atomic so that a single `\r\n`
# is never read as two line endings.
_BLANK_LINE = re.compile(rb"(?>\r\n|\r|\n)(?>\r\n|\r|\n)")
_WHITESPACE = " \t\r\n"
_DECODER = json.JSONDecoder()

Headers = list[tuple[bytes, bytes]]
# The `tools/list` calls in one request: {JSON-RPC id: whether it asks for the first page}.
ListingCalls = dict[str | int | float, bool]


def proxy_mcp_json(base_url: str) -> dict[str, Any]:
    """Pi's MCP configuration for the nine servers, pointed at the proxy.

    Derived from `env.build_mcp_json` so it cannot drift from what the eval gives Pi: the same
    keys, exposure, timeout, and descriptions. The one difference is that the mock's headers
    are left out. They hold only the fake `Authorization` that names an episode; against
    Google the real credentials come from the client and pass through the proxy untouched.
    """
    config = ref_env.build_mcp_json(base_url, episode_id="")
    for entry in config["mcpServers"].values():
        entry.pop("headers", None)
    return config


class _Notes:
    """What the proxy has to tell a person, kept in memory and shown by `/_health`.

    Messages only: which trim rule does not fit, and why an answer was left alone. Never any
    part of a request or an answer.
    """

    def __init__(self, server_keys: Iterable[str]) -> None:
        keys = list(server_keys)
        self.stale: dict[str, list[str]] = {key: [] for key in keys}
        self.untrimmed: dict[str, deque[str]] = {
            key: deque(maxlen=REMEMBERED_REASONS) for key in keys
        }

    def record_stale(self, server_key: str, messages: list[str], *, first_page: bool) -> None:
        """Remember what the trim rules named that the latest listing of one server lacks.

        A first page starts the record afresh, so a rule that fits again stops being reported.
        Later pages add to it, so the record covers the whole listing.
        """
        kept = [] if first_page else self.stale[server_key]
        latest = list(dict.fromkeys([*kept, *messages]))
        if latest and latest != self.stale[server_key]:
            logger.warning("%s: %d trim rule(s) do not fit Google's tools", server_key, len(latest))
        self.stale[server_key] = latest

    def record_untrimmed(self, server_key: str, reason: str) -> None:
        """Remember why a `tools/list` answer went to the client exactly as Google sent it."""
        logger.warning("%s: tools/list answer forwarded unchanged: %s", server_key, reason)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.untrimmed[server_key].append(f"{stamp} {reason}")


def _is_rpc_id(value: Any) -> bool:
    return isinstance(value, str | int | float) and not isinstance(value, bool)


def _listing_calls(body: bytes) -> ListingCalls:
    """Find the `tools/list` calls in a request body, alone or inside a JSON-RPC batch.

    Anything that is not such a call gives an empty result, and the request is then relayed
    without the proxy reading the answer at all.
    """
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    calls: ListingCalls = {}
    for message in payload if isinstance(payload, list) else [payload]:
        if not isinstance(message, dict) or message.get("method") != "tools/list":
            continue
        if _is_rpc_id(message.get("id")):
            params = message.get("params")
            calls[message["id"]] = not (isinstance(params, dict) and params.get("cursor"))
    return calls


def _trim_page(
    server_key: str, page: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Trim one page of tools. Returns the served page and what the rules named that it lacks.

    Each rule is applied as far as it fits: a request type it names that the description no
    longer lists is reported and the rest of the rule still applies. `apply_trim` also reports
    every trimmed tool it cannot find. On one page of several that is expected, so reports
    about tools that are simply not on this page are dropped.
    """
    tolerated: list[str] = []
    served = contract.apply_trim(server_key, page, tolerated=tolerated)
    on_page = {tool["name"] for tool in page}
    elsewhere = tuple(
        f"{server_key}.{name}:" for name in contract.load_trim(server_key) if name not in on_page
    )
    notes = [message for message in tolerated if not message.startswith(elsewhere)]
    notes.extend(_differences_from_capture(server_key, served))
    return served, notes


def _differences_from_capture(server_key: str, served: list[dict[str, Any]]) -> list[str]:
    """Tools on this page that are not what the model was trained and tested on.

    A rule is applied to whatever Google serves now, so when Google rewords a description the
    model quietly starts reading new text. That is the right thing to serve, and it must not be
    silent: each such tool is named here, and so is one that has grown past the budget. Only
    names and sizes are reported, never any of the text.
    """
    try:
        captured = {tool["name"]: tool for tool in contract.served_tools(server_key)}
    except contract.TrimError:
        return []
    notes: list[str] = []
    for tool in served:
        name = tool.get("name")
        where = f"{server_key}.{name}"
        if name not in captured:
            notes.append(f"{where}: Google lists this tool now; it is not in the captured contract")
        elif any(tool.get(f) != captured[name].get(f) for f in contract.TOOL_FIELDS):
            notes.append(f"{where}: Google's definition differs from the captured one")
        size = contract.model_facing_chars(tool)
        if size > contract.TOOL_BUDGET_CHARS:
            notes.append(
                f"{where}: {size} characters, over the budget of {contract.TOOL_BUDGET_CHARS}"
            )
    return notes


def _reason(exc: Exception) -> str:
    """Why an answer could not be trimmed, in words that cannot contain any of the answer.

    An exception's own message is used only where it is known to be built from the trim
    rules and tool names, which are public. Anything else is reduced to its type.
    """
    if isinstance(exc, json.JSONDecodeError):
        return f"the answer is not valid JSON ({exc.msg}, character {exc.pos})"
    if isinstance(exc, UnicodeDecodeError):
        return "the answer is not valid UTF-8"
    if isinstance(exc, contract.TrimError):
        return f"the trim could not be applied: {exc}"
    return f"{type(exc).__name__} while trimming"


def _dump(message: Any) -> str:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _skip_whitespace(text: str, index: int) -> int:
    while text[index] in _WHITESPACE:
        index += 1
    return index


def _batch_spans(text: str) -> list[tuple[Any, int, int]]:
    """Each message of a JSON-RPC batch, with where its text starts and ends.

    `text` must already be known to be a valid JSON array. Knowing the span of each message
    lets a list answer be replaced while its neighbours keep their exact bytes.
    """
    spans: list[tuple[Any, int, int]] = []
    index = _skip_whitespace(text, text.index("[") + 1)
    while text[index] != "]":
        message, end = _DECODER.raw_decode(text, index)
        spans.append((message, index, end))
        index = _skip_whitespace(text, end)
        if text[index] == ",":
            index = _skip_whitespace(text, index + 1)
    return spans


class _Listing:
    """One request that asked for a tool list, and the rewriting of its answer.

    `json_body` and `event` never raise: whatever goes wrong, they hand back the bytes they
    were given and note the reason, because a model must still be able to work when the proxy
    cannot shorten what it reads.
    """

    def __init__(self, server_key: str, calls: ListingCalls, notes: _Notes) -> None:
        self.server_key = server_key
        self.calls = calls
        self.notes = notes

    def _trim_message(self, message: Any) -> bool:
        """Trim `message` in place if it answers one of our list calls. True if that changed it.

        A page with nothing to shorten reports no change, so its bytes are kept exactly.
        """
        if not isinstance(message, dict) or not _is_rpc_id(message.get("id")):
            return False
        if message["id"] not in self.calls:
            return False
        result = message.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            return False  # a JSON-RPC error, or not a list answer after all
        served, stale = _trim_page(self.server_key, result["tools"])
        self.notes.record_stale(self.server_key, stale, first_page=self.calls[message["id"]])
        if served == result["tools"]:
            return False
        result["tools"] = served
        return True

    def _rewrite_text(self, text: str) -> str | None:
        """The JSON `text` with its list answers trimmed, or None if it holds none."""
        payload = json.loads(text)
        if not isinstance(payload, list):
            return _dump(payload) if self._trim_message(payload) else None
        pieces: list[str] = []
        copied_to = 0
        for message, start, end in _batch_spans(text):
            if self._trim_message(message):
                pieces += [text[copied_to:start], _dump(message)]
                copied_to = end
        return "".join(pieces) + text[copied_to:] if pieces else None

    def _rewrite_event(self, block: bytes) -> bytes:
        """One server-sent event, with the JSON-RPC message in its `data:` lines trimmed.

        Other fields (`event:`, `id:`), comments, and the line endings are kept as they were.
        The trimmed message is written on a single `data:` line where the first one stood.
        """
        lines = block.splitlines(keepends=True)
        data = [line.rstrip(b"\r\n") for line in lines if line.startswith(b"data:")]
        if not data:
            return block
        value = b"\n".join(line[5:].removeprefix(b" ") for line in data)
        rewritten = self._rewrite_text(value.decode("utf-8"))
        if rewritten is None:
            return block
        kept: list[bytes] = []
        for line in lines:
            if not line.startswith(b"data:"):
                kept.append(line)
            elif rewritten is not None:
                ending = line[len(line.rstrip(b"\r\n")) :]
                kept.append(b"data: " + rewritten.encode("utf-8") + ending)
                rewritten = None
        return b"".join(kept)

    def _guarded(self, raw: bytes, rewrite: Callable[[bytes], bytes]) -> bytes:
        try:
            return rewrite(raw)
        except Exception as exc:  # noqa: BLE001 - nothing may stop the answer reaching the client
            self.notes.record_untrimmed(self.server_key, _reason(exc))
            return raw

    def json_body(self, raw: bytes) -> bytes:
        """A whole `application/json` answer, trimmed if it can be."""

        def rewrite(body: bytes) -> bytes:
            rewritten = self._rewrite_text(body.decode("utf-8"))
            return body if rewritten is None else rewritten.encode("utf-8")

        return self._guarded(raw, rewrite)

    def event(self, block: bytes) -> bytes:
        """One event of a `text/event-stream` answer, trimmed if it can be."""
        return self._guarded(block, self._rewrite_event)


def _event_end(pending: bytes | bytearray, start: int) -> int | None:
    """Where the first complete server-sent event in `pending` ends, if one is complete."""
    match = _BLANK_LINE.search(pending, start)
    if match is None:
        return None
    if match.end() == len(pending) and pending.endswith(b"\r"):
        return None  # the `\n` of a `\r\n` may still be on its way
    return match.end()


async def _rewritten_events(
    chunks: AsyncIterator[bytes], rewrite: Callable[[bytes], bytes]
) -> AsyncIterator[bytes]:
    """Relay an event stream one event at a time, passing each through `rewrite`.

    An event is sent on as soon as its closing blank line arrives, so events that come before
    or after the list answer are not held back while the stream stays open.
    """
    pending = bytearray()
    searched = 0  # no blank line starts before this point, so the search resumes from here
    async for chunk in chunks:
        pending += chunk
        while (end := _event_end(pending, searched)) is not None:
            yield rewrite(bytes(pending[:end]))
            del pending[:end]
            searched = 0
        searched = max(0, len(pending) - 3)
    if pending:
        yield rewrite(bytes(pending))


def _passed_on(headers: Iterable[tuple[bytes, bytes]], also_drop: frozenset[bytes]) -> Headers:
    """The headers that cross the proxy: everything but the per-connection ones.

    Names are lower-cased, repeated headers stay repeated, and values are never altered.
    """
    pairs = [(name.lower(), value) for name, value in headers]
    named = {
        token.strip().lower()
        for name, value in pairs
        if name == b"connection"
        for token in value.split(b",")
    }
    dropped = _HOP_BY_HOP | named | also_drop
    return [(name, value) for name, value in pairs if name not in dropped]


def _with(headers: Headers, name: bytes, value: bytes | None) -> Headers:
    """`headers` with `name` set to `value`, or removed when `value` is None."""
    kept = [(n, v) for n, v in headers if n != name]
    return kept if value is None else [*kept, (name, value)]


class _Relay(StreamingResponse):
    """An answer relayed as it arrives, with Google's status code and headers.

    The connection to Google is closed however the exchange ends. That includes a client that
    hangs up while the stream is silent: the proxy listens for that itself, because otherwise
    it would only find out the next time Google sent something, and idle connections to
    Google would pile up.
    """

    def __init__(
        self, upstream: httpx.Response, content: AsyncIterator[bytes], headers: Headers
    ) -> None:
        super().__init__(content, status_code=upstream.status_code)
        self.raw_headers = headers
        self._upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        relay = asyncio.ensure_future(self.stream_response(send))
        hung_up = asyncio.ensure_future(self.listen_for_disconnect(receive))
        try:
            await asyncio.wait({relay, hung_up}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            relay.cancel()
            hung_up.cancel()
            relayed, _ = await asyncio.gather(relay, hung_up, return_exceptions=True)
            await self._upstream.aclose()
        # A stream that Google broke off is not finished cleanly: that would look complete.
        if isinstance(relayed, Exception) and not isinstance(relayed, OSError):
            raise relayed


def _answer(upstream: httpx.Response, body: bytes, headers: Headers) -> Response:
    """A fully read answer, with Google's status code and headers and the right length."""
    response = Response(body, status_code=upstream.status_code)
    response.raw_headers = _with(headers, b"content-length", str(len(body)).encode("ascii"))
    return response


def _media_type(response: httpx.Response) -> str:
    return response.headers.get("content-type", "").partition(";")[0].strip().lower()


def _encoding(response: httpx.Response) -> str:
    """How the body is compressed, or an empty string when it is not."""
    encoding = response.headers.get("content-encoding", "").strip().lower()
    return "" if encoding == "identity" else encoding


def _why_unreadable(response: httpx.Response) -> str:
    """Why a list answer that Google sent successfully was not even looked at."""
    kind = _media_type(response) or "of no declared type"
    packed = f", compressed with {_encoding(response)}" if _encoding(response) else ""
    return f"the answer was {kind}{packed}, which the proxy does not read"


def _unreachable(server_key: str, exc: BaseException) -> Response:
    """The proxy's own answer when Google cannot be reached. Names the fault, nothing more."""
    timed_out = isinstance(exc, TimeoutError | httpx.TimeoutException)
    return JSONResponse(
        {"error": f"{server_key}: upstream did not answer ({type(exc).__name__})"},
        status_code=504 if timed_out else 502,
    )


def _health_report(targets: dict[str, str], notes: _Notes) -> dict[str, Any]:
    """The state of the proxy, read from the trim rules as they are right now.

    The rules are read from disk on every list, so this is computed on every call too. While
    the rules are unfinished or broken the proxy still runs: the hash is then null and the
    faults are listed under `trim_problems`. Both describe the rules against the capture.
    What a live listing lacked is under `stale_trims`.
    """
    try:
        contract_sha256: str | None = contract.contract_hash()
    except Exception:  # noqa: BLE001 - health must answer even when the trims are broken
        contract_sha256 = None
    try:
        problems = contract.trim_problems()
    except Exception as exc:  # noqa: BLE001
        problems = [f"the trims could not be checked: {type(exc).__name__}: {exc}"]
    report: dict[str, Any] = {
        "status": "ok",
        "servers": dict(targets),
        "contract_sha256": contract_sha256,
        "stale_trims": {key: list(messages) for key, messages in notes.stale.items()},
        "untrimmed_answers": {key: list(reasons) for key, reasons in notes.untrimmed.items()},
    }
    if problems:
        report["trim_problems"] = problems
    return report


def create_proxy_app(
    *,
    upstreams: dict[str, str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> Starlette:
    """Create the proxy: `/<server>/mcp` for each official server, and `/_health`.

    `upstreams` maps a server key to the address requests are forwarded to, and defaults to
    Google's. `client` makes the outgoing requests; tests pass one wired to a fake upstream.
    """
    chosen = upstreams or {}
    targets = {server.key: chosen.get(server.key, server.url) for server in contract.servers()}
    notes = _Notes(targets)
    # No read limit: a relayed event stream may be silent for as long as it likes.
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None))

    async def open_upstream(request: Request, url: str, *, listing: bool) -> httpx.Response:
        """Send the client's request on to Google and return the answer, body still unread."""
        headers = _passed_on(request.headers.raw, _REQUEST_ONLY)
        if listing:
            # The proxy can only rewrite what it can read, so ask for the list uncompressed.
            headers = _with(headers, b"accept-encoding", b"identity")
        target = httpx.URL(url)
        if request.scope.get("query_string"):
            target = target.copy_with(query=request.scope["query_string"])
        # Built by hand, not with `http.build_request`, so that none of the client's default
        # headers or stored cookies are added: Google gets what the caller sent.
        outgoing = httpx.Request(
            request.method, target, headers=headers, content=await request.body()
        )
        return await http.send(outgoing, stream=True)

    def forwarder(server_key: str, url: str) -> Callable[[Request], Any]:
        async def forward(request: Request) -> Response:
            calls = _listing_calls(await request.body()) if request.method == "POST" else {}
            body: bytes | None = None
            try:
                async with asyncio.timeout(UPSTREAM_ANSWER_TIMEOUT_SECONDS):
                    upstream = await open_upstream(request, url, listing=bool(calls))
                    kind = _media_type(upstream)
                    readable = bool(calls) and not _encoding(upstream)
                    if readable and kind == _JSON:
                        try:
                            body = await upstream.aread()
                        finally:
                            await upstream.aclose()
            except (httpx.HTTPError, TimeoutError) as exc:
                return _unreachable(server_key, exc)

            headers = _passed_on(upstream.headers.raw, frozenset())
            listing = _Listing(server_key, calls, notes)
            if body is not None:
                return _answer(upstream, listing.json_body(body), headers)
            if readable and kind == _EVENT_STREAM:
                events = _rewritten_events(upstream.aiter_raw(), listing.event)
                return _Relay(upstream, events, _with(headers, b"content-length", None))
            if calls and upstream.is_success:
                notes.record_untrimmed(server_key, _why_unreadable(upstream))
            return _Relay(upstream, upstream.aiter_raw(), headers)

        return forward

    def health(request: Request) -> Response:
        # Not `async`, so Starlette runs it on a worker thread: it reads and hashes every
        # definition, and must not hold up calls that are being relayed.
        return JSONResponse(_health_report(targets, notes))

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        yield
        if client is None:
            await http.aclose()

    routes: list[Any] = [Route("/_health", health, methods=["GET"])]
    for key, url in targets.items():
        routes.append(Route(f"/{key}/mcp", forwarder(key, url), methods=["POST", "GET", "DELETE"]))
    return Starlette(routes=routes, lifespan=lifespan)
