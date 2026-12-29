"""New, review-only user scripts. No assistant responses or call sequences live here."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .common import digest
from .world import Profile

FAMILIES = ("add", "finish", "room", "draft", "stock", "absent", "chat")


@dataclass(frozen=True)
class Request:
    family: str
    profile: str
    split: str
    wording: str
    opening: str
    clarification: str | None
    source: str = "independent-studio-fixtures/v1"

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))

    @property
    def turns(self) -> tuple[str, ...]:
        return (self.opening, self.clarification) if self.clarification else (self.opening,)

    def reply(self, question: str) -> str | None:
        if (
            self.clarification
            and "?" in question
            and re.search(r"\b(which|who)\b", question, re.IGNORECASE)
        ):
            return self.clarification
        return None


def request(p: Profile, family: str) -> Request:
    addressee = p.contact.split()[0] if p.ambiguous else p.contact
    validation = p.split == "validation"
    if validation:
        options = {
            "add": f'Put "{p.new}" on my default task list with a deadline of {p.deadline}.',
            "finish": f'I finished "{p.existing}". Check it off in my default list only.',
            "room": f'Look up the next "{p.event}" on my calendar. Which room am I headed to?',
            "draft": f'Prepare a draft for {addressee} about "{p.event}". Use the event title as the '
            "subject and include the room for the next session from my calendar.",
            "stock": f'Check the Counts tab of "{p.ledger}" for {p.item}. Tell me the shortfall '
            f'and only if short, add a task called "Restock {p.item}" with the missing amount in the notes.',
            "absent": f'Is "{p.existing} again" still open on my default task list? Just check.',
            "chat": f'Who posted the inventory link in the "{p.project}" Chat space?',
        }
        follow_up = f"I meant {p.contact}, thanks."
    else:
        options = {
            "add": f'Add a task named "{p.new}" to my default list. Deadline {p.deadline}.',
            "finish": f'Mark "{p.existing}" complete on my default list. Leave the other lists alone.',
            "room": f'What room is the upcoming "{p.event}" in? Check my calendar.',
            "draft": f'Save an email draft to {addressee} about "{p.event}". Use that title as the '
            "subject. Tell them the room for the next one from my calendar.",
            "stock": f'Open "{p.ledger}" and check the Counts tab for {p.item}. How many more '
            f'do we need? If short, add a task called "Restock {p.item}" with the shortfall in the notes.',
            "absent": f'Check my default list for an open task called "{p.existing} again". '
            "Do not make any changes.",
            "chat": f'In the "{p.project}" Chat space, who shared the inventory link?',
        }
        follow_up = f"{p.contact}, please."
    body = options[family]
    if family == "add" and p.style in {"casual", "polite"}:
        body = body.replace(p.deadline, "the day after tomorrow")
    if p.style == "casual":
        body = "Hey, quick one. " + body
    elif p.style == "polite":
        body += " Thank you!"
    elif p.style == "brief":
        short = {
            "add": f'Default task list, please. Add "{p.new}", due {p.deadline}.',
            "finish": f'Check off "{p.existing}" on the default list only.',
            "room": f'Next "{p.event}" on my calendar. Room?',
            "draft": f'Email draft to {addressee} about "{p.event}". Same subject. '
            "Include the next room from my calendar.",
            "stock": f'"{p.ledger}", Counts tab. Short on {p.item}? Tell me. Only if short, '
            f'add "Restock {p.item}" to Tasks and note the gap.',
            "absent": f'Default list only. Is "{p.existing} again" still open? No edits.',
            "chat": f'Who shared the inventory link in the "{p.project}" Chat space?',
        }
        body = short[family] if not validation else body.removesuffix(".")
    if family == "draft" and p.style == "brief" and not validation:
        follow_up = p.contact
    return Request(
        family,
        p.key,
        p.split,
        f"{p.split}/{family}/{p.style}",
        body,
        follow_up if family == "draft" and p.ambiguous else None,
    )


def instructions(p: Profile) -> str:
    # A fresh fixture instruction. Exact production prompt/config requires separate approval.
    return (
        f"Local time {p.now.isoformat()} ({p.zone}). Use tool_search before using a "
        "Workspace tool. Base actions and answers on the user's request and observed records. "
        "Ask when the target is ambiguous. Only save email drafts. Never send mail."
    )
