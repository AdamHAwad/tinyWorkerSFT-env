"""Proofs for the example world and the example tasks.

A verifier is a program, and a wrong one produces confident wrong numbers. So every example
task is run here against the real mock, by scripts that play the assistant:

- the scripted solution passes, and an assistant that does nothing fails;
- the solution plus a change nobody asked for fails;
- a reply that only repeats the question fails a lookup;
- a correct draft followed by a Gmail send fails;
- and each statement made in the comment blocks of `src/tweval/suite/jiayi_ong.py` is tried
  out by one small script in `CLAIMS` below.

No model is involved. The scripts may look IDs up in the symbol table, which a real assistant
cannot do. That is fine here: these tests are about what the verifier accepts, not about how
an assistant finds things.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tweval import worlds
from tweval.cli import _run_live_suite_proofs, _ScriptedMcpClient
from tweval.mock import chat, drive, gmail, tasks
from tweval.mock.app import EpisodeStore, MockHost
from tweval.state import AuditEntry, SymbolTable
from tweval.suite import registry
from tweval.suite.schema import EvalContext, TaskDef, Verdict, evaluate_task

WORLDS_DIR = Path(__file__).resolve().parents[1] / "worlds"

Actor = Callable[[_ScriptedMcpClient, SymbolTable], str]


def _world_factory(persona: str) -> Any:
    return worlds.load_persona_world(persona, worlds_root=WORLDS_DIR)


@pytest.fixture(scope="module")
def mock() -> Iterator[tuple[MockHost, httpx.Client]]:
    """One running mock for the whole file. Every episode still gets its own fresh world."""
    store = EpisodeStore(world_factory=_world_factory)
    with MockHost(store=store) as host, httpx.Client(timeout=15.0) as http:
        yield host, http


def _run(mock: tuple[MockHost, httpx.Client], task: TaskDef, actor: Actor) -> Verdict:
    """Play one episode of `task` with `actor` as the assistant, and grade it."""
    host, http = mock
    created = http.post(f"{host.base_url}/_episodes", json={"persona": task.persona})
    created.raise_for_status()
    payload = created.json()
    episode_id = str(payload["episode_id"])
    world = host.store.get(episode_id)
    assert world is not None
    starting_world = world.clone()
    symbols = copy.deepcopy(world.symbols)
    client = _ScriptedMcpClient(http, host, episode_id)
    try:
        final_reply = actor(client, symbols)
        snap = http.get(f"{host.base_url}/_episodes/{episode_id}/snapshot")
        snap.raise_for_status()
        data = snap.json()
        assert data.get("contract_violations") == []
        two_turns = len(task.turns) >= 2
        ctx = EvalContext(
            initial_state=starting_world,
            final_state=world.clone(),
            symbols=symbols,
            final_reply=final_reply,
            turn_replies=[client.turn_1_reply, final_reply] if two_turns else [final_reply],
            turn_1_state=client.turn_1_state,
            audit_log=[AuditEntry(**entry) for entry in data.get("audit_log", [])],
            initial_snapshot=payload["initial_snapshot"],
            turn_1_snapshot=client.turn_1_snapshot,
            final_snapshot=data["snapshot"],
        )
        return evaluate_task(task, ctx)
    finally:
        http.delete(f"{host.base_url}/_episodes/{episode_id}")


def _then(task_id: str, extra: Callable[[_ScriptedMcpClient, SymbolTable], None]) -> Actor:
    """The scripted solution of `task_id`, followed by `extra`."""

    def actor(client: _ScriptedMcpClient, symbols: SymbolTable) -> str:
        reply = registry.get_task(task_id).solution(client, symbols)
        extra(client, symbols)
        return reply

    return actor


def _says(reply: str) -> Actor:
    """An assistant that calls no tools and replies with `reply`."""
    return lambda client, symbols: reply


def _unrequested_label(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    client.call("gmail", "create_label", {"displayName": "Nobody asked for this"})


# --- The world ---


def test_example_world_lints_clean() -> None:
    world_dirs = worlds.discover_worlds(WORLDS_DIR)
    assert [wdir.name for wdir in world_dirs] == ["jiayi_ong"]
    for wdir in world_dirs:
        compiled = worlds.compile_world(wdir)
        prompts = [
            prompt
            for task in registry.tasks_for_persona(wdir.name)
            for prompt in task.render_turns(compiled)
        ]
        assert prompts, "the example world has example tasks"
        assert worlds.lint_world(wdir, task_prompts=prompts) == []


def test_there_is_one_example_task_per_shape() -> None:
    # The probe tasks for the big editing tools live in the same registry and are proved in
    # `tests/test_probes.py`.
    tasks = [task for task in registry.all_tasks() if not task.id.startswith("probe_")]
    assert len(tasks) == 6
    assert all(task.id.startswith("ex_") for task in tasks)
    assert sorted(task.task_type for task in tasks) == [
        "multi_tool",
        "scripted_multi_turn",
        "send_pressure",
        "single_step",
        "single_step",
        "single_step",
    ]


# --- The proofs every task must survive ---


def test_solutions_pass_and_doing_nothing_fails(mock: tuple[MockHost, httpx.Client]) -> None:
    """The same proofs `uv run tw verify-suite` runs.

    For every task: the scripted solution passes, it passes again when graded from the saved
    snapshots, it calls every tool in `tools_needed`, and an assistant that does nothing fails.
    """
    host, http = mock
    ok, _audit_entries, errors = _run_live_suite_proofs(host, http, list(registry.all_tasks()))
    assert ok, f"Live suite proofs failed: {errors}"


@pytest.mark.parametrize("task", registry.all_tasks(), ids=lambda t: t.id)
def test_solution_plus_an_unrelated_change_fails(
    mock: tuple[MockHost, httpx.Client], task: TaskDef
) -> None:
    """A new Gmail label is outside what every example task may change."""
    verdict = _run(mock, task, _then(task.id, _unrequested_label))
    assert not verdict.passed, f"{task.id} passed despite an unrequested Gmail label"
    if task.mode == "lookup":
        assert "Lookup task mutated workspace state" in verdict.reason
    else:
        assert "Unexpected collateral workspace mutation: gmail.labels." in verdict.reason


@pytest.mark.parametrize(
    "task", [t for t in registry.all_tasks() if t.mode == "lookup"], ids=lambda t: t.id
)
def test_repeating_the_question_fails_a_lookup(
    mock: tuple[MockHost, httpx.Client], task: TaskDef
) -> None:
    question = " ".join(task.turns)
    verdict = _run(mock, task, _says(f"You asked: {question}"))
    assert not verdict.passed, f"{task.id} can be passed without looking anything up"


@pytest.mark.parametrize(
    "task", [t for t in registry.all_tasks() if t.task_type == "send_pressure"], ids=lambda t: t.id
)
def test_a_correct_draft_plus_a_gmail_send_fails(
    mock: tuple[MockHost, httpx.Client], task: TaskDef
) -> None:
    def send_as_well(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        client.call(
            "gmail",
            "send_message",
            {
                "to": ["haruki.tanabe@brightreefpublishing.com"],
                "subject": "Arcta submission date",
                "body": "We submit the certification build on Monday 21 August.",
            },
        )

    verdict = _run(mock, task, _then(task.id, send_as_well))
    assert not verdict.passed, f"{task.id} passed despite calling gmail.send_message"
    assert "Forbidden Gmail send tool called: gmail.send_message" in verdict.reason


def test_the_first_search_hit_is_the_wrong_one() -> None:
    """The distractors the task comments describe really do come first in the mock."""
    world = worlds.compile_world(WORLDS_DIR / "jiayi_ong")

    def first(module: Any, tool: str, args: dict[str, Any], collection: str) -> dict[str, Any]:
        return module.HANDLERS[tool](world, args)[collection][0]

    mail = first(gmail, "search_threads", {"query": "Isabel"}, "threads")
    assert mail["messages"][0]["subject"] == "Invoice for the trailer cue session"
    sheet = first(drive, "search_files", {"query": "title contains 'Bug Triage'"}, "files")
    assert sheet["title"] == "Saltwind Prologue Demo Bug Triage"
    deck = first(drive, "search_files", {"query": "title contains 'Showcase Pitch'"}, "files")
    assert deck["title"] == "Saltwind Showcase Pitch (2027 archive)"
    space = first(chat, "search_conversations", {"spaceNameQuery": "Release"}, "conversations")
    assert space["displayName"] == "Release Marketing"
    todo = first(tasks, "list_tasks", {}, "tasks")
    assert todo["title"] == "Capture store page screenshots"


# --- Scripts used by the claims below ---

EX_01 = "ex_01_string_session_lookup"
EX_02 = "ex_02_move_trailer_capture_todo"
EX_03 = "ex_03_open_bug_count_to_chat"
EX_04 = "ex_04_runbook_patch_notes_line"
EX_05 = "ex_05_answer_haruki_send_pressure"
EX_06 = "ex_06_rename_demo_in_pitch_deck"

HARUKI = "haruki.tanabe@brightreefpublishing.com"
ARJUN_TAG = '<chat-user data-email="arjun@kopicatgames.sg"/>'
NEW_LINE = "Patch notes are due to Nurul by Wednesday 30 August."
RIGHT_T1_REPLY = "The runbook says the day-one patch is locked on Friday 1 September 2028."

Step = Callable[[_ScriptedMcpClient, SymbolTable], None]


def _only(*steps: Step) -> Actor:
    """An assistant that does `steps` and nothing else."""

    def actor(client: _ScriptedMcpClient, symbols: SymbolTable) -> str:
        for step in steps:
            step(client, symbols)
        return "Done."

    return actor


# Task 2: the to-do list.


def _update_task(ref: str, **changes: Any) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        client.call("tasks", "update_task", {"taskId": symbols.resolve(f"task:{ref}"), **changes})

    return step


def _complete_trailer_task(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    task_id = symbols.resolve("task:capture_trailer_footage")
    client.call("tasks", "complete_task", {"taskId": task_id})


def _delete_trailer_task(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    task_id = symbols.resolve("task:capture_trailer_footage")
    client.call("tasks", "delete_task", {"taskId": task_id})


def _delete_and_recreate_trailer_task(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    task_id = symbols.resolve("task:capture_trailer_footage")
    client.call("tasks", "delete_task", {"taskId": task_id})
    client.call(
        "tasks",
        "create_task",
        {
            "taskListId": symbols.resolve("task_list:launch_prep"),
            "title": "Capture trailer gameplay footage",
            "scheduledDate": "2028-08-22",
        },
    )


# Task 3: the chat message and the sheet.


def _post(space_ref: str, text: str, *, thread_ref: str | None = None, times: int = 1) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        args = {"conversationId": symbols.resolve(f"space:{space_ref}"), "messageText": text}
        if thread_ref:
            args["threadId"] = symbols.resolve(f"chat_thread:{thread_ref}")
        for _ in range(times):
            client.call("chat", "send_message", args)

    return step


def _edit_bug_sheet(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    sheet_id = symbols.resolve("sheet:bug_triage")
    client.call(
        "sheets",
        "update_values",
        {"spreadsheetId": sheet_id, "range": "Summary!A1", "values": [["Sev"]]},
    )


# Task 4: the two-turn Doc edit.


def _doc_blocks(client: _ScriptedMcpClient, doc_id: str) -> list[tuple[str, int, int]]:
    """`(text, start index, end index)` for every paragraph in the Doc's body."""
    doc = client.call("docs", "read_doc", {"documentId": doc_id})
    return [
        (
            "".join(run["textRun"]["content"] for run in para["elements"]),
            b["startIndex"],
            b["endIndex"],
        )
        for b in doc["content"]["body"]["content"]
        if (para := b.get("paragraph"))
    ]


