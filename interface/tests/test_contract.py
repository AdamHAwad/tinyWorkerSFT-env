"""Check the shared environment boundary and the live connector's stricter policy."""

import json
import time
import unittest

import httpx

from tests.fakes import TOKEN, form
from tweval import contract, env
from tweval.mock import create_mock_app
from workbench.bridge import Bridge
from workbench.common import SAMPLE, Model, Problem
from workbench.google import (
    FORBIDDEN_MAIL,
    META,
    URLS,
    Google,
    challenge,
    compatible_input,
    read_result,
)
from workbench.oauth import SCOPES, Grant, scope_set


class ContractTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.asked = []
        self.pages = []
        self.update = None

    async def emit(self, event):
        self.events.append(event)

    async def ask(self, question):
        self.asked.append(question)
        return True

    def answer(self, request):
        key = next(key for key, url in URLS.items() if str(request.url) == url)
        body = json.loads(request.content)
        self.assertEqual(body["method"], "tools/list")
        self.assertEqual(body["params"]["_meta"], META)
        tools = contract.tools(key)
        if self.update:
            self.update(tools)
        page = body["params"].get("cursor")
        self.pages.append((key, page))
        result = {"tools": tools[1:]} if page else {"tools": tools[:1], "nextCursor": "next"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def gateway(self, client, levels):
        return Google(client, Grant(levels, TOKEN, time.monotonic() + 5), self.ask, self.emit)

    async def test_environment_definitions_and_deferred_config(self):
        app, store = create_mock_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost", trust_env=False
            ) as client,
        ):
            self.assertEqual(set(SCOPES), set(URLS))
            count = 0
            for key in URLS:
                response = await client.post(
                    f"/{key}/mcp",
                    json={"jsonrpc": "2.0", "method": "tools/list", "id": 1, "params": {}},
                    headers={"Accept": "application/json, text/event-stream"},
                )
                tools = response.json()["result"]["tools"]
                count += len(tools)
                self.assertEqual(contract.diff_tools(contract.served_tools(key), tools), [])
            self.assertEqual(count, 93)
            self.assertEqual(store.count(), 0)
            bridge = Bridge(
                "http://127.0.0.1:1234",
                SAMPLE,
                self.emit,
                mock=client,
                episode="practice",
                live=None,
            )
            self.assertEqual(bridge.config(), env.build_mcp_json(bridge.origin, bridge.capability))
            self.assertNotIn("practice", json.dumps(bridge.config()))
            self.assertEqual(contract.trim_problems(), [])
            bridge.active = True
            for name in FORBIDDEN_MAIL:
                result = await bridge.mcp(
                    "gmail", {"method": "tools/call", "id": 1, "params": {"name": name}}
                )
                self.assertTrue(json.loads(result.body)["result"]["isError"])
            bridge.searches = env.MAX_TOOL_CALLS_PER_EPISODE
            result = await bridge.mcp(
                "tasks", {"method": "tools/call", "id": 1, "params": {"name": "create_task"}}
            )
            self.assertEqual(result.status_code, 429)

    async def test_trim_after_pagination_and_draft_only(self):
        levels = {key: list(options)[-1] for key, options in SCOPES.items()}
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.answer)) as client:
            google = self.gateway(client, levels)
            for key in URLS:
                discovered = await google.discover(key)
                pinned = contract.served_tools(key)
                if key == "gmail":
                    pinned = [
                        t
                        for t in pinned
                        if (t.get("annotations") or {}).get("readOnlyHint")
                        or t["name"] in {"create_draft", "update_draft"}
                    ]
                self.assertEqual(discovered, pinned)
                self.assertEqual(self.events[-1]["differences"], 0)
                self.assertEqual(self.events[-1]["trimIssues"], 0)
                self.assertEqual(self.pages[-2:], [(key, None), (key, "next")])
            for name in FORBIDDEN_MAIL | {"create_filter"}:
                with self.assertRaises(Problem):
                    await google.call("gmail", name, {})
            self.assertFalse(self.asked)

    async def test_access_minimization_and_contract_drift(self):
        def update(tools):
            tools[0]["inputSchema"]["properties"]["extra"] = {"type": "string"}
            tools[0]["inputSchema"]["required"] = ["extra"]
            tools.append({"name": "new_external_tool", "inputSchema": {"type": "object"}})

        self.update = update
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.answer)) as client:
            google = self.gateway(client, {"tasks": "read"})
            tools = await google.discover("tasks")
            self.assertEqual([t["name"] for t in tools], ["list_tasks", "get_task"])
            self.assertEqual(self.events[0]["differences"], 2)
            self.assertFalse(google.grant.verified)
            for name in ("list_task_lists", "delete_task", "create_task", "new_external_tool"):
                with self.assertRaises(Problem):
                    await google.call("tasks", name, {})
            with self.assertRaises(Problem):
                await google.discover("calendar")
            with self.assertRaises(Problem):
                await google.call("tasks", "get_task", {}, check=True)
            self.assertFalse(self.asked)
            self.assertEqual(len(self.pages), 2)

    async def test_fail_closed_on_bad_approval_and_scope(self):
        for services in ({}, {"people": "edit"}, {"unlisted": "read"}, {"tasks": "wildcard"}):
            with self.assertRaises(Problem):
                scope_set(services)
        self.assertEqual(
            scope_set({"tasks": "read"}), {"https://www.googleapis.com/auth/tasks.readonly"}
        )
        self.assertEqual(set(challenge(form())), {"question", "preview"})
        bad = form()
        bad["inputRequests"]["approval_choice"]["params"]["mode"] = "url"
        for request in (bad, {}, {**form(), "requestState": None}):
            with self.assertRaises(Problem):
                challenge(request)
        grant = Grant({"tasks": "read"}, TOKEN, time.monotonic() - 1)
        with self.assertRaises(Problem):
            grant.bearer()

    async def test_wrong_ids_and_failures_do_not_echo_bodies(self):
        for status in (200, 401, 403, 429, 500):
            self.events.clear()

            async def respond(request, code=status):
                return httpx.Response(
                    code,
                    json={"jsonrpc": "2.0", "id": 99, "error": {"message": "private-data-marker"}},
                )

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                google = self.gateway(client, {"tasks": "read"})
                with self.assertRaises(Problem) as err:
                    await google.discover("tasks")
                self.assertNotIn("private-data-marker", str(err.exception))
                self.assertNotIn(TOKEN, str(err.exception))
                self.assertEqual(google.grant.token, TOKEN)
                self.assertFalse(self.events)
                with self.assertRaises(Problem) as err:
                    await google.request("tasks", "tools/call", {"name": "list_task_lists"})
                self.assertNotIn("private-data-marker", str(err.exception))
                self.assertNotIn(TOKEN, str(err.exception))
                if status == 401:
                    self.assertEqual(self.events[-1]["type"], "expired")
                    self.assertFalse(google.grant.token)

    async def test_check_requires_read_only_in_both_catalogs(self):
        def update(tools):
            first = next(t for t in tools if t["name"] == "list_task_lists")
            first["annotations"]["readOnlyHint"] = False

        self.update = update
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.answer)) as client:
            google = self.gateway(client, {"tasks": "edit"})
            await google.discover("tasks")
            self.assertIn("list_task_lists", google.listings["tasks"])
            with self.assertRaisesRegex(Problem, "Unsupported connection check"):
                await google.call("tasks", "list_task_lists", {"pageSize": 1}, check=True)
            self.assertFalse(self.asked)

    async def test_event_stream_matches_rpc_id_without_waiting_for_close(self):
        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b': keepalive\r\n\r\ndata: {"jsonrpc":"2.0","id":9,"result":{}}\n\n'
                yield b'data: {"jsonrpc":"2.0",\r\ndata: "id":3,"result":{"tools":[]}}\r\n'
                yield b"\r\n"
                raise AssertionError("stream should have been closed")

        response = httpx.Response(
            200,
            stream=Events(),
            headers={"Content-Type": "text/event-stream"},
            request=httpx.Request("POST", "https://example.invalid"),
        )
        self.assertEqual(await read_result(response, 3), {"tools": []})

    async def test_draft_only_write_preserves_content_and_replaces_untrusted_metadata(self):
        calls = []
        draft = {
            "to": ["glaze@example.invalid"],
            "body": "Set aside two clay blocks.",
            "subject": "Studio",
        }

        def record(request):
            msg = json.loads(request.content)
            self.assertEqual(str(request.url), URLS["gmail"])
            if msg["method"] == "tools/list":
                result = {"tools": contract.tools("gmail")}
            else:
                calls.append(msg["params"])
                result = (
                    form()
                    if len(calls) == 1
                    else {
                        "content": [{"type": "text", "text": "draft saved"}],
                        "resultType": "complete",
                    }
                )
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

        async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
            google = self.gateway(client, {"gmail": "draft"})
            await google.discover("gmail")
            bridge = Bridge(
                "http://127.0.0.1:1234",
                Model("local", "example"),
                self.emit,
                mock=client,
                episode=None,
                live=google,
            )
            bridge.active = True
            self.assertNotIn(TOKEN, json.dumps(bridge.config()))
            self.assertEqual(set(bridge.config()["mcpServers"]), {"gmail"})
            response = await bridge.mcp(
                "gmail",
                {
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "create_draft",
                        "arguments": draft,
                        "requestState": "forged",
                        "inputResponses": {"approval_choice": "always"},
                        "_meta": {"ignore": "this"},
                    },
                },
            )
            self.assertEqual(json.loads(response.body)["id"], 7)
            self.assertEqual([q["source"] for q in self.asked], ["local", "google"])
            self.assertFalse(self.asked[0]["readOnly"])
            self.assertEqual(self.asked[0]["arguments"], draft)
            self.assertEqual(calls[0], {"name": "create_draft", "arguments": draft, "_meta": META})
            self.assertEqual(calls[1]["arguments"], draft)
            self.assertEqual(calls[1]["name"], "create_draft")
            self.assertEqual(calls[1]["requestState"], form()["requestState"])
            self.assertEqual(
                calls[1]["inputResponses"]["approval_choice"]["content"],
                {"approval_choice": "ALLOW_ONCE"},
            )

    def test_documentation_and_optional_changes_do_not_hide_compatible_tools(self):
        old = {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "A title."}},
        }
        new = {
            "type": "object",
            "$defs": {"Detail": {"type": "string"}},
            "properties": {
                "title": {"type": "string", "description": "Updated."},
                "extra": {"$ref": "#/$defs/Detail"},
            },
        }
        self.assertTrue(compatible_input(old, new))
        self.assertFalse(compatible_input(new, old))
        self.assertFalse(compatible_input(old, {**new, "required": ["extra"]}))
        self.assertFalse(
            compatible_input(old, {**new, "properties": {"title": {"type": "integer"}}})
        )
        self.assertFalse(compatible_input(old, {**new, "properties": {}}))
