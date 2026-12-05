"""Single-process Streamable HTTP mock host serving all 9 official Workspace MCP servers.

Every server is mounted at `/<server>/mcp` (stateless Streamable HTTP with JSON responses).
Concurrent episodes are isolated in memory via `Authorization: Bearer <episode-id>`, with
control endpoints under `/_episodes` and `/_health`.
"""

from __future__ import annotations

import importlib
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Self

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from tweval import contract
from tweval.mock.core import Handler, bind_request_context, build_server
from tweval.state import WorkspaceState

WorldFactory = Callable[[str], WorkspaceState]


def discover_handlers() -> dict[str, dict[str, Handler]]:
    """Load `HANDLERS` from each implemented `tweval.mock.<server>` module."""
    table: dict[str, dict[str, Handler]] = {}
    for server in contract.servers():
        module_name = f"tweval.mock.{server.key}"
        try:
            mod = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name == module_name:
                table[server.key] = {}
                continue
            raise
        table[server.key] = dict(getattr(mod, "HANDLERS", {}))
    return table


class EpisodeStore:
    """Thread-safe in-memory registry mapping `episode_id` to its isolated `WorkspaceState`."""

    def __init__(self, world_factory: WorldFactory | None = None) -> None:
        self._lock = threading.RLock()
        self._episodes: dict[str, WorkspaceState] = {}
        self._world_factory = world_factory

    def register(self, world: WorkspaceState, episode_id: str | None = None) -> str:
        eid = episode_id or uuid.uuid4().hex
        with self._lock:
            self._episodes[eid] = world
        return eid

    def create(self, persona: str, episode_id: str | None = None) -> tuple[str, WorkspaceState]:
        if self._world_factory is None:
            raise KeyError(f"No world_factory configured to instantiate persona {persona!r}")
        world = self._world_factory(persona)
        eid = self.register(world, episode_id=episode_id)
        return eid, world

    def get(self, episode_id: str) -> WorkspaceState | None:
        with self._lock:
            return self._episodes.get(episode_id)

    def delete(self, episode_id: str) -> bool:
        with self._lock:
            return self._episodes.pop(episode_id, None) is not None

    def count(self) -> int:
        with self._lock:
            return len(self._episodes)


class _EpisodeRoutingMiddleware:
    """Bind the episode's `WorkspaceState` from `Authorization: Bearer <episode-id>`."""

    def __init__(self, app: ASGIApp, store: EpisodeStore, server_prefixes: tuple[str, ...]) -> None:
        self.app = app
        self.store = store
        self.server_prefixes = server_prefixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not any(
            path == prefix or path.startswith(prefix + "/") for prefix in self.server_prefixes
        ):
            await self.app(scope, receive, send)
            return

        auth_header: str | None = None
        for key, value in scope.get("headers", ()):
            if key.lower() == b"authorization":
                auth_header = value.decode("latin-1")
                break

        if not auth_header:
            with bind_request_context(None, None):
                await self.app(scope, receive, send)
            return

        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            response = JSONResponse(
                {"error": "Authorization header must be 'Bearer <episode-id>'"},
                status_code=401,
            )
            await response(scope, receive, send)
            return

        episode_id = token.strip()
        world = self.store.get(episode_id)
        if world is None:
            response = JSONResponse({"error": f"Unknown episode_id: {episode_id}"}, status_code=401)
            await response(scope, receive, send)
            return

        with bind_request_context(world, world.record_call):
            await self.app(scope, receive, send)