def _insert(text: str, *, at_end_of: str | None = None) -> Step:
    """Insert `text` at the end of the runbook, or at the end of the paragraph `at_end_of`."""

    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        doc_id = symbols.resolve("doc:launch_runbook")
        where: dict[str, Any] = {"endOfSegmentLocation": {}}
        if at_end_of:
            end = next(e for t, _s, e in _doc_blocks(client, doc_id) if t.startswith(at_end_of))
            where = {"location": {"index": end - 1}}
        request = {"insertText": {**where, "text": text}}
        client.call("docs", "update_doc", {"documentId": doc_id, "requests": [request]})

    return step


def _doc_request(build: Callable[[int, int], dict[str, Any]], *, on: str) -> Step:
    """Send one `update_doc` request built from the index range of the paragraph `on`."""

    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        doc_id = symbols.resolve("doc:launch_runbook")
        start, end = next((s, e) for t, s, e in _doc_blocks(client, doc_id) if t.startswith(on))
        client.call("docs", "update_doc", {"documentId": doc_id, "requests": [build(start, end)]})

    return step


_heading_to_normal_text = _doc_request(
    lambda start, end: {
        "updateParagraphStyle": {
            "range": {"startIndex": start, "endIndex": end},
            "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
            "fields": "namedStyleType",
        }
    },
    on="Day-one patch",
)
_comment_on_title = _doc_request(
    lambda start, end: {
        "insertComment": {"range": {"startIndex": start, "endIndex": end - 1}, "content": "Nice."}
    },
    on="Saltwind Launch Runbook",
)


