"""Check the exact Pi process boundary without user configuration or inference."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from tests.support import serving
from tweval import env
from workbench.common import Model, Problem
from workbench.pi import RPC, Profile, child_environment


class ProfileTest(unittest.IsolatedAsyncioTestCase):
    async def test_slow_start_can_retry_without_leaving_a_process(self):
        class Stalled:
            returncode = None
            reaped = False

            async def communicate(self):
                await asyncio.Event().wait()

            def kill(self):
                self.returncode = -1

            async def wait(self):
                self.reaped = True

        child = Stalled()
        with (
            patch("workbench.pi.STARTUP_TIMEOUT", 0.01),
            patch("asyncio.create_subprocess_exec", return_value=child),
            self.assertRaisesRegex(Problem, "Refresh models"),
        ):
            await Profile(None).check_version()
        self.assertEqual(child.returncode, -1)
        self.assertTrue(child.reaped)

    async def test_existing_provider_variable_reaches_only_the_local_fixture(self):
        """Exercise Pi's native provider code and a rejection without a real account."""
        seen = []
        events = []

        async def reject(request):
            seen.append(request.headers.get("authorization") == "Bearer offline-sentinel")
            return JSONResponse(
                {"error": {"code": 401, "message": "fixture-private-body"}}, status_code=401
            )

        async def emit(event):
            events.append(event)

        app = Starlette(routes=[Route("/v1/chat/completions", reject, methods=["POST"])])
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, OPENROUTER_API_KEY="offline-sentinel"),
        ):
            root = Path(temp).resolve()
            async with serving(lambda _: app) as (origin, _):
                config = {"providers": {"openrouter": {"baseUrl": origin + "/v1"}}}
                (root / "models.json").write_text(json.dumps(config))
                profile = Profile(root, passed=("OPENROUTER_API_KEY",))
                model = Model("openrouter", "meta/muse-glimmer-30b")
                async with (
                    asyncio.timeout(20),
                    profile.process(model=model, system="Local fixture only.") as rpc,
                ):
                    # Fail closed before asking Pi to make a request.
                    state = await rpc.query("get_state")
                    self.assertEqual(state["model"]["baseUrl"], origin + "/v1")
                    self.assertEqual(state["model"]["provider"], model.provider)
                    self.assertEqual(state["model"]["id"], model.model_id)
                    with self.assertRaisesRegex(Problem, "authentication") as caught:
                        await rpc.prompt("Synthetic request", emit)
            self.assertEqual(seen, [True])
            public = json.dumps(events) + str(caught.exception)
            self.assertNotIn("fixture-private-body", public)
            self.assertNotIn("offline-sentinel", public)
            self.assertEqual([p.name for p in root.iterdir()], ["models.json"])

    async def test_real_pi_offline_catalog_is_opt_in(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(
                os.environ,
                {
                    "HOME": temp,
                    "PI_CODING_AGENT_DIR": str(Path(temp) / "unrelated"),
                    "GROQ_API_KEY": "only-a-synthetic-marker",
                    "OPENAI_API_KEY": "must-be-ignored",
                    "NODE_OPTIONS": "--invalid-option",
                },
            ),
        ):
            root = Path(temp).resolve()
            other = root / "unrelated"
            other.mkdir()
            sentinel = other / "settings.json"
            sentinel.write_text("unrelated settings")
            self.assertEqual(await Profile().models(), [])
            models = await Profile(passed=("GROQ_API_KEY",)).models()
            self.assertEqual({m.provider for m in models}, {"groq"})
            self.assertEqual(sentinel.read_text(), "unrelated settings")
            self.assertEqual(list(root.iterdir()), [other])
            self.assertEqual(list(other.iterdir()), [sentinel])

    def test_child_has_no_ambient_home_or_cli_overrides(self):
        root = Path("/tmp/example")
        with patch.dict(
            os.environ,
            {
                "GOOGLE_APPLICATION_CREDENTIALS": "never",
                "PI_OFFLINE": "0",
                "MY_PROVIDER_KEY": "synthetic",
            },
        ):
            child = child_environment(root, root / "agent", ("MY_PROVIDER_KEY",))
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", child)
            self.assertEqual(child["MY_PROVIDER_KEY"], "synthetic")
            self.assertEqual(child["PI_OFFLINE"], "1")
            self.assertEqual(child["HOME"], child["TMPDIR"])
            for name in ("PI_CODING_AGENT_DIR", "HOME", "NODE_OPTIONS", "HTTP_PROXY", "LD_PRELOAD"):
                with self.assertRaises(Problem):
                    child_environment(root, root / "agent", (name,))

    def test_only_dedicated_provider_files_staged(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            profile = Profile(base / "dedicated")
            profile.directory.mkdir()
            for name in ("settings.json", "mcp.json", "models.json", "auth.json", "AGENTS.md"):
                (profile.directory / name).write_text("{}")
            agent = base / "scratch"
            agent.mkdir()
            profile.stage(agent)
            self.assertEqual({p.name for p in agent.iterdir()}, {"auth.json", "models.json"})
            self.assertTrue((agent / "auth.json").is_symlink())
            self.assertFalse((agent / "models.json").is_symlink())


class FakePipe:
    def __init__(self, events):
        self.stdout = asyncio.StreamReader()
        for event in events:
            self.stdout.feed_data(json.dumps(event).encode() + b"\n")
        self.stdout.feed_eof()
        self.stdin = self

    def write(self, data):
        self.last = json.loads(data)

    async def drain(self):
        pass


class RPCTest(unittest.IsolatedAsyncioTestCase):
    async def test_output_limit_keeps_partial_answer_but_reports_failure(self):
        pipe = FakePipe(
            [
                {
                    "type": "response",
                    "id": "1",
                    "success": True,
                    "data": {"disposition": "started"},
                },
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "stopReason": "length",
                        "content": [{"type": "text", "text": "The first item is"}],
                    },
                },
                {"type": "agent_settled", "aborted": False},
            ]
        )
        events = []

        async def emit(event):
            events.append(event)

        with self.assertRaisesRegex(Problem, "Incomplete response"):
            await RPC(pipe).prompt("List my tasks", emit)
        self.assertEqual(events, [{"type": "answer", "text": "The first item is"}])

    async def test_provider_failure_shows_only_a_safe_category(self):
        for description, category in (
            ("401: ", "authentication"),
            ("402 ", "credit"),
            ("403: ", "permissions"),
            ("404: no endpoints support tool use ", "support tools"),
            ("404: ", "routing"),
            ("429: ", "quota"),
            ("400: context length ", "context"),
            ("400: ", "parameters"),
            ("502: ", "server error"),
            ("HTTP 504 ", "timed out"),
            ("Connection error. ", "reach"),
            ("unrecognized error ", "could not finish"),
        ):
            with self.subTest(category=category):
                events = []

                async def emit(event, events=events):
                    events.append(event)

                pipe = FakePipe(
                    [
                        {
                            "type": "response",
                            "id": "1",
                            "success": True,
                            "data": {"disposition": "started"},
                        },
                        {
                            "type": "message_end",
                            "message": {
                                "role": "assistant",
                                "stopReason": "error",
                                "errorMessage": description + "private-provider-payload",
                                "content": [{"type": "text", "text": "private-error-text"}],
                            },
                        },
                        {"type": "agent_settled", "aborted": False},
                    ]
                )
                with self.assertRaisesRegex(Problem, category) as caught:
                    await RPC(pipe).prompt("example", emit)
                self.assertNotIn("private-", str(caught.exception) + json.dumps(events))

    async def test_never_send_to_unselected_model(self):
        pipe = FakePipe(
            [
                {
                    "type": "response",
                    "id": "1",
                    "success": True,
                    "data": {"model": {"provider": "another", "id": "student"}},
                }
            ]
        )
        with self.assertRaises(Problem):
            await RPC(pipe).verify(Model("local", "student"))
        self.assertEqual(pipe.last["type"], "get_state")

    async def test_settled_over_retries_no_raw_thinking_or_tool_result(self):
        pipe = FakePipe(
            [
                {
                    "type": "response",
                    "id": "1",
                    "success": True,
                    "data": {"disposition": "started"},
                },
                {
                    "type": "message_update",
                    "assistantMessageEvent": {"type": "thinking_delta", "delta": "secret"},
                },
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "stopReason": "error",
                        "errorMessage": "secret",
                    },
                },
                {"type": "agent_end"},
                {"type": "auto_retry_start", "error": "secret"},
                {
                    "type": "tool_execution_start",
                    "toolCallId": "1",
                    "toolName": "tool_search",
                    "args": {"query": "secret"},
                },
                {
                    "type": "tool_execution_end",
                    "toolCallId": "1",
                    "toolName": "tool_search",
                    "result": "secret",
                },
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "recovered"}],
                    },
                },
                {"type": "agent_settled", "aborted": False},
            ]
        )
        events = []

        async def emit(event):
            events.append(event)

        await RPC(pipe).prompt("example", emit)
        self.assertNotIn("secret", json.dumps(events))
        self.assertEqual(events[-1], {"type": "answer", "text": "recovered"})

    async def test_budget_includes_tool_search(self):
        pipe = FakePipe(
            [{"type": "tool_execution_start", "toolName": "tool_search", "toolCallId": "1"}]
        )
        agent = RPC(pipe)
        agent.calls = env.MAX_TOOL_CALLS_PER_EPISODE
        with self.assertRaisesRegex(Problem, "limit"):
            await agent.prompt("example", self.fail)