def create_mock_app(
    *,
    handlers_by_server: Mapping[str, Mapping[str, Handler]] | None = None,
    store: EpisodeStore | None = None,
    world_factory: WorldFactory | None = None,
) -> tuple[Starlette, EpisodeStore]:
    """Create the unified Starlette ASGI app serving all 9 official servers and control routes."""
    episode_store = store or EpisodeStore(world_factory=world_factory)
    handlers = dict(handlers_by_server) if handlers_by_server is not None else discover_handlers()

    server_keys = [server.key for server in contract.servers()]
    sub_apps: list[tuple[str, Any]] = []
    for key in server_keys:
        mcp = build_server(key, handlers.get(key, {}))
        http_app = mcp.http_app(path="/mcp", stateless_http=True, json_response=True)
        sub_apps.append((key, http_app))

    async def health(request: Request) -> Response:
        return JSONResponse(
            {
                "status": "ok",
                "servers": server_keys,
                "episodes": episode_store.count(),
            }
        )

    async def create_episode(request: Request) -> Response:
        body = await request.json()
        persona = body.get("persona")
        episode_id = body.get("episode_id")
        if not persona:
            return JSONResponse({"error": "Missing required field: persona"}, status_code=400)
        try:
            eid, world = episode_store.create(persona, episode_id=episode_id)
        except KeyError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(
            {
                "episode_id": eid,
                "persona": world.account.persona,
                "initial_snapshot": world.snapshot(),
            },
            status_code=201,
        )

    async def get_snapshot(request: Request) -> Response:
        eid = request.path_params["episode_id"]
        world = episode_store.get(eid)
        if world is None:
            return JSONResponse({"error": f"Unknown episode_id: {eid}"}, status_code=404)
        return JSONResponse(
            {
                "episode_id": eid,
                "snapshot": world.snapshot(),
                "audit_log": [entry.to_dict() for entry in world.audit_log],
                "contract_violations": world.contract_violations(),
            }
        )

    async def delete_episode(request: Request) -> Response:
        eid = request.path_params["episode_id"]
        deleted = episode_store.delete(eid)
        if not deleted:
            return JSONResponse({"error": f"Unknown episode_id: {eid}"}, status_code=404)
        return JSONResponse({"deleted": True, "episode_id": eid})

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for _, sub_app in sub_apps:
                await stack.enter_async_context(sub_app.lifespan(app))
            yield

    routes: list[Any] = [
        Route("/_health", health, methods=["GET"]),
        Route("/_episodes", create_episode, methods=["POST"]),
        Route("/_episodes/{episode_id}/snapshot", get_snapshot, methods=["GET"]),
        Route("/_episodes/{episode_id}", delete_episode, methods=["DELETE"]),
    ]
    for key, sub_app in sub_apps:
        routes.append(Mount(f"/{key}", app=sub_app))

    app = Starlette(routes=routes, lifespan=lifespan)
    prefixes = tuple(f"/{key}" for key in server_keys)
    app.add_middleware(_EpisodeRoutingMiddleware, store=episode_store, server_prefixes=prefixes)
    return app, episode_store


class MockHost:
    """In-process Uvicorn server bound to localhost for live HTTP MCP testing and eval runs."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        handlers_by_server: Mapping[str, Mapping[str, Handler]] | None = None,
        store: EpisodeStore | None = None,
        world_factory: WorldFactory | None = None,
    ) -> None:
        self.host = host
        self.requested_port = port
        self.app, self.store = create_mock_app(
            handlers_by_server=handlers_by_server,
            store=store,
            world_factory=world_factory,
        )
        self._socket: socket.socket | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def mcp_url(self, server_key: str) -> str:
        return f"{self.base_url}/{server_key}/mcp"

    def start(self, timeout: float = 10.0) -> MockHost:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.requested_port))
        sock.listen(128)
        self._socket = sock
        self.port = sock.getsockname()[1]

        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._server = server

        thread = threading.Thread(
            target=server.run,
            kwargs={"sockets": [sock]},
            daemon=True,
            name=f"tweval-mock-{self.port}",
        )
        self._thread = thread
        thread.start()

        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        with httpx.Client(timeout=1.0) as client:
            while time.monotonic() < deadline:
                try:
                    resp = client.get(f"{self.base_url}/_health")
                    if resp.status_code == 200:
                        return self
                except httpx.HTTPError as exc:  # pragma: no cover - startup poll
                    last_error = exc
                time.sleep(0.05)
        self.stop()
        raise RuntimeError(f"MockHost failed to become healthy on {self.base_url}: {last_error}")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
        self._server = None
        self._thread = None
        self._socket = None

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()
