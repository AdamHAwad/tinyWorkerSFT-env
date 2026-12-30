"""Expose one chat's Workspace to Pi, using only a revocable loopback capability."""

from __future__ import annotations

import asyncio
import secrets

import httpx
from starlette.responses import JSONResponse, Response

from tweval import contract, env

from . import sample
from .common import SAMPLE, Emit, Model, Problem
from .google import FORBIDDEN_MAIL, Google

SERVICES = {s.key for s in contract.servers()}
LIVE_TIMEOUT = 240  # room for two explicit human decisions


def tool_error(text):
    return {"isError": True, "content": [{"type": "text", "text": text}]}


class Bridge:
    def __init__(
        self,
        origin: str,
        model: Model,
        emit: Emit,
        *,
        mock: httpx.AsyncClient,
        episode: str | None,
        live: Google | None,
    ):
        if bool(episode) == bool(live) or (live and model == SAMPLE):
            raise Problem("Choose either a mock workspace or an authorized live connection.")
        self.origin, self.model, self.emit = origin, model, emit
        self.mock, self.episode, self.live = mock, episode, live
        self.capability = secrets.token_urlsafe(40)
        self.services = set(live.grant.services) if live else SERVICES
        self.listed = set()
        self.ready = asyncio.Event()
        self.active = False
        self.searches = self.calls = 0
        self.pending = set()
        self.inflight = {}

    def config(self):
        config = env.build_mcp_json(self.origin, self.capability)
        servers = config["mcpServers"]
        for key in list(servers):
            if key not in self.services:
                del servers[key]
            elif self.live:
                servers[key]["timeout"] = LIVE_TIMEOUT
        return config

    async def cancel_pending(self):
        self.active = False
        tasks = list(self.pending)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def mcp(self, service, payload):
        method, params = payload.get("method"), payload.get("params") or {}
        if method in ("notifications/initialized", "notifications/cancelled"):
            if method == "notifications/cancelled":
                interrupted = self.inflight.get((service, params.get("requestId")))
                if interrupted:
                    interrupted.cancel()
            return Response(status_code=202)
        if "id" not in payload or method not in {"initialize", "ping", "tools/list", "tools/call"}:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "error": {"code": -32601, "message": "Unsupported method"},
                }
            )
        call_id = (service, payload["id"])
        if method == "tools/call":
            if not self.active:
                return Response(status_code=403)
            if call_id in self.inflight:
                return Response(status_code=409)
            self.calls += 1
            if self.calls + self.searches > env.MAX_TOOL_CALLS_PER_EPISODE:
                return Response(status_code=429)
            if service == "gmail" and params.get("name") in FORBIDDEN_MAIL:
                return self.result(
                    payload, tool_error("Email is draft-only. Save a draft instead.")
                )
            self.inflight[call_id] = asyncio.current_task()
        try:
            if self.live:
                response = await self.live_rpc(service, method, params, payload)
            else:
                # The actual environment mock runs in-process. Its control routes
                # and episode registry are never mounted on a listening socket.
                reply = await self.mock.post(
                    f"/{service}/mcp",
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {self.episode}",
                        "Accept": "application/json, text/event-stream",
                    },
                )
                response = JSONResponse(reply.json(), status_code=reply.status_code)
            if method == "tools/list" and response.status_code == 200:
                self.listed.add(service)
                if self.listed == self.services:
                    self.ready.set()
            return response
        except Problem as exc:
            await self.emit({"type": "notice", "message": f"{service} · {exc}"})
            if method == "tools/call":
                return self.result(payload, tool_error(str(exc)))
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {"code": -32603, "message": str(exc)},
                }
            )
        finally:
            if method == "tools/call":
                self.inflight.pop(call_id, None)

    @staticmethod
    def result(request, data):
        return JSONResponse({"jsonrpc": "2.0", "id": request["id"], "result": data})

    async def live_rpc(self, service, method, params, payload):
        if method == "initialize":
            data = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": service, "version": "1"},
            }
        elif method == "tools/list":
            data = {"tools": await self.live.discover(service)}
        elif method == "tools/call":
            # Discard any model-supplied metadata or approval state.
            data = await self.live.call(service, params["name"], params.get("arguments", {}))
        else:
            data = {}
        return self.result(payload, data)


async def dispatch(request):
    """All agent routes require a per-chat bearer. Browser cookies never authorize them."""
    auth = request.headers.get("authorization", "")
    bridge = (
        request.app.state.bridges.get(auth.removeprefix("Bearer "))
        if auth.startswith("Bearer ")
        else None
    )
    if not bridge or request.headers.get("origin"):
        return Response(status_code=403)
    service = request.path_params.get("service")
    task = asyncio.current_task()
    bridge.pending.add(task)
    try:
        if service:
            if service not in bridge.services:
                return Response(status_code=404)
            return await bridge.mcp(service, await request.json())
        if bridge.model == SAMPLE and bridge.active and not bridge.live:
            return sample.complete(await request.json())
        return Response(status_code=403)
    except asyncio.CancelledError:
        return Response(status_code=409)
    except Exception:
        # Never let a request, model response or account payload enter a traceback.
        return Response(status_code=502)
    finally:
        bridge.pending.discard(task)
