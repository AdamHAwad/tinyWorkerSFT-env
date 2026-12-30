"""One browser connection owns its Pi conversation, consent and pending approvals."""

from __future__ import annotations

import asyncio
import secrets
import sys
from contextlib import AsyncExitStack, suppress
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from starlette.websockets import WebSocketDisconnect

from tweval import env

from . import VERSION, sample
from .bridge import Bridge
from .common import SAMPLE, Model, Problem
from .google import CHECKS, Google
from .oauth import SCOPES, Consent, Grant


class Session:
    def __init__(self, socket):
        self.ws, self.host = socket, socket.app.state
        self.profile = self.host.profile
        self.models: list[Model] = []
        self.grant: Grant | None = None
        self.consent: Consent | None = None
        self.stack = AsyncExitStack()
        self.bridge: Bridge | None = None
        self.rpc = None
        self.task: asyncio.Task | None = None
        self.questions = {}
        self.question_lock = asyncio.Lock()
        self.send_lock = asyncio.Lock()

    async def emit(self, event):
        async with self.send_lock:
            await self.ws.send_json(event)

    async def refresh(self):
        self.models = []
        problem = None
        pi = None
        try:
            pi = await self.profile.check_version()
            self.models = await self.profile.models()
        except Problem as exc:
            problem = str(exc)
        except Exception:
            problem = "Pi model discovery failed. Check the isolated provider profile."
        await self.emit(
            {
                "type": "setup",
                "pi": pi,
                "version": VERSION,
                "portableProfile": self.profile.portable_name,
                "routerSession": self.profile.router_key is not None,
                "platform": sys.platform,
                "models": [m.public() for m in self.models],
                "sample": SAMPLE.public(),
                "problem": problem,
                "scopes": SCOPES,
                "googleReady": self.host.client_path is not None,
                "checks": list(CHECKS),
            }
        )

    async def ask(self, detail):
        # Serialize questions even if Pi issues multiple parallel tool calls.
        async with self.question_lock:
            key = secrets.token_urlsafe(24)
            decision = asyncio.get_running_loop().create_future()
            self.questions[key] = decision
            try:
                await self.emit({"type": "approval", "key": key, **detail})
                return await asyncio.wait_for(decision, 60)
            except TimeoutError:
                return False
            finally:
                self.questions.pop(key, None)
                await self.emit({"type": "dismiss", "key": key})

    def forget(self):
        if self.grant:
            self.grant.clear()
        self.grant = self.consent = None

    async def reset(self):
        await self.stack.aclose()
        self.bridge = self.rpc = None

    async def open_chat(self, model, live, zone):
        try:
            now = datetime.now(ZoneInfo(zone))
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            raise Problem("Use a valid IANA time zone.") from None
        google = episode = None
        if live:
            if not self.grant or model == SAMPLE:
                raise Problem("Authorize Google and select a configured Pi model for live use.")
            self.grant.bearer()
            google = Google(self.host.http, self.grant, self.ask, self.emit)
            # Surface permissions and contract changes before any provider request.
            for key in self.grant.services:
                if not await google.discover(key):
                    raise Problem(f"No compatible {key} tools. Check access and contract drift.")
        else:
            episode = self.host.store.register(sample.practice_account(now, zone))
            self.stack.callback(self.host.store.delete, episode)
        bridge = Bridge(
            self.host.origin, model, self.emit, mock=self.host.mock, episode=episode, live=google
        )
        self.bridge = bridge
        self.host.bridges[bridge.capability] = bridge
        self.stack.callback(self.host.bridges.pop, bridge.capability, None)
        system = env.render_system_prompt(now_iso=now.isoformat(), timezone=zone)
        self.rpc = await self.stack.enter_async_context(
            self.profile.process(
                model=model,
                system=system,
                mcp=bridge.config(),
                sample_config=sample.model_config(self.host.origin, bridge.capability)
                if model == SAMPLE
                else None,
            )
        )
        # Revoke pending approvals before waiting for Pi's process to terminate.
        self.stack.push_async_callback(bridge.cancel_pending)
        thinking = await self.rpc.verify(model)
        try:
            await asyncio.wait_for(bridge.ready.wait(), 15)
        except TimeoutError:
            raise Problem(
                "Pi did not load all selected Workspace services. Check the connection."
            ) from None
        await self.emit(
            {
                "type": "started",
                "model": model.public(),
                "thinking": thinking,
                "mode": "live" if live else "mock",
                "services": sorted(bridge.services),
            }
        )

    async def turn(self, payload):
        text = payload.get("message")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > 16000
            or text.lstrip().startswith("/")
        ):
            raise Problem(
                "Send a plain-language task up to 16,000 characters. Slash commands are disabled."
            )
        model = next(
            (m for m in [SAMPLE, *self.models] if m.public() == payload.get("model")), None
        )
        if not model or payload.get("mode") not in ("mock", "live"):
            raise Problem("Choose a listed model and workspace.")
        if model != SAMPLE and payload.get("providerConsent") is not True:
            raise Problem("Review what will be sent to the provider first.")
        live = payload["mode"] == "live"
        if not self.bridge:
            await self.open_chat(model, live, payload.get("zone") or "UTC")
        if self.bridge.model != model or bool(self.bridge.live) != live:
            raise Problem("Start a new chat before changing model or workspace.")
        if live:
            self.grant.bearer()

        async def output(event):
            if (
                event["type"] == "tool"
                and event["status"] == "running"
                and event["name"] == "tool_search"
            ):
                self.bridge.searches += 1
            await self.emit(event)

        self.bridge.active = True
        try:
            await self.rpc.prompt(text.strip(), output)
        finally:
            # A provider abort or MCP timeout can settle while an approval is
            # still queued. Never carry that approval into a subsequent turn.
            await self.bridge.cancel_pending()

    async def run(self, payload):
        """Only this task may drive Pi. The receive loop stays free to stop or approve."""
        status, problem = "completed", None
        check = payload.get("type") == "check"
        try:
            async with asyncio.timeout(env.TURN_INFRA_TIMEOUT_SECONDS):
                if check:
                    service = payload["service"]
                    if (
                        not self.grant
                        or service not in CHECKS
                        or service not in self.grant.services
                    ):
                        raise Problem("Choose an authorized service for the read check.")
                    google = Google(self.host.http, self.grant, self.ask, self.emit)
                    await google.discover(service)
                    await google.call(service, *CHECKS[service], check=True)
                else:
                    await self.turn(payload)
        except asyncio.CancelledError:
            status, problem = "stopped", "Stopped. Check for any changes already made."
        except TimeoutError:
            status, problem = "error", "The operation timed out. Check for changes before retrying."
        except Problem as exc:
            status, problem = "error", str(exc)
        except Exception:
            status, problem = "error", "The operation failed. Check Pi and Workspace setup."
        if status != "completed" and not check:
            await self.reset()
        await self.emit(
            {"type": "checked" if check else "end", "status": status, "message": problem}
        )

    async def stop(self):
        if self.task:
            if not self.task.done():
                self.task.cancel()
            with suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await self.task
            self.task = None

    async def handle(self, message):
        kind = message.get("type")
        if kind == "decision":
            question = self.questions.get(message.get("key"))
            if question and not question.done():
                question.set_result(message.get("allow") is True)
            return
        if kind == "stop":
            await self.stop()
            return
        if kind == "disconnect":
            await self.stop()
            await self.reset()
            self.forget()
            await self.emit({"type": "disconnected"})
            return
        if self.task and not self.task.done():
            raise Problem("Wait for the current request to finish.")
        if kind in ("turn", "check"):
            self.task = asyncio.create_task(self.run(message))
            # Install run's cancellation handler before consuming a queued Stop.
            await asyncio.sleep(0)
        elif kind in ("useOpenRouter", "forgetOpenRouter"):
            profile = self.host.profile
            if kind == "useOpenRouter":
                profile = profile.for_openrouter(message.pop("key", None))
            # Cancel the old Pi process before changing or discarding its credential.
            await self.reset()
            self.profile = profile
            await self.refresh()
        elif kind == "connect" and not self.grant:
            self.consent = Consent.load(
                self.host.client_path, self.host.origin + "/", message.get("services")
            )
            await self.emit({"type": "signIn", "url": "/authorize/" + self.consent.ticket})
        elif kind == "reset":
            await self.reset()
            await self.emit({"type": "reset"})
        elif kind == "refresh":
            await self.refresh()
        else:
            raise Problem("Unsupported action.")

    async def serve(self):
        self.host.sessions.add(self)
        try:
            await self.refresh()
            while True:
                message = await self.ws.receive_json()
                try:
                    await self.handle(message)
                except Problem as exc:
                    await self.emit({"type": "notice", "message": str(exc)})
                finally:
                    del message
        finally:
            self.host.sessions.discard(self)
            self.forget()
            self.profile = self.host.profile
            await self.stop()
            await self.reset()
