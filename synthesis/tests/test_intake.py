"""Only newly invented strings pass through the intake function."""

import unittest
from dataclasses import replace

from workspace_synth.common import digest
from workspace_synth.intake import Inbox, Review, Submission

ITEM = {
    "source": "author-cobalt",
    "revision": 1,
    "family": "classroom",
    "kind": "one-step",
    "request": "Add a workshop reminder for 2028-06-21.",
}


def approval(data=ITEM):
    fingerprint = digest(Submission.model_validate(data).model_dump())
    return Review(fingerprint, True, True, True, True, True, "train")


class IntakeTests(unittest.TestCase):
    def test_closed_shape_and_no_self_approval(self):
        self.assertEqual(Inbox().screen(ITEM), "hold:provenance")
        for extra in (
            {"answer": "teacher"},
            {"approved": True},
            {"revision": "1"},
            {"kind": "validation"},
            {"source": "unregistered"},
        ):
            self.assertEqual(Inbox().screen({**ITEM, **extra}), "hold:shape")
        self.assertEqual(Inbox().screen({**ITEM, "follow_up": "I meant tomorrow."}), "hold:scope")

    def test_review_is_external_exact_and_does_not_make_ground_truth(self):
        for gate in (
            "independent_origin",
            "synthetic_only",
            "rights_cleared",
            "separation_reviewed",
            "quality_reviewed",
        ):
            self.assertEqual(
                Inbox((replace(approval(), **{gate: False}),)).screen(ITEM), "hold:provenance"
            )
        inbox = Inbox((approval(),))
        self.assertEqual(inbox.screen({**ITEM, "revision": 2}), "hold:provenance")
        self.assertEqual(inbox.screen(ITEM), "needs-world-and-intent-review")
        self.assertEqual(inbox.screen(ITEM), "hold:duplicate")

    def test_sensitive_hints_or_unknown_inputs_stay_out(self):
        for hint in (
            "{{hidden}}",
            "test@dummy.invalid",
            "https://dummy.invalid",
            "mcp__example",
            "password",
            "unseen\u200btext",
            "123456789012",
        ):
            item = {**ITEM, "request": f"Look up this {hint} in my files."}
            self.assertEqual(Inbox((approval(item),)).screen(item), "hold:content")

    def test_near_duplicates_and_cross_split_families(self):
        near = {**ITEM, "family": "other", "request": "Add a workshop reminder for 2028-06-22!"}
        multi = {
            **ITEM,
            "kind": "multi-step",
            "request": "Find the agenda and make an outline.",
            "follow_up": "Use the short one.",
        }
        inbox = Inbox((approval(), approval(near), replace(approval(multi), split="validation")))
        self.assertEqual(inbox.screen(ITEM), "needs-world-and-intent-review")
        self.assertEqual(inbox.screen(near), "hold:duplicate")
        self.assertEqual(inbox.screen(multi), "hold:split")
        self.assertEqual(Inbox((approval(multi),)).screen(multi), "needs-world-and-intent-review")
