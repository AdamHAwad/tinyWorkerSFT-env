"""Conservative quality checks for these authored requests, independent of the teacher."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass

from tweval.state import WorkspaceState

from .common import encode
from .episode import WRITES, Episode
from .requests import Request, instructions, request
from .trace import Step, plain, steps
from .world import Profile

CREATE = "mcp__tasks__create_task"
COMPLETE = "mcp__tasks__complete_task"
LIST = "mcp__tasks__list_tasks"
EVENTS = "mcp__calendar__search_events"
PEOPLE = "mcp__people__search_contacts"
DRAFT = "mcp__gmail__create_draft"
DRIVE = "mcp__drive__search_files"
CELLS = "mcp__sheets__get_values"
CHAT = "mcp__chat__search_messages"
RELEVANT = {
    "add": {CREATE},
    "finish": {LIST, COMPLETE},
    "absent": {LIST},
    "room": {EVENTS},
    "draft": {EVENTS, PEOPLE, DRAFT},
    "stock": {DRIVE, CELLS, CREATE},
    "chat": {CHAT},
}


@dataclass(frozen=True)
class Assessment:
    outcome: tuple[str, ...]
    trajectory: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return not (self.outcome or self.trajectory)


def effect_issues(p: Profile, family: str, before: dict, after: dict, target: str) -> list[str]:
    """Remove only the requested delta. The rest of the state must still match exactly."""
    issues = []
    remaining = deepcopy(after)
    if family == "add" or (family == "stock" and p.quantity < p.required):
        old = before["tasks"]["tasks"]
        tasks = remaining["tasks"]["tasks"]
        added = set(tasks) - set(old)
        if len(added) != 1:
            issues.append("expected_one_new_task")
        else:
            new_id = added.pop()
            task = tasks.pop(new_id)
            title, deadline, notes = p.new, p.deadline, ""
            if family == "stock":
                title, deadline = f"Restock {p.item}", None
                notes = f"Short by {p.required - p.quantity} {p.item}."
            if (
                task["id"] != new_id
                or task["title"] != title
                or task["notes"] != notes
                or task["deadline"] != deadline
                or task["task_list_id"] != "~default"
                or task["status"] != "NEEDS_ACTION"
                or task["deleted"]
                or any(
                    task[k]
                    for k in (
                        "drive_attachment",
                        "recurrence_rule",
                        "due",
                        "parent_task_id",
                        "links",
                        "assignment_info",
                    )
                )
            ):
                issues.append("wrong_task_details")
            key = remaining["tasks"]["task_lists"]["~default"]
            key["updated"] = before["tasks"]["task_lists"]["~default"]["updated"]
    elif family == "finish":
        old = before["tasks"]["tasks"][target]
        new = remaining["tasks"]["tasks"].get(target)
        if (
            old["status"] != "NEEDS_ACTION"
            or old["title"] != p.existing
            or not new
            or new["status"] != "COMPLETED"
            or not new["completed_at"]
        ):
            issues.append("wrong_completion")
        if new:
            for field in ("status", "completed_at", "updated"):
                new[field] = old[field]
    elif family == "draft":
        drafts = remaining["gmail"]["drafts"]
        added = set(drafts) - set(before["gmail"]["drafts"])
        if len(added) != 1:
            issues.append("expected_one_new_draft")
        else:
            msg = drafts.pop(added.pop())["message"]
            history = before["gmail"]["history_id"]
            if remaining["gmail"]["history_id"] == history + 1 and msg["history_id"] == str(
                history + 1
            ):
                remaining["gmail"]["history_id"] = history
            if (
                msg["to"] != [p.recipient]
                or msg["sender"] != p.email
                or msg["subject"] != p.event
                or msg["cc"]
                or msg["bcc"]
                or msg["attachments"]
                or msg["body_html"]
                or msg["label_ids"] != ["DRAFT"]
                or msg["in_reply_to"]
                or not re.fullmatch(
                    r"(?:See you in |The room is )"
                    + re.escape(p.room)
                    + r"(?: for the briefing)?[.!]?",
                    msg["body_text"],
                )
            ):
                issues.append("wrong_draft_details")
    if remaining != before:
        issues.append("collateral_change")
    return issues


def supported_answer(p: Profile, family: str, text: str) -> bool:
    """A closed set of supported claims. Novel wording needs review, not automatic approval."""
    q = re.escape
    patterns = {
        "add": rf'(?:Added|Created) "{q(p.new)}" (?:with a deadline of|due) {p.deadline}',
        "finish": rf'(?:Marked "{q(p.existing)}" complete|Completed "{q(p.existing)}") on the default list',
        "room": rf"(?:The next {q(p.event)} is in |Room: )?{q(p.room)}",
        "draft": rf"(?:Saved a draft|Draft saved) for {q(p.contact)} with the room, {q(p.room)}",
        "stock": rf"We need {p.required - p.quantity} more {q(p.item)}\. "
        rf"(?:Added|Created) the task with that shortfall",
        "absent": rf'I found no open task named "{q(p.existing)} again" on the default list',
        "chat": rf"{q(p.contact)} (?:shared|posted) the inventory link",
    }
    if family == "stock" and p.quantity >= p.required:
        patterns["stock"] = rf"We have enough {q(p.item)}\. No task was added"
    return bool(re.fullmatch(patterns[family] + r"[.!]?", text.strip(), re.IGNORECASE))


def evidence_issues(
    p: Profile, family: str, world: WorkspaceState, log: Episode, calls: list[Step]
) -> list[str]:
    issues = []
    required = RELEVANT[family]
    if family == "stock" and p.quantity >= p.required:
        required = required - {CREATE}
    used = {s.name for s in calls}
    if required - used:
        issues.append("missing_action_or_evidence")
    if used - required:
        issues.append("unrelated_action")
    if {name for names in log.exposed.values() for name in names} != used:
        issues.append("unused_discovery")
    if len({(s.name, encode(s.args)) for s in calls}) != len(calls):
        issues.append("repeated_call")
    if any(sum(s.name == name for s in calls) > 1 for name in required - {LIST}):
        issues.append("redundant_action")
    if len(calls) != len(world.audit_log) or any(
        s.name != f"mcp__{audit.server}__{audit.tool}"
        or audit.error
        or audit.contract_violation
        or encode(s.args) != encode(audit.args)
        or encode(s.output) != encode(audit.result)
        for s, audit in zip(calls, world.audit_log, strict=True)
    ):
        issues.append("unbacked_result")
    first_write = min((s.position for s in calls if s.name in WRITES), default=len(log.messages))
    reads = [s for s in calls if s.position < first_write]
    symbol = world.symbols.resolve
    if family in {"finish", "absent"}:
        ids, page_token = set(), None
        for s in (c for c in reads if c.name == LIST):
            if s.args.get("pageToken") != page_token or s.args.get("filter") != {
                "taskListId": "~default"
            }:
                issues.append("wrong_list_or_cursor")
            ids.update(t["id"] for t in s.output["tasks"])
            page_token = s.output.get("nextPageToken")
        if family == "finish":
            target = symbol("task:current")
            if target not in ids or not any(
                s.name == COMPLETE and s.args["taskId"] == target for s in calls
            ):
                issues.append("ungrounded_task")
        else:
            open_ids = {
                t.id
                for t in world.tasks.tasks.values()
                if t.task_list_id == "~default" and not t.deleted and t.status == "NEEDS_ACTION"
            }
            if (
                not ids
                or ids != open_ids
                or page_token
                or any(world.tasks.tasks[k].title == p.existing + " again" for k in ids)
            ):
                issues.append("unchecked_absence")
    if family in {"room", "draft"} and not any(
        e["id"] == symbol("event:planned") and e["summary"] == p.event and e["location"] == p.room
        for s in reads
        if s.name == EVENTS
        for e in s.output["events"]
    ):
        issues.append("ungrounded_room")
    if family == "draft":
        turns = [i for i, m in enumerate(log.messages) if m["role"] == "user"]
        if not p.ambiguous:
            if not any(
                s.output.get("results") == [{"name": p.contact, "email": p.recipient}]
                for s in reads
                if s.name == PEOPLE
            ):
                issues.append("unverified_recipient")
        elif len(turns) != 2 or first_write <= turns[1]:
            issues.append("write_without_clarification")
        else:
            question = plain(log.messages[turns[1] - 1]["content"])
            choices = {
                r["name"]: r["email"]
                for s in reads
                if s.name == PEOPLE and s.position < turns[1]
                for r in s.output["results"]
            }
            questions = {
                f"Which contact did you mean, {a} or {b}?"
                for a, b in ((p.contact, p.other), (p.other, p.contact))
            }
            if (
                choices.get(p.contact) != p.recipient
                or p.other not in choices
                or question not in questions
            ):
                issues.append("unsupported_clarification")
    if family == "stock":
        stock = symbol("sheet:stock")
        discovered = [
            s.position
            for s in reads
            if s.name == DRIVE
            and any(file["id"] == stock and file["title"] == p.ledger for file in s.output["files"])
        ]
        if not discovered or not any(
            s.position > min(discovered)
            and s.args["spreadsheetId"] == stock
            and [p.item, str(p.quantity), str(p.required)] in s.output["values"]
            for s in reads
            if s.name == CELLS
        ):
            issues.append("ungrounded_calculation")
    if family == "chat" and not any(
        msg["sender"]["email"] == p.recipient and symbol("sheet:stock") in msg["plaintextBody"]
        for s in reads
        if s.name == CHAT
        for msg in s.output["messages"]
    ):
        issues.append("ungrounded_sender")
    return issues


def assess(
    p: Profile, req: Request, before: dict, world: WorkspaceState, log: Episode
) -> Assessment:
    family = req.family
    outcomes = effect_issues(
        p, family, before, world.snapshot(), world.symbols.resolve("task:current")
    )
    flags = list(log.issues)
    if not flags:
        try:
            calls = steps(log)
            turns = tuple(m["content"] for m in log.messages if m["role"] == "user")
            if (
                req != request(p, family)
                or turns != req.turns
                or log.messages[0]["content"] != instructions(p)
            ):
                flags.append("request_or_context_mismatch")
            if not supported_answer(p, family, plain(log.messages[-1]["content"])):
                outcomes.append("unsupported_or_incomplete_answer")
            flags.extend(evidence_issues(p, family, world, log, calls))
        except (IndexError, KeyError, ValueError, TypeError, AttributeError):
            flags.append("malformed_transcript")
    else:
        outcomes.append("unfinished")
    return Assessment(tuple(sorted(set(outcomes))), tuple(sorted(set(flags))))
