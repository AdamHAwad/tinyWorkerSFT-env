"""Real Pi 1.7 over RPC + a local provider + HTTP MCP. No provider login."""

import asyncio
import json
import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import websockets

from tests.support import serving
from workbench.common import SAMPLE
from workbench.pi import Profile
from workbench.server import create_app


class SocketCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)
        tmp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.home = Path(tmp).resolve()
        self.profile = Profile(self.home / "profile")
        self.transport = httpx.MockTransport(self.upstream)
        self.origin, self.app = await self.stack.enter_async_context(
            serving(
                lambda origin: create_app(
                    origin,
                    key="local-test",
                    profile=self.profile,
                    client_path=self.home / "client.json",
                    transport=self.transport,
                )
            )
        )
        self.http = await self.stack.enter_async_context(
            httpx.AsyncClient(base_url=self.origin, trust_env=False)
        )
        self.address = self.origin.replace("http:", "ws:") + "/chat"
        self.ws = await self.stack.enter_async_context(
            websockets.connect(self.address, origin=self.origin, proxy=None)
        )
        await self.ws.send("local-test")
        self.setup = await self.receive()
        self.assertEqual(self.setup["pi"], "1.7.0")
        self.assertEqual(self.setup["models"], [])

    def upstream(self, request):
        raise AssertionError("A mock session must never contact Google")

    async def send(self, kind, **values):
        await self.ws.send(json.dumps({"type": kind, **values}))

    async def receive(self):
        return json.loads(await asyncio.wait_for(self.ws.recv(), 15))

    async def until(self, kind):
        events = []
        while True:
            event = await self.receive()
            events.append(event)
            if event["type"] == kind:
                return events

    async def sample(self, text):
        await self.send(
            "turn", model=SAMPLE.public(), mode="mock", message=text, zone="Europe/Berlin"
        )
        events = await self.until("end")
        self.assertEqual(events[-1]["status"], "completed", events)
        self.assertFalse(any("args" in e or "result" in e for e in events))
        return [e["name"] for e in events if e.get("status") == "done"], "".join(
            e["text"] for e in events if e["type"] == "answer"
        )


class ChatTest(SocketCase):
    async def test_app_assets_use_explicit_browser_types(self):
        for path, expected in (
            ("/", "text/html"),
            ("/app.js", "text/javascript"),
            ("/reviews.js", "text/javascript"),
            ("/style.css", "text/css"),
            ("/mark.svg", "image/svg+xml"),
        ):
            with self.subTest(path=path):
                response = await self.http.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"].split(";")[0], expected)
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")
                self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_multi_turn_and_reset(self):
        calls, answer = await self.sample("List my tasks")
        self.assertEqual(calls, ["tool_search", "mcp__tasks__list_tasks"])
        self.assertIn("kiln shelf", answer)
        self.assertEqual(len(next(iter(self.app.state.bridges.values())).listed), 9)
        self.assertIn("Blue cups", (await self.sample("Add a task: Blue cups"))[1])
        self.assertIn("Wheel throwing class", (await self.sample("Check my calendar"))[1])
        self.assertIn("Blue cups", (await self.sample("List tasks"))[1])
        await self.send("reset")
        await self.until("reset")
        self.assertFalse(self.app.state.bridges)
        self.assertEqual(self.app.state.store.count(), 0)
        self.assertNotIn("Blue cups", (await self.sample("List my tasks"))[1])
        await self.ws.close()
        async with asyncio.timeout(5):
            while self.app.state.bridges:
                await asyncio.sleep(0.01)
        self.assertFalse(self.app.state.sessions)
        self.assertEqual(self.app.state.store.count(), 0)

    async def test_reject_invalid_or_live_sample(self):
        for override in ({"mode": "live"}, {"message": "/login"}, {"model": {"id": "absent"}}):
            data = {"mode": "mock", "model": SAMPLE.public(), "message": "Hello", **override}
            await self.send("turn", **data)
            self.assertEqual((await self.receive())["status"], "error")
        self.assertFalse(self.app.state.bridges)

    async def test_stop_and_continue_safely(self):
        await self.send("turn", model=SAMPLE.public(), mode="mock", message="List my tasks")
        await self.send("stop")
        self.assertEqual((await self.until("end"))[-1]["status"], "stopped")
        self.assertFalse(self.app.state.bridges)
        self.assertEqual(self.app.state.store.count(), 0)
        self.assertIn("kiln shelf", (await self.sample("List tasks"))[1])

    async def test_origin_host_and_capability(self):
        with self.assertRaises(websockets.exceptions.InvalidStatus):
            async with websockets.connect(
                self.address, origin="https://example.invalid", proxy=None
            ):
                self.fail("wrong origin accepted")
        async with websockets.connect(self.address, origin=self.origin, proxy=None) as ws:
            await ws.send("wrong")
            with self.assertRaises(websockets.exceptions.ConnectionClosedError):
                await ws.recv()
        self.assertEqual(
            (await self.http.get("/", headers={"Host": "example.invalid"})).status_code, 403
        )
        self.assertEqual((await self.http.post("/gmail/mcp", json={})).status_code, 403)
        self.assertEqual((await self.http.get("/_episodes")).status_code, 404)
        self.assertEqual((await self.http.get("/auth.json")).status_code, 404)
