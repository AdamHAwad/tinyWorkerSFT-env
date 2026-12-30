"""Loopback host for a single participant. No analytics, database or account log."""

from __future__ import annotations

import asyncio
import secrets
import time
from contextlib import asynccontextmanager, suppress
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from tweval.mock import create_mock_app

from . import ROOT
from .bridge import dispatch
from .common import Problem
from .pi import Profile
from .session import Session

WEB = ROOT / "web"


class NoCookies(DefaultCookiePolicy):
    """The transport is shared across tabs. Only per-request bearers identify a caller."""

    def set_ok(self, cookie, request):
        return False


POLICY = (
    "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
    "connect-src 'self' {socket}; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


async def authorize(request):
    ticket = request.path_params["ticket"]
    for session in tuple(request.app.state.sessions):
        attempt = session.consent
        if attempt and attempt.ticket == ticket:
            try:
                location = attempt.start(ticket)
            except Problem:
                break
            response = RedirectResponse(location, 303)
            response.set_cookie(
                "tw_" + attempt.state[:16],
                attempt.binding,
                max_age=300,
                httponly=True,
                samesite="lax",
            )
            return response
    return PlainTextResponse("Start a new sign-in from the app.", 400)


async def callback(request):
    state = request.query_params.get("state", "")
    for session in tuple(request.app.state.sessions):
        attempt = session.consent
        if not attempt or attempt.state != state:
            continue
        cookie = "tw_" + state[:16]
        try:
            code = "" if "error" in request.query_params else request.query_params.get("code", "")
            grant = await attempt.exchange(
                request.app.state.http, state, request.cookies.get(cookie, ""), code
            )
            # Disconnect, a new sign-in or tab closure wins any race with exchange.
            if session.consent is not attempt:
                grant.clear()
                break
            session.grant = grant
            session.consent = None
            await session.emit(
                {
                    "type": "connected",
                    "services": grant.services,
                    "expiresIn": max(0, int(grant.expires - time.monotonic())),
                }
            )
        except Problem as exc:
            if attempt.spent and session.consent is attempt:
                session.consent = None
                await session.emit({"type": "authError", "message": str(exc)})
            else:
                break
        response = RedirectResponse("/return", 303)
        response.delete_cookie(cookie)
        return response
    return PlainTextResponse("Unknown, expired or already used sign-in. Return to the app.", 400)


async def home(request):
    if request.url.query:
        return await callback(request)
    return FileResponse(WEB / "index.html", media_type="text/html")


async def asset(request):
    name = request.path_params["file"]
    if name == "return":
        return PlainTextResponse(
            "Return to tinyWorker to check the connection. You can close this tab."
        )
    if name not in {"app.js", "ui.js", "study.js", "reviews.js", "style.css", "mark.svg"}:
        return PlainTextResponse("Not found", 404)
    # Windows can register .js as plain text. Module scripts require an explicit MIME type.
    mime = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
    return FileResponse(WEB / name, media_type=mime[Path(name).suffix])


async def socket(ws):
    host = ws.app.state
    if ws.headers.get("origin") != host.origin or ws.headers.get("host") != host.origin[7:]:
        return await ws.close()
    await ws.accept()
    try:
        auth = await asyncio.wait_for(ws.receive_text(), 5)
        if not secrets.compare_digest(auth.encode(), host.key.encode()):
            return await ws.close(code=1008)
        await Session(ws).serve()
    except WebSocketDisconnect:
        pass
    except Exception:
        with suppress(RuntimeError, WebSocketDisconnect):
            await ws.close(code=1011)


def create_app(
    origin: str,
    *,
    key: str,
    profile: Profile,
    client_path: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
):
    @asynccontextmanager
    async def lifespan(app):
        mock, app.state.store = create_mock_app()
        async with (
            mock.router.lifespan_context(mock),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=mock),
                base_url="http://localhost",
                trust_env=False,
            ) as local,
            httpx.AsyncClient(transport=transport, trust_env=False, timeout=30) as remote,
        ):
            remote.cookies.jar.set_policy(NoCookies())
            app.state.mock, app.state.http = local, remote
            yield

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", home),
            Route("/authorize/{ticket}", authorize),
            WebSocketRoute("/chat", socket),
            Route("/{service}/mcp", dispatch, methods=["POST"]),
            Route("/sample/v1/chat/completions", dispatch, methods=["POST"]),
            Route("/{file}", asset),
        ],
    )
    app.state.origin, app.state.key = origin, key
    app.state.profile, app.state.client_path = profile, client_path
    app.state.sessions, app.state.bridges = set(), {}

    async def local(request, call_next):
        if request.headers.get("host") != origin[7:]:
            return PlainTextResponse("Invalid host", 403)
        try:
            response = await call_next(request)
        except Exception:
            response = PlainTextResponse("Request failed.", 500)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Security-Policy": POLICY.format(socket=origin.replace("http:", "ws:", 1)),
            }
        )
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=local)
    return app
