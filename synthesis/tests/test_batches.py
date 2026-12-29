"""Split stability, streaming, output isolation and replay on synthetic fixtures."""

from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from workspace_synth.batch import Plan, generate, output_path, read_receipt
from workspace_synth.catalog import Catalog
from workspace_synth.discovery import Discovery
from workspace_synth.intake import normalized
from workspace_synth.requests import FAMILIES, request
from workspace_synth.teacher import Say
from workspace_synth.trace import assistant_turns
from workspace_synth.world import build_world, profile


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # A full batch deliberately does synchronous compilation and JSON encoding.
        asyncio.get_running_loop().slow_callback_duration = 3

    @classmethod
    def setUpClass(cls):
        cls.baseline = json.loads(
            (Path(__file__).resolve().parents[1] / "baseline.json").read_text()
        )
        cls.catalog = asyncio.run(Catalog.load(cls.baseline))

    def test_groups_and_coverage(self):
        people = [profile(n) for n in range(500)]
        self.assertEqual(len({p.name for p in people}), 500)
        self.assertEqual(len({p.project for p in people}), 500)
        self.assertEqual(len({p.zone for p in people}), 10)
        self.assertEqual(len({p.role for p in people}), 20)
        self.assertEqual(len({p.account for p in people}), 2)
        self.assertEqual(sum(p.split == "validation" for p in people), 50)
        groups = {"train": set(), "validation": set()}
        prompts = set()
        for p in people:
            self.assertTrue(p.email.endswith(".invalid"))
            self.assertTrue(p.recipient.endswith(".invalid"))
            groups[p.split].update(
                [p.key, p.name, p.email, p.contact, p.recipient, p.other, p.project]
            )
            for family in FAMILIES:
                candidate = request(p, family)
                groups[p.split].add(candidate.wording)
                key = normalized(candidate.opening)
                self.assertNotIn(key, prompts)
                prompts.add(key)
        self.assertFalse(groups["train"] & groups["validation"])

    def test_context_coherence(self):
        for i in (0, 9, 237, 499):
            p = profile(i)
            world = build_world(p)
            symbol = world.symbols.resolve
            room = world.calendar.events[symbol("event:planned")]
            self.assertEqual(p.room, room.location)
            self.assertIn(symbol("sheet:stock"), room.description)
            self.assertIn(
                symbol("sheet:stock"), world.chat.messages[symbol("chat_message:note")].text
            )
            self.assertIn(
                symbol("doc:plan"), world.gmail.messages[symbol("message:invite")].body_text
            )
            self.assertEqual(world.people[p.recipient].name, p.contact)
            self.assertEqual(world.account.timezone, p.zone)
            self.assertEqual(world.snapshot(), build_world(p).snapshot())

    async def batch(self, plan, dest=None):
        return await generate(plan, self.catalog, Discovery(self.catalog), self.baseline, dest)

    async def test_split_outputs_and_exact_replay(self):
        with TemporaryDirectory() as temp:
            root = output_path(Path(temp).resolve(), "demo")
            saved = await self.batch(Plan(8, 2), root)
            plan, receipt = read_receipt(root)
            self.assertEqual(receipt, saved)
            self.assertEqual(await self.batch(plan), saved)

            def rows(name):
                return [json.loads(line) for line in (root / name).read_text().splitlines()]

            training = rows("trajectories.jsonl")
            reserved = rows("validation.jsonl")
            review = rows("review.jsonl")
            self.assertEqual([r["id"] for r in training], [r["id"] for r in review])
            self.assertTrue(
                all(r["split"] == "validation" and "loss_mask" not in r for r in reserved)
            )
            self.assertFalse({r["id"] for r in reserved} & {r["id"] for r in review})
            self.assertEqual(len(reserved), len(FAMILIES))
            definitions = {r["name"]: r for r in rows("tools.jsonl")}
            targets = 0
            for row in review:
                self.assertEqual(set(row), {"id", "messages", "loss_mask", "load_after_result"})
                targets += len(assistant_turns(row, definitions))
            self.assertEqual(targets, receipt["counts"]["assistant_targets"])
            with self.assertRaises(FileExistsError):
                await self.batch(plan, root)
            (root / "review.jsonl").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "File changed"):
                read_receipt(root)

    async def test_correct_but_unsubstantiated_has_no_review_rows(self):
        with TemporaryDirectory() as temp:
            root = output_path(Path(temp).resolve(), "holds")
            with patch(
                "workspace_synth.batch.FixtureTeacher.act",
                return_value=Say("Room: " + profile(0).room),
            ):
                result = await self.batch(Plan(0, 1, "room"), root)
            self.assertEqual(result["counts"]["outcome_ok"], 1)
            self.assertEqual(result["counts"]["held"], 1)
            self.assertEqual((root / "trajectories.jsonl").read_bytes(), b"")
            self.assertEqual((root / "review.jsonl").read_bytes(), b"")
            self.assertNotIn(profile(0).room, (root / "holds.jsonl").read_text())

    def test_no_arbitrary_paths_or_unbounded_runs(self):
        for start, count in ((-1, 1), (500, 1), (0, 501), (0, 0), (0, False)):
            with self.assertRaises(ValueError):
                Plan(start, count)
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            for name in (".", "../outside", "a/b", "/unrelated", "x" * 49):
                with self.assertRaises(ValueError):
                    output_path(root, name)
            (root / "runs").symlink_to(root)
            with self.assertRaises(ValueError):
                output_path(root, "test")