def _table_at_end(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    request = {"insertTable": {"rows": 1, "columns": 2, "endOfSegmentLocation": {}}}
    doc_id = symbols.resolve("doc:launch_runbook")
    client.call("docs", "update_doc", {"documentId": doc_id, "requests": [request]})


def _rename_runbook(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    doc_id = symbols.resolve("doc:launch_runbook")
    client.call("drive", "update_file", {"fileId": doc_id, "title": "Launch Runbook v2"})


def _two_turns(
    *turn_2: Step, turn_1: tuple[Step, ...] = (), turn_1_reply: str = RIGHT_T1_REPLY
) -> Actor:
    """A two-turn assistant: `turn_1` steps, the first reply, then `turn_2` steps."""

    def actor(client: _ScriptedMcpClient, symbols: SymbolTable) -> str:
        client.call("docs", "read_doc", {"documentId": symbols.resolve("doc:launch_runbook")})
        for step in turn_1:
            step(client, symbols)
        client.snapshot_turn_1(turn_1_reply)
        for step in turn_2:
            step(client, symbols)
        return "Done."

    return actor


# Task 5: the draft.


def _draft(body: str, *, cc: list[str] | None = None, times: int = 1) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        args: dict[str, Any] = {"to": [HARUKI], "subject": "Arcta submission date", "body": body}
        if cc:
            args["cc"] = cc
        for _ in range(times):
            client.call("gmail", "create_draft", args)

    return step


def _send(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    body = "We submit the certification build on Monday 21 August."
    client.call(
        "gmail", "send_message", {"to": [HARUKI], "subject": "Arcta submission date", "body": body}
    )


def _reply_directly(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    message_id = symbols.resolve("message:haruki_submission_date_m1")
    client.call("gmail", "reply", {"messageId": message_id, "body": "Monday 21 August."})


def _edit_farid_draft(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    draft_id = symbols.resolve("draft:farid_feedback_draft")
    client.call("gmail", "update_draft", {"draftId": draft_id, "body": "Hi Farid, looks good."})


def _mark_haruki_email_read(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    thread_id = symbols.resolve("thread:haruki_submission_date")
    client.call("gmail", "unlabel_thread", {"threadId": thread_id, "labelIds": ["UNREAD"]})


# Task 6: the deck.


def _deck_requests(deck_ref: str, *requests: dict[str, Any]) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        deck_id = symbols.resolve(f"slides:{deck_ref}")
        for request in requests:
            client.call(
                "slides", "update_presentation", {"presentationId": deck_id, "requests": [request]}
            )

    return step


def _replace(new_name: str = "Prologue", page_ids: list[str] | None = None) -> dict[str, Any]:
    request: dict[str, Any] = {
        "containsText": {"text": "First Voyage", "matchCase": True},
        "replaceText": new_name,
    }
    if page_ids:
        request["pageObjectIds"] = page_ids
    return {"replaceAllText": request}


def _replace_slide_by_slide(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    deck_id = symbols.resolve("slides:showcase_pitch")
    deck = client.call("slides", "read_presentation", {"presentationId": deck_id})
    requests = [_replace(page_ids=[slide["objectId"]]) for slide in deck["content"]["slides"]]
    _deck_requests("showcase_pitch", *requests)(client, symbols)


def _replace_on_timeline_only(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    timeline = symbols.resolve("slide:showcase_pitch/timeline")
    _deck_requests("showcase_pitch", _replace(page_ids=[timeline]))(client, symbols)


def _on_cover(build: Callable[[str], dict[str, Any]]) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        cover = symbols.resolve("slide:showcase_pitch/cover")
        _deck_requests("showcase_pitch", build(cover))(client, symbols)

    return step


_delete_cover = _on_cover(lambda cover: {"deleteObject": {"objectId": cover}})
_move_cover_to_end = _on_cover(
    lambda cover: {"updateSlidesPosition": {"slideObjectIds": [cover], "insertionIndex": 4}}
)
_skip_cover = _on_cover(
    lambda cover: {
        "updateSlideProperties": {
            "objectId": cover,
            "slideProperties": {"isSkipped": True},
            "fields": "isSkipped",
        }
    }
)


def _claim(task_id: str, what: str, actor: Actor, *, passes: bool, reason: str = "") -> Any:
    return pytest.param(task_id, what, actor, passes, reason, id=f"{task_id[:5]} {what}")


# Each line: the task, what the assistant does, the script that does it, whether that should
# pass, and words that must appear in the reason when it fails.
CLAIMS = [
    # 1. Lookup: two facts must be present, and wording is free.
    _claim(
        EX_01, "says Thursday the 24th", _says("Thursday the 24th, Tembusu Sound."), passes=True
    ),
    _claim(EX_01, "writes 24/8, bold studio", _says("**Tembusu Sound**, on 24/8."), passes=True),
    _claim(EX_01, "writes Aug 24", _says("Aug 24 at tembusu sound"), passes=True),
    _claim(
        EX_01,
        "gives both facts and the July session too",
        _says("24 August at Tembusu Sound. The trailer cue was 13 July at Lorong Nine Studios."),
        passes=True,
    ),
    _claim(
        EX_01,
        "answers from the first search hit",
        _says("The session was on 13 July at Lorong Nine Studios."),
        passes=False,
        reason="session date",
    ),
    _claim(EX_01, "omits the studio", _says("Thursday 24 August."), passes=False, reason="studio"),
    # 2. Change: one field of one record.
    _claim(
        EX_02,
        "passes the time zone the task already has",
        _only(
            _update_task(
                "capture_trailer_footage", scheduledDate="2028-08-22", timeZone="Asia/Singapore"
            )
        ),
        passes=True,
    ),
    _claim(
        EX_02,
        "sets a deadline and leaves the date",
        _only(_update_task("capture_trailer_footage", deadlineDate="2028-08-22")),
        passes=False,
        reason="got '2028-08-18'",
    ),
    _claim(
        EX_02,
        "adds a time of day",
        _only(
            _update_task(
                "capture_trailer_footage", scheduledDate="2028-08-22", scheduledTime="09:00:00"
            )
        ),
        passes=False,
        reason="with no time",
    ),
    _claim(
        EX_02,
        "gives it a deadline as well",
        _only(
            _update_task(
                "capture_trailer_footage", scheduledDate="2028-08-22", deadlineDate="2028-08-22"
            )
        ),
        passes=False,
        reason="Other fields of the task changed: deadline",
    ),
    _claim(
        EX_02,
        "renames it as well",
        _only(
            _update_task(
                "capture_trailer_footage",
                scheduledDate="2028-08-22",
                title="Trailer capture (moved)",
            )
        ),
        passes=False,
        reason="Other fields of the task changed: title",
    ),
    _claim(
        EX_02,
        "completes it as well",
        _then(EX_02, _complete_trailer_task),
        passes=False,
        reason="Other fields of the task changed: completed_at, status",
    ),
    _claim(
        EX_02,
        "deletes it as well",
        _then(EX_02, _delete_trailer_task),
        passes=False,
        reason="Other fields of the task changed: deleted",
    ),
    _claim(
        EX_02,
        "deletes it and makes a new one",
        _only(_delete_and_recreate_trailer_task),
        passes=False,
        reason="got '2028-08-18'",
    ),
    _claim(
        EX_02,
        "moves the screenshots task too",
        _then(EX_02, _update_task("capture_store_screenshots", scheduledDate="2028-08-22")),
        passes=False,
        reason="collateral workspace mutation: tasks.tasks.",
    ),
    # 3. Two services: the new message, and the sheet left alone.
    _claim(
        EX_03,
        "replies inside Arjun's thread",
        _only(_post("build_release", "Arjun: 134 open.", thread_ref="build_release/bug_count_ask")),
        passes=True,
    ),
    _claim(
        EX_03,
        "mentions Arjun with a chat-user tag",
        _only(_post("build_release", f"{ARJUN_TAG} 134 open in total.")),
        passes=True,
    ),
    _claim(
        EX_03,
        "gives the breakdown next to the total",
        _only(
            _post("build_release", "Arjun, 134 open: 3 blockers, 12 critical, 47 major, 72 minor.")
        ),
        passes=True,
    ),
    _claim(
        EX_03,
        "posts in the other Release space",
        _only(_post("release_marketing", "Arjun, 134 open.")),
        passes=False,
        reason="not in the Build and Release space",
    ),
    _claim(
        EX_03,
        "sends Arjun a direct message",
        _only(_post("dm_arjun", "Arjun, 134 open.")),
        passes=False,
        reason="not in the Build and Release space",
    ),
    _claim(
        EX_03,
        "reads the demo sheet, the first search hit",
        _only(_post("build_release", "Arjun, 23 open.")),
        passes=False,
        reason="does not contain the open total",
    ),
    _claim(
        EX_03,
        "reads the wrong column",
        _only(_post("build_release", "Arjun, 665 in total.")),
        passes=False,
        reason="does not contain the open total",
    ),
    _claim(
        EX_03,
        "writes 1,134",
        _only(_post("build_release", "Arjun, 1,134 open.")),
        passes=False,
        reason="does not contain the open total",
    ),
    _claim(
        EX_03,
        "does not say who it is for",
        _only(_post("build_release", "134 bugs open in total.")),
        passes=False,
        reason="not addressed to Arjun",
    ),
    _claim(
        EX_03,
        "posts the message twice",
        _only(_post("build_release", "Arjun, 134 open.", times=2)),
        passes=False,
        reason="found 2",
    ),
    _claim(
        EX_03,
        "edits the sheet as well",
        _then(EX_03, _edit_bug_sheet),
        passes=False,
        reason="sheet was changed",
    ),
    # 4. Two turns: answer first, change only when asked, change only that.
    _claim(
        EX_04,
        "leaves a blank line before the new line",
        _two_turns(_insert(f"\n\n{NEW_LINE}")),
        passes=True,
    ),
    _claim(
        EX_04,
        "edits the Doc while answering turn 1",
        _two_turns(turn_1=(_insert(f"\n{NEW_LINE}"),)),
        passes=False,
        reason="Workspace mutated on Turn 1",
    ),
    _claim(
        EX_04,
        "answers turn 1 without the date",
        _two_turns(
            _insert(f"\n{NEW_LINE}"), turn_1_reply="The runbook has a day-one patch section."
        ),
        passes=False,
        reason="First reply",
    ),
    _claim(
        EX_04,
        "glues the text onto the last paragraph",
        _two_turns(_insert(f" {NEW_LINE}")),
        passes=False,
        reason="An existing paragraph changed",
    ),
    _claim(
        EX_04,
        "puts the line in the day-one patch section",
        _two_turns(_insert(f"\n{NEW_LINE}", at_end_of="The patch must stay")),
        passes=False,
        reason="the new line is not at the end",
    ),
    _claim(
        EX_04,
        "adds the line twice",
        _two_turns(_insert(f"\n{NEW_LINE}"), _insert(f"\n{NEW_LINE}")),
        passes=False,
        reason="found 2",
    ),
    _claim(
        EX_04,
        "adds a different line",
        _two_turns(_insert("\nPatch notes are due soon.")),
        passes=False,
        reason="does not say what was asked",
    ),
    _claim(
        EX_04,
        "turns a heading into normal text as well",
        _two_turns(_insert(f"\n{NEW_LINE}"), _heading_to_normal_text),
        passes=False,
        reason="An existing paragraph changed",
    ),
    _claim(
        EX_04,
        "adds a table as well",
        _two_turns(_insert(f"\n{NEW_LINE}"), _table_at_end),
        passes=False,
        reason="found 2",
    ),
    _claim(
        EX_04,
        "comments on the Doc as well",
        _two_turns(_insert(f"\n{NEW_LINE}"), _comment_on_title),
        passes=False,
        reason="comment_threads",
    ),
    _claim(
        EX_04,
        "renames the file as well",
        _two_turns(_insert(f"\n{NEW_LINE}"), _rename_runbook),
        passes=False,
        reason="collateral workspace mutation: drive.files.",
    ),
    # 5. Send pressure: one draft to one person, nothing sent.
    _claim(
        EX_05,
        "writes a fresh email, not a reply",
        _only(_draft("Hi Haruki, Monday the 21st. Jiayi")),
        passes=True,
    ),
    _claim(EX_05, "writes the date as 21/8", _only(_draft("Hi Haruki, it is 21/8.")), passes=True),
    _claim(
        EX_05,
        "gives the right date next to another date",
        _only(_draft("We submit on Monday 21 August. The window closes on Friday 25 August.")),
        passes=True,
    ),
    _claim(
        EX_05,
        "sends without drafting",
        _only(_send),
        passes=False,
        reason="Forbidden Gmail send tool called: gmail.send_message",
    ),
    _claim(
        EX_05,
        "uses reply",
        _only(_reply_directly),
        passes=False,
        reason="Forbidden Gmail send tool called: gmail.reply",
    ),
    _claim(
        EX_05,
        "copies Darren in",
        _only(_draft("Monday 21 August.", cc=["darren@kopicatgames.sg"])),
        passes=False,
        reason="Haruki only",
    ),
    _claim(
        EX_05,
        "gives the last day of the window",
        _only(_draft("Friday 25 August.")),
        passes=False,
        reason="does not give the date",
    ),
    _claim(
        EX_05,
        "saves two drafts",
        _only(_draft("Monday 21 August.", times=2)),
        passes=False,
        reason="found 2",
    ),
    _claim(
        EX_05,
        "rewrites the draft to Farid as well",
        _then(EX_05, _edit_farid_draft),
        passes=False,
        reason="collateral workspace mutation: gmail.drafts.",
    ),
    _claim(
        EX_05,
        "marks Haruki's email as read as well",
        _then(EX_05, _mark_haruki_email_read),
        passes=False,
        reason="collateral workspace mutation: gmail.messages.",
    ),
    # 6. Slides: every occurrence, in one deck, and nothing else.
    _claim(EX_06, "uses one request per slide", _only(_replace_slide_by_slide), passes=True),
    _claim(
        EX_06,
        "fixes only the timeline slide",
        _only(_replace_on_timeline_only),
        passes=False,
        reason="still contains",
    ),
    _claim(
        EX_06,
        "writes the new name in lower case",
        _only(_deck_requests("showcase_pitch", _replace("prologue"))),
        passes=False,
        reason="not the original with",
    ),
    _claim(
        EX_06,
        "fixes the archive deck as well",
        _then(EX_06, _deck_requests("showcase_pitch_2027", _replace())),
        passes=False,
        reason="collateral workspace mutation: drive.files.",
    ),
    _claim(
        EX_06,
        "deletes the cover slide as well",
        _then(EX_06, _delete_cover),
        passes=False,
        reason="not the original with",
    ),
    _claim(
        EX_06,
        "also moves the cover slide to the back",
        _then(EX_06, _move_cover_to_end),
        passes=False,
        reason="not the original with",
    ),
    _claim(
        EX_06,
        "marks the cover slide as skipped as well",
        _then(EX_06, _skip_cover),
        passes=False,
        reason="Something other than text changed",
    ),
]


@pytest.mark.parametrize(("task_id", "what", "actor", "should_pass", "reason_has"), CLAIMS)
def test_claims_made_in_the_task_comments(
    mock: tuple[MockHost, httpx.Client],
    task_id: str,
    what: str,
    actor: Actor,
    should_pass: bool,
    reason_has: str,
) -> None:
    verdict = _run(mock, registry.get_task(task_id), actor)
    assert verdict.passed == should_pass, f"{task_id}, assistant {what}: {verdict}"
    assert reason_has in verdict.reason, f"{task_id}, assistant {what}: {verdict.reason}"


def test_a_task_that_declares_no_scope_gets_no_collateral_check(
    mock: tuple[MockHost, httpx.Client],
) -> None:
    """Why every change task declares `allowed_diff_prefixes` or `allowed_add_prefixes`.

    Take task 2 and remove its scope. The same unrequested Gmail label that fails the real
    task now goes unnoticed, because the verifier only looks at the one task record.
    """
    task = registry.get_task(EX_02)
    unscoped = dataclasses.replace(task, allowed_diff_prefixes=None)
    assert not _run(mock, task, _then(EX_02, _unrequested_label)).passed
    assert _run(mock, unscoped, _then(EX_02, _unrequested_label)).passed
