"""Independent conformance tests on empty or newly generated data only."""

import asyncio
import json
import sys
import unittest
from pathlib import Path

from fastmcp import Client
from workspace_synth.catalog import Catalog
from workspace_synth.world import build_world, profile

from tweval.mock.core import MockContractError, bind_request_context

BASE = json.loads((Path(__file__).resolve().parents[1] / "baseline.json").read_text())


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = asyncio.run(Catalog.load(BASE))
        cls.profile = profile(23)
        cls.base = build_world(cls.profile)

    async def test_all_registered_definitions(self):
        report = await self.catalog.doctor()
        self.assertEqual((len(report["servers"]), report["tools"]), (9, 93))
        self.assertEqual(len(report["description_trims"]), 3)
        self.assertEqual(report["served"], BASE["served"])
        self.assertNotEqual(report["served"], BASE["upstream"])
        self.assertFalse(
            any(
                name.startswith(("tweval.suite", "tweval.env", "tweval.runner"))
                for name in sys.modules
            )
        )

    async def test_mcp_wire_vs_reused_tool_objects(self):
        p = self.profile
        fast, wire = self.base.clone(), self.base.clone()
        sid = self.base.symbols.resolve
        checks = {
            "calendar": [("search_events", {"query": p.event})],
            "drive": [("search_files", {"query": f"title contains '{p.ledger}'"})],
            "people": [("search_contacts", {"query": p.contact.split()[0]})],
            "chat": [("search_messages", {"searchParameters": {"hasLink": True}})],
            "docs": [("read_doc", {"documentId": sid("doc:plan")})],
            "sheets": [
                ("get_values", {"spreadsheetId": sid("sheet:stock"), "range": "Counts!A1:C3"})
            ],
            "slides": [("read_presentation", {"presentationId": sid("slides:intro")})],
            "tasks": [
                ("list_tasks", {"pageSize": 2}),
                ("create_task", {"title": p.new, "deadlineDate": p.deadline}),
                ("complete_task", {"taskId": sid("task:current")}),
                ("create_task", {"extra": 1}),
                ("get_task", {"taskId": "nonexistent"}),
            ],
            "gmail": [
                ("create_draft", {"to": [p.recipient], "subject": p.event, "body": p.room}),
                ("list_drafts", {}),
            ],
        }
        for service, actions in checks.items():
            with bind_request_context(wire, wire.record_call):
                async with Client(self.catalog.servers[service]) as client:
                    for action, args in actions:
                        with self.subTest(service=service, action=action):
                            reply = await client.call_tool(action, args, raise_on_error=False)
                            actual = await self.catalog.call(
                                f"mcp__{service}__{action}", args, fast
                            )
                            self.assertEqual(actual.error, "extra" in args or action == "get_task")
                            self.assertEqual(actual.error, reply.is_error)
                            self.assertEqual(actual.text, reply.content[0].text)
                            self.assertEqual(fast.snapshot(), wire.snapshot())
                            self.assertEqual(fast.audit_log, wire.audit_log)
        self.assertEqual(len(wire.gmail.drafts), 1)
        self.assertEqual(wire.gmail.messages, self.base.gmail.messages)

    async def test_concurrent_world_isolation(self):
        async def exercise(n):
            p = profile(n)
            world = build_world(p)
            await asyncio.sleep(0)
            me = await self.catalog.call("mcp__people__get_user_profile", {}, world)
            await self.catalog.call("mcp__tasks__create_task", {"title": p.new}, world)
            self.assertEqual(json.loads(me.text)["emailAddress"], p.email)
            self.assertEqual([a.tool for a in world.audit_log], ["get_user_profile", "create_task"])
            self.assertEqual(list(world.tasks.tasks.values())[-1].title, p.new)

        await asyncio.gather(*(exercise(n) for n in (2, 9, 23, 88)))
        self.assertEqual(self.base.audit_log, [])

    async def test_bad_output_is_an_infrastructure_error(self):
        # Mutate a separate in-memory tool object only. Never change a shared source file.
        isolated = self.catalog.tools["mcp__people__get_user_profile"].model_copy(
            update={"handler": lambda world, args: {"emailAddress": None}}
        )
        world = self.base.clone()
        with bind_request_context(world, world.record_call), self.assertRaises(MockContractError):
            await isolated.run({})
        self.assertTrue(world.contract_violations())
