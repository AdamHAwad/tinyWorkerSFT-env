"""Use a synthetic session key and exercise the bundled provider without an account."""

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import websockets
from starlette.applications import Starlette
from starlette.routing import Route

from tests.support import serving
from tests.test_chat import SocketCase
from workbench import pi, sample
from workbench.common import Model, Problem

KEY = "fictional-tab-marker-for-tests"
MODEL = Model("openrouter", "meta/muse-glimmer-30b")


class RouterSessionTest(SocketCase):
    async def use_key(self):
        await self.send("useOpenRouter", key=KEY)
        catalog = await self.receive()
        self.assertTrue(catalog["routerSession"])
        self.assertIn(MODEL.public(), catalog["models"])
        self.assertEqual({m["provider"] for m in catalog["models"]}, {"openrouter"})
        self.assertNotIn(KEY, json.dumps(catalog))
        self.assertNotIn(KEY, repr(next(iter(self.app.state.sessions)).profile))

    async def test_temporary_key_is_private_to_one_connection(self):
        self.profile.directory.mkdir()
        sentinel = self.profile.directory / "models.json"
        sentinel.write_text(
            json.dumps({"providers": {"openrouter": {"baseUrl": "http://invalid.invalid"}}})
        )
        await self.use_key()
        session = next(iter(self.app.state.sessions))
        self.assertIsNone(session.profile.directory)
        self.assertIsNone(self.profile.router_key)
        async with websockets.connect(self.address, origin=self.origin, proxy=None) as other:
            await other.send("local-test")
            second = json.loads(await other.recv())
            self.assertFalse(second["routerSession"])
            self.assertNotIn(KEY, json.dumps(second))
        async with session.profile.process(model=MODEL, system="Catalog test") as rpc:
            await rpc.verify(MODEL)
        with self.assertRaisesRegex(Problem, "only available"):
            async with session.profile.process(model=Model("other", "unrelated")):
                self.fail("Should not start another provider with the session key")
        await self.send("forgetOpenRouter")
        self.assertFalse((await self.receive())["routerSession"])
        self.assertIs(session.profile, self.profile)
        self.assertNotIn(KEY, sentinel.read_text())
        self.assertEqual(list(self.profile.directory.iterdir()), [sentinel])

    async def test_malformed_keys_and_endpoint_change_fail_closed(self):
        for key in (None, "", "tiny", "line1\nline2", "x" * 513):
            await self.send("useOpenRouter", key=key)
            event = await self.receive()
            self.assertEqual(event["type"], "notice")
            self.assertIsNone(next(iter(self.app.state.sessions)).profile.router_key)
        await self.use_key()
        async with next(iter(self.app.state.sessions)).profile.process(model=MODEL) as rpc:
            state = await rpc.query("get_state")
            state["model"]["baseUrl"] = "https://openrouter.ai.unexpected.invalid/api/v1"
            with patch.object(rpc, "query", return_value=state):
                with self.assertRaisesRegex(Problem, "endpoint"):
                    await rpc.verify(MODEL)

    async def test_bundled_openrouter_adapters_and_exact_routes(self):
        await self.use_key()
        profile = next(iter(self.app.state.sessions)).profile
        async with profile.process() as rpc:
            catalog = (await rpc.query("get_available_models"))["models"]
        routes = {(m["api"], m["baseUrl"]) for m in catalog if m["provider"] == "openrouter"}
        self.assertEqual(routes, set(pi.OPENROUTER_ROUTES))
        claude = Model("openrouter", "anthropic/claude-sonnet-4.6")
        async with profile.process(model=claude) as rpc:
            await rpc.verify(claude)
            state = await rpc.query("get_state")
            self.assertEqual(state["model"]["api"], "anthropic-messages")
            for wrong in ("https://openrouter.ai/api/v1", "https://unexpected.invalid/api"):
                state["model"]["baseUrl"] = wrong
                with patch.object(rpc, "query", return_value=state):
                    with self.assertRaisesRegex(Problem, "endpoint"):
                        await rpc.verify(claude)

    async def test_openrouter_tool_loop_with_fake_endpoint_and_forget(self):
        requests = []
        children = []

        async def respond(request):
            payload = await request.json()
            requests.append((request.headers.get("authorization") == "Bearer " + KEY, payload))
            return sample.complete(payload)

        app = Starlette(routes=[Route("/v1/chat/completions", respond, methods=["POST"])])
        async with serving(lambda _: app) as (origin, _):
            loopback = origin + "/v1"
            original = asyncio.create_subprocess_exec

            async def child(*args, **options):
                # Only this test sets an override. Production starts with an empty profile.
                environment = options["env"]
                folder = Path(environment["PI_CODING_AGENT_DIR"])
                has_key = environment.get("OPENROUTER_API_KEY") == KEY
                children.append(has_key)
                self.assertNotIn(KEY, str(args))
                if has_key:
                    self.assertFalse((folder / "auth.json").exists())
                    self.assertFalse((folder / "models.json").exists())
                    (folder / "models.json").write_text(
                        json.dumps({"providers": {"openrouter": {"baseUrl": loopback}}})
                    )
                return await original(*args, **options)

            with (
                patch.object(pi, "OPENROUTER_ROUTES", (("openai-completions", loopback),)),
                patch.object(asyncio, "create_subprocess_exec", child),
            ):
                await self.use_key()
                self.assertFalse(any(children))
                await self.sample("List my tasks")
                self.assertFalse(any(children))
                await self.send("reset")
                await self.until("reset")
                await self.send(
                    "turn",
                    mode="mock",
                    model=MODEL.public(),
                    providerConsent=True,
                    message="List my open tasks",
                    zone="UTC",
                )
                events = await self.until("end")
                self.assertEqual(events[-1]["status"], "completed", events)
                self.assertEqual(
                    [e["name"] for e in events if e.get("status") == "done"],
                    ["tool_search", "mcp__tasks__list_tasks"],
                )
                self.assertEqual(sum(children), 1)
                self.assertIn("kiln shelf", json.dumps(events))
                self.assertTrue(requests and all(ok for ok, _ in requests))
                self.assertNotIn(KEY, json.dumps([events, requests]))
                await self.send("forgetOpenRouter")
                self.assertFalse((await self.receive())["routerSession"])
                self.assertFalse(self.app.state.bridges)
                self.assertEqual(self.app.state.store.count(), 0)
                self.assertEqual(sum(children), 1)
