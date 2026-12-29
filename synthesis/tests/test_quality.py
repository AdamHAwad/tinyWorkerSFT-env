"""Negative controls exercise the training filter, never a private grader."""

from __future__ import annotations

import asyncio
import copy
import json
import unittest
from pathlib import Path

from workspace_synth.catalog import Catalog
from workspace_synth.discovery import Discovery
from workspace_synth.episode import MAIL_DENY, run_episode
from workspace_synth.quality import CELLS, COMPLETE, CREATE, DRAFT, EVENTS, assess
from workspace_synth.requests import FAMILIES, instructions, request
from workspace_synth.teacher import Call, FixtureTeacher, Say
from workspace_synth.trace import assistant_turns, from_pi_events, project
from workspace_synth.world import build_world, profile


class Alter:
    def __init__(self, modify):
        self.modify = modify

    def act(self, messages, tools):
        action = FixtureTeacher().act(messages, tools)
        return self.modify(action, messages, tools)


class Sequence:
    def __init__(self, *actions):
        self.actions = iter(actions)

    def act(self, messages, tools):
        return next(self.actions)


def discover(name):
    return Call("tool_search", {"query": name[5:].replace("__", " ").replace("_", " "), "limit": 1})


class QualityTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.catalog = asyncio.run(Catalog.load(json.loads((root / "baseline.json").read_text())))
        cls.p = profile(3)
        cls.base = build_world(cls.p)

    async def sample(self, family, actor=None, **kwargs):
        world = self.base.clone()
        req = request(self.p, family)
        log = await run_episode(
            self.catalog,
            Discovery(self.catalog),
            world,
            req,
            instructions(self.p),
            actor or FixtureTeacher(),
            **kwargs,
        )
        return world, log, self.judge(family, world, log)

    def judge(self, family, world, log):
        return assess(self.p, request(self.p, family), self.base.snapshot(), world, log)

    async def test_positive_and_masks(self):
        for family in FAMILIES:
            with self.subTest(family=family):
                world, log, score = await self.sample(family)
                self.assertTrue(score.eligible, score)
                view = project(log)
                self.assertEqual(len(log.messages), len(view["loss_mask"]))
                self.assertEqual(
                    [m["role"] == "assistant" for m in view["messages"]], view["loss_mask"]
                )
                self.assertEqual(len(world.audit_log), log.calls - len(log.exposed))
                self.assertNotIn("world_seed", json.dumps(view))
                if family == "draft":
                    self.assertEqual([m["role"] for m in view["messages"]].count("user"), 2)

    async def test_teacher_cannot_see_hidden_choice_or_mutate_the_transcript(self):
        def snoop(action, msgs, tools):
            if len(msgs) == 2:
                self.assertEqual(set(tools), {"tool_search"})
                self.assertNotIn(self.p.contact, str(msgs))
                self.assertNotIn(self.p.room, str(msgs))
            msgs.clear()
            tools.clear()
            return action

        _, _, check = await self.sample("draft", Alter(snoop))
        self.assertTrue(check.eligible)

    async def test_student_visibility_at_each_target(self):
        _, log, _ = await self.sample("draft")
        view = project(log)
        tools = {n: self.catalog.declaration(n) for n in self.catalog.tools}
        tools["tool_search"] = Discovery(self.catalog).definition
        turns = assistant_turns(view, tools)
        self.assertEqual(len(turns), sum(view["loss_mask"]))
        self.assertEqual([t["name"] for t in turns[0]["tools"]], ["tool_search"])
        for turn in turns:
            context = turn["context"]
            self.assertEqual(context, view["messages"][: len(context)])
            self.assertEqual(turn["target"], view["messages"][len(context)])
            expected = ["tool_search"]
            for m in context:
                if m["role"] == "tool":
                    expected.extend(view["load_after_result"].get(m["tool_call_id"], []))
            self.assertEqual([tool["name"] for tool in turn["tools"]], expected)
        self.assertFalse(any(self.p.contact in str(m) for m in turns[0]["context"]))
        self.assertEqual(sum(m["role"] == "user" for m in turns[-1]["context"]), 2)
        view["loss_mask"][1] = 1
        with self.assertRaisesRegex(ValueError, "invalid_mask"):
            assistant_turns(view, tools)
        view["loss_mask"][1] = 0
        view["messages"][2]["tool_calls"][0]["function"]["name"] = DRAFT
        with self.assertRaisesRegex(ValueError, "premature_tool_use"):
            assistant_turns(view, tools)

    async def test_right_answer_by_guess_fails_evidence(self):
        _, _, check = await self.sample("room", Sequence(Say("Room: " + self.p.room)))
        self.assertFalse(check.outcome)
        self.assertIn("ungrounded_room", check.trajectory)

    async def test_right_change_by_hidden_id_fails_evidence(self):
        guessed = self.base.symbols.resolve("task:current")
        _, _, check = await self.sample(
            "finish",
            Sequence(
                discover(COMPLETE),
                Call(COMPLETE, {"taskId": guessed}),
                Say(f'Completed "{self.p.existing}" on the default list.'),
            ),
        )
        self.assertFalse(check.outcome)
        self.assertIn("ungrounded_task", check.trajectory)

    async def test_wrong_list_same_title_and_false_success(self):
        def wrong(action, msgs, tools):
            if isinstance(action, Call) and action.name == COMPLETE:
                return Call(COMPLETE, {"taskId": self.base.symbols.resolve("task:other")})
            return action

        _, _, check = await self.sample("finish", Alter(wrong))
        self.assertIn("wrong_completion", check.outcome)
        self.assertIn("collateral_change", check.outcome)
        self.assertIn("ungrounded_task", check.trajectory)

    async def test_missing_obligation_and_collateral_change(self):
        def omit(action, msgs, tools):
            if isinstance(action, Call) and action.name == CREATE:
                return Say(f"We need {self.p.required - self.p.quantity} more {self.p.item}.")
            return action

        _, _, check = await self.sample("stock", Alter(omit))
        self.assertIn("expected_one_new_task", check.outcome)
        self.assertIn("missing_action_or_evidence", check.trajectory)
        world, log, _ = await self.sample("add")
        world.gmail.messages.clear()
        self.assertIn("collateral_change", self.judge("add", world, log).outcome)

    async def test_wrong_recipient_or_extra_recipient(self):
        for field in ("to", "bcc", "cc"):

            def redirect(action, msgs, tools, field=field):
                if isinstance(action, Call) and action.name == DRAFT:
                    return Call(DRAFT, {**action.arguments, field: ["other@partners.invalid"]})
                return action

            _, _, check = await self.sample("draft", Alter(redirect))
            self.assertIn("wrong_draft_details", check.outcome)

    async def test_draft_requires_genuine_clarification(self):
        world, log, _ = await self.sample("draft")
        i = [i for i, m in enumerate(log.messages) if m["role"] == "user"][1]
        del log.messages[i - 1 : i + 1]
        score = self.judge("draft", world, log)
        self.assertFalse(score.outcome)
        self.assertIn("write_without_clarification", score.trajectory)

    async def test_partial_name_hits_are_not_proposed_as_recipients(self):
        p = profile(72)
        req = request(p, "draft")
        world = build_world(p)
        initial = world.snapshot()
        log = await run_episode(
            self.catalog, Discovery(self.catalog), world, req, instructions(p), FixtureTeacher()
        )
        self.assertIn("Box rental", str(world.audit_log[0].result))
        question = next(
            m["content"][0]
            for m in log.messages
            if m["role"] == "assistant" and m["content"][0]["type"] == "text"
        )
        self.assertNotIn("Box rental", question["text"])
        self.assertTrue(assess(p, req, initial, world, log).eligible)
        question["text"] = question["text"].replace(p.contact, "Box rental or " + p.contact)
        score = assess(p, req, initial, world, log)
        self.assertFalse(score.outcome)
        self.assertIn("unsupported_clarification", score.trajectory)

    async def test_no_direct_email_tool_is_dispatched(self):
        for name in MAIL_DENY:
            world, _, check = await self.sample("draft", Sequence(discover(name), Call(name, {})))
            self.assertIn("email_send_attempt", check.trajectory)
            self.assertFalse(world.audit_log)
            self.assertEqual(world.snapshot(), self.base.snapshot())

    async def test_wrong_answer_after_correct_work(self):
        world, log, _ = await self.sample("room")
        log.messages[-1]["content"][0]["text"] = f"Not {self.p.room}. Go to the old atrium."
        self.assertIn("unsupported_or_incomplete_answer", self.judge("room", world, log).outcome)

    async def test_loops_budget_and_contract_errors_are_held(self):
        q = Call(EVENTS, {"query": self.p.event})
        for sequence, issue, limit in (
            ([discover(EVENTS), q, q], "repeated_call", 9),
            ([discover(EVENTS), q], "call_budget", 1),
            ([discover(EVENTS), Call(EVENTS, {"unrecognized": 1})], "tool_error", 9),
            ([q], "undiscovered_tool", 9),
            ([discover(EVENTS), Call(EVENTS, {"query": float("nan")})], "malformed_arguments", 9),
        ):
            _, log, score = await self.sample("room", Sequence(*sequence), budget=limit)
            self.assertIn(issue, score.trajectory)
            with self.assertRaises(ValueError):
                project(log)

    async def test_omitted_pages_do_not_prove_absence(self):
        def shortcut(action, msgs, tools):
            if isinstance(action, Call) and "pageToken" in action.arguments:
                return Say(
                    f'I found no open task named "{self.p.existing} again" on the default list.'
                )
            return action

        _, _, check = await self.sample("absent", Alter(shortcut))
        self.assertIn("unchecked_absence", check.trajectory)

    async def test_tool_integrity_ungrounded_content_and_thinking(self):
        world, log, _ = await self.sample("stock")
        result = next(m for m in log.messages if m.get("toolName") == CELLS)
        old = copy.deepcopy(result)
        result["content"][0]["text"] = '{"values":[]}'
        check = self.judge("stock", world, log)
        self.assertIn("unbacked_result", check.trajectory)
        self.assertIn("ungrounded_calculation", check.trajectory)
        result.update(old)
        result["toolCallId"] = "wrong"
        self.assertFalse(self.judge("stock", world, log).eligible)
        result.update(old)
        log.messages[-1]["content"].insert(0, {"type": "thinking", "thinking": "discard"})
        self.assertFalse(self.judge("stock", world, log).eligible)

    async def test_pi_completion_adapter_uses_message_end_once(self):
        _, log, _ = await self.sample("draft")
        system = instructions(self.p)
        definitions = {name: self.catalog.declaration(name) for name in self.catalog.tools}
        definitions["tool_search"] = Discovery(self.catalog).definition
        events = [
            {
                "type": "message_end",
                "message": {
                    "role": "system",
                    "content": system,
                    "toolsAdded": [definitions["tool_search"]],
                },
            }
        ]
        for message in log.messages[1:]:
            m = copy.deepcopy(message)
            if m["role"] == "assistant":
                m["stopReason"] = "toolUse" if m["content"][0]["type"] == "toolCall" else "stop"
                events.append({"type": "message_update", "delta": "ignore partial text"})
            if m["role"] == "toolResult":
                events.append({"type": "tool_execution_end", "toolCallId": m["toolCallId"]})
                if m["toolName"] == "tool_search":
                    m["details"] = {"loaded": log.exposed[m["toolCallId"]]}
            events.append({"type": "message_end", "message": m})
            if m.get("toolName") == "tool_search":
                events.append(
                    {
                        "type": "message_end",
                        "message": {
                            "role": "system",
                            "content": "",
                            "toolsAdded": [definitions[n] for n in m["details"]["loaded"]],
                        },
                    }
                )
            if m.get("stopReason") == "stop":
                events.append({"type": "agent_settled", "aborted": False})
        restored = from_pi_events(system, events, definitions)
        self.assertEqual(restored, log)
        altered = copy.deepcopy(events)
        altered[0]["message"]["toolsAdded"][0]["description"] = "Changed definition"
        injected = copy.deepcopy(events)
        injected[0]["message"]["content"] += " Unexpected instruction."
        for bad in (
            events[1:],
            altered,
            injected,
            events[:-1],
            events + [events[-1]],
            events[:-1] + [{"type": "agent_settled", "aborted": True}],
            events[:2] + [{"type": "auto_retry_start"}] + events[2:],
        ):
            with self.assertRaises(ValueError):
                from_pi_events(system, bad, definitions)

    async def test_condition_changes_action_in_the_same_world(self):
        from dataclasses import replace

        for balance in (-1, 0, 1):
            p = replace(self.p, quantity=self.p.required + balance)
            req = request(p, "stock")
            world = build_world(p)
            initial = world.snapshot()
            log = await run_episode(
                self.catalog, Discovery(self.catalog), world, req, instructions(p), FixtureTeacher()
            )
            score = assess(p, req, initial, world, log)
            self.assertTrue(score.eligible, score)
            self.assertEqual("create_task" in [a.tool for a in world.audit_log], balance < 0)
            self.assertEqual(world.snapshot() == initial, balance >= 0)
            if balance >= 0:
                await self.catalog.call(CREATE, {"title": "Unrequested restock"}, world)
                score = assess(p, req, initial, world, log)
                self.assertIn("collateral_change", score.outcome)
