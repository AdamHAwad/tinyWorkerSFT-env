"""Full live-mode integration with real Pi and exclusively synthetic HTTP peers."""

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from tests import fakes
from tests.support import serving
from tests.test_chat import SocketCase
from tweval import env


class LivePathTest(SocketCase):
    async def asyncSetUp(self):
        self.google = fakes.GoogleFixture()
        self.provider = []
        await super().asyncSetUp()
        (self.home / "client.json").write_text(json.dumps(fakes.CLIENT))
        origin, _ = await self.stack.enter_async_context(
            serving(lambda _: fakes.provider(self.provider))
        )
        self.profile.directory.mkdir()
        self.config = json.dumps(fakes.models_config(origin))
        (self.profile.directory / "models.json").write_text(self.config)
        await self.send("refresh")
        setup = await self.receive()
        self.assertIn(fakes.MODEL, setup["models"], setup)
        self.assertEqual(len(setup["models"]), 2)
        self.assertNotIn("private-provider-header", json.dumps(setup))
        self.assertNotIn("ignored-test-value", json.dumps(setup))
        self.assertNotIn(origin, json.dumps(setup))

    def upstream(self, request):
        return self.google(request)

    async def sign_in(self, deny=False):
        await self.send("connect", services={"tasks": "read"})
        event = await self.receive()
        self.assertEqual(event["type"], "signIn")
        # Inspect redirects without following them outside the loopback test server.
        login = await self.http.get(event["url"])
        self.assertEqual(login.status_code, 303)
        self.assertEqual((await self.http.get(event["url"])).status_code, 400)
        target = urlsplit(login.headers["location"])
        self.assertEqual(target.hostname, "accounts.google.com")
        params = parse_qs(target.query)
        self.assertEqual(params["redirect_uri"], [self.origin + "/"])
        self.assertEqual(params["scope"], ["https://www.googleapis.com/auth/tasks.readonly"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertNotIn("client_secret", params)
        self.assertNotIn("code_verifier", params)
        state = params["state"][0]
        self.assertEqual((await self.http.get("/?state=wrong&code=x")).status_code, 400)
        callback = {
            "state": state,
            **({"error": "access_denied"} if deny else {"code": "fake-code"}),
        }
        response = await self.http.get("/", params=callback)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/return")
        self.assertEqual((await self.http.get("/", params=callback)).status_code, 400)
        event = await self.receive()
        if deny:
            self.assertEqual(event["type"], "authError")
            self.assertFalse(self.google.exchanges)
            return
        self.assertGreater(event.pop("expiresIn"), 3500)
        self.assertEqual(event, {"type": "connected", "services": {"tasks": "read"}})
        exchange = self.google.exchanges[-1]
        digest = hashlib.sha256(exchange["code_verifier"][0].encode()).digest()
        self.assertEqual(
            params["code_challenge"][0], base64.urlsafe_b64encode(digest).decode().rstrip("=")
        )
        self.assertEqual(exchange["redirect_uri"], params["redirect_uri"])
        self.assertEqual(exchange["code"], ["fake-code"])
        self.assertFalse(self.google.calls)

    async def start_live(self):
        await self.send(
            "turn",
            mode="live",
            model=fakes.MODEL,
            message="Show my tasks",
            zone="America/Denver",
            providerConsent=True,
        )
        events = await self.until("approval")
        self.assertFalse(any(e["type"] == "verified" for e in events))
        self.assertEqual(events[-1]["source"], "local")
        self.assertEqual(events[-1]["name"], "list_tasks")
        self.assertEqual(events[-1]["arguments"], {})
        self.assertFalse(self.google.calls)
        return events

    async def choose(self, event, value):
        await self.send("decision", key=event["key"], allow=value)

    async def test_pi_oauth_discovery_and_bound_approval(self):
        await self.sign_in()
        events = await self.start_live()
        self.assertEqual(next(e for e in events if e["type"] == "started")["model"], fakes.MODEL)
        await self.choose(events[-1], True)
        events += await self.until("approval")
        self.assertEqual(events[-1]["source"], "google")
        self.assertNotIn(fakes.STATE, json.dumps(events))
        await self.choose(events[-1], True)
        events += await self.until("end")
        self.assertEqual(events[-1]["status"], "completed", events)
        self.assertEqual(sum(e["type"] == "verified" for e in events), 1)
        self.assertIn(
            "Sort the glass tiles",
            next(e["text"] for e in events if e["type"] == "answer" and e["text"]),
        )
        self.assertEqual(len(self.google.calls), 2)
        first, second = self.google.calls
        self.assertEqual(first["arguments"], second["arguments"])
        self.assertEqual(first["name"], second["name"])
        self.assertEqual(second["requestState"], fakes.STATE)
        self.assertEqual(
            second["inputResponses"]["approval_choice"],
            {"action": "accept", "content": {"approval_choice": "ALLOW_ONCE"}},
        )
        self.assertEqual(
            first["_meta"]["io.modelcontextprotocol/clientCapabilities"],
            {"elicitation": {"form": {}}},
        )
        self.assertTrue(all(r["model"] == fakes.MODEL["id"] for r in self.provider))
        prompt = self.provider[0]["messages"][0]["content"]
        self.assertIn(env.SYSTEM_PROMPT_TEMPLATE.splitlines()[0], prompt)
        self.assertIn("America/Denver", prompt)
        self.assertIn("Hard email rule", prompt)
        self.assertNotIn(str(self.home), prompt)
        self.assertEqual(
            [t["function"]["name"] for t in self.provider[0]["tools"]], ["tool_search"]
        )
        for key in (
            fakes.TOKEN,
            fakes.STATE,
            "test-only-client-placeholder",
            "private-provider-header",
        ):
            self.assertNotIn(key, json.dumps([self.provider, events]))
        await self.send("disconnect")
        await self.until("disconnected")
        self.assertFalse(self.app.state.bridges)
        self.assertIsNone(next(iter(self.app.state.sessions)).grant)
        self.assertEqual((self.profile.directory / "models.json").read_text(), self.config)
        self.assertEqual([p.name for p in self.profile.directory.iterdir()], ["models.json"])

    async def test_read_probe_bypasses_provider_and_discards_result(self):
        await self.sign_in()
        await self.send("check", service="tasks")
        events = await self.until("approval")
        self.assertTrue(events[-1]["check"])
        self.assertEqual(events[-1]["name"], "list_task_lists")
        self.assertFalse(self.google.calls)
        await self.choose(events[-1], True)
        events += await self.until("checked")
        self.assertEqual(events[-1]["status"], "completed")
        self.assertNotIn("PRIVATE LIST CONTENT", json.dumps(events))
        self.assertFalse(self.provider)

    async def test_cancelled_consent_and_missing_model_consent(self):
        await self.sign_in(deny=True)
        await self.send("turn", mode="live", model=fakes.MODEL, message="Show my tasks")
        self.assertEqual((await self.receive())["status"], "error")
        self.assertFalse(self.provider)
        self.assertFalse(self.google.listings)

    async def test_local_denial_prevents_google_dispatch(self):
        await self.sign_in()
        events = await self.start_live()
        await self.choose(events[-1], False)
        rest = await self.until("end")
        self.assertFalse(self.google.calls)
        self.assertFalse(any(e["type"] == "verified" for e in rest))

    async def test_google_denial_never_reports_verified(self):
        await self.sign_in()
        events = await self.start_live()
        await self.choose(events[-1], True)
        request = (await self.until("approval"))[-1]
        await self.choose(request, False)
        rest = await self.until("end")
        self.assertEqual(
            self.google.calls[-1]["inputResponses"]["approval_choice"]["content"],
            {"approval_choice": "DENY_ONCE"},
        )
        self.assertFalse(any(e["type"] == "verified" for e in rest))

    async def test_stop_revokes_unanswered_call(self):
        await self.sign_in()
        events = await self.start_live()
        await self.send("stop")
        self.assertEqual((await self.until("end"))[-1]["status"], "stopped")
        await self.choose(events[-1], True)
        await self.send("reset")
        await self.until("reset")
        self.assertFalse(self.google.calls)
        self.assertFalse(self.app.state.bridges)
