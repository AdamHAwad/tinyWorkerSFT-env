"""Checks that `docs/world-format.md` tells the truth about the code.

Three kinds of check:

- every YAML snippet in the guide is made of lines that really are in the example world, and
  the whole-file snippets, copied into an empty folder, pass the world check together;
- every statement in the guide's section 6 (what the check reports, what comes out as a
  Python error, what it does not catch) is tried on a temporary copy of the example world;
- the statements about the clock are tried on the mock.

If you change the example world or the guide, these tests tell you what no longer matches.
"""

from __future__ import annotations

import dataclasses
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tweval import env, worlds
from tweval.mock import chat, gmail, tasks
from tweval.mock.core import ToolError
from tweval.suite import registry

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "world-format.md"
WORLD = ROOT / "worlds" / "jiayi_ong"

_YAML_BLOCK = re.compile(r"```yaml\n(.*?)```", re.DOTALL)
_WHOLE_FILE = re.compile(r"^# worlds/jiayi_ong/(\S+\.yaml)")
_FRAGMENT = re.compile(r"^# from worlds/jiayi_ong/(\S+\.yaml)")


def _snippets() -> tuple[dict[str, str], list[tuple[str, str]]]:
    """The guide's snippets: whole files by path, and every `(path, line)` they contain."""
    whole_files: dict[str, str] = {}
    lines: list[tuple[str, str]] = []
    for block in _YAML_BLOCK.findall(GUIDE.read_text(encoding="utf-8")):
        first = block.splitlines()[0]
        if match := _WHOLE_FILE.match(first):
            assert match.group(1) not in whole_files, f"two snippets for {match.group(1)}"
            whole_files[match.group(1)] = block
        else:
            assert _FRAGMENT.match(first), f"snippet does not say where it is from: {first!r}"
        path = ""
        for line in block.splitlines():
            if match := (_WHOLE_FILE.match(line) or _FRAGMENT.match(line)):
                path = match.group(1)
            elif line.strip() and not line.lstrip().startswith("#"):
                lines.append((path, line.rstrip()))
    return whole_files, lines


# --- The snippets ---


def test_every_snippet_line_is_in_the_example_world() -> None:
    _whole_files, lines = _snippets()
    assert len(lines) > 300
    for path, line in lines:
        real = (WORLD / path).read_text(encoding="utf-8").splitlines()
        assert line in real, f"the guide shows a line that is not in {path}: {line!r}"


def test_the_whole_file_snippets_are_a_world_that_passes_the_check(tmp_path: Path) -> None:
    whole_files, _lines = _snippets()
    assert sorted(whole_files) == [
        "calendar.yaml",
        "chat.yaml",
        "docs/launch_runbook.yaml",
        "docs/playtest_plan.yaml",
        "drive.yaml",
        "gmail.yaml",
        "people.yaml",
        "persona.yaml",
        "sheets/milestone_budget.yaml",
        "slides/showcase_pitch.yaml",
        "tasks.yaml",
    ]
    copied = tmp_path / "copied_from_the_guide"
    for path, text in whole_files.items():
        (copied / path).parent.mkdir(parents=True, exist_ok=True)
        (copied / path).write_text(text, encoding="utf-8")
    assert worlds.lint_world(copied) == []


# --- Section 6: what the check reports ---

Edit = Callable[[Path], None]


def _swap(path: str, old: str, new: str) -> Edit:
    """Replace the first `old` with `new` in one file of the copied world."""

    def edit(world_dir: Path) -> None:
        target = world_dir / path
        text = target.read_text(encoding="utf-8")
        assert old in text, f"{old!r} is not in {path}"
        target.write_text(text.replace(old, new, 1), encoding="utf-8")

    return edit


def _write(path: str, text: str) -> Edit:
    return lambda world_dir: (world_dir / path).write_text(text, encoding="utf-8")


def _append(path: str, text: str) -> Edit:
    return lambda world_dir: _write(path, (world_dir / path).read_text(encoding="utf-8") + text)(
        world_dir
    )


def _lint_after(tmp_path: Path, edit: Edit) -> list[str]:
    world_dir = tmp_path / "jiayi_ong"
    shutil.copytree(WORLD, world_dir)
    edit(world_dir)
    return worlds.lint_world(world_dir)


OLD_VERSIONS_PARENT = 'parent: "@folder:saltwind_marketing"\n    shared_drive: "@shared_drive:studio_drive"\n    owner: nurul@kopicatgames.sg\n    created_time: "2027-12-01'
REPORTED: list[tuple[str, Edit, str]] = [
    ("invalid YAML", _write("tasks.yaml", "task_lists: [unclosed\n"), "compile: Invalid YAML in"),
    (
        "top level is a list",
        _write("tasks.yaml", "- a\n- list\n"),
        "compile: Expected YAML mapping at top level of",
    ),
    (
        "persona field missing",
        _swap("persona.yaml", "world_seed: tweval-example-jiayi-ong-kopi-cat-2028\n", ""),
        "compile: persona.yaml missing required field: world_seed",
    ),
    (
        "persona field empty",
        _swap("persona.yaml", "name: Jiayi Ong", 'name: ""'),
        "compile: persona.yaml missing required field: name",
    ),
    (
        "unknown account type",
        _swap("persona.yaml", "account_type: workspace", "account_type: business"),
        "compile: Invalid account_type in persona.yaml: 'business'",
    ),
    (
        "reference to nothing",
        _swap("tasks.yaml", "@task_list:office_admin", "@task_list:no_such_list"),
        "compile: Unresolved symbolic reference: @task_list:no_such_list",
    ),
    (
        "url template to nothing",
        _swap("tasks.yaml", "Two kits.", "Two kits {{url:doc:no_such_doc}}."),
        "compile: Unresolved symbolic reference: @doc:no_such_doc",
    ),
    (
        "template of unknown form",
        _swap("tasks.yaml", "Two kits.", "Two kits {{link:doc:launch_runbook}}."),
        "compile: Unresolved template interpolation: {{link:doc:launch_runbook}}",
    ),
    (
        "name of unknown person",
        _swap("tasks.yaml", "Two kits.", "Two kits for {{name:nobody}}."),
        "compile: Unresolved template interpolation: {{name:nobody}}",
    ),
    (
        "braces left open",
        _swap("tasks.yaml", "Two kits.", "Two kits {{."),
        "compile: Malformed template braces in",
    ),
    (
        "braces left closed",
        _swap("tasks.yaml", "Two kits.", "Two kits }}."),
        "compile: Malformed template braces in",
    ),
    (
        "folder and file share a ref",
        _swap("drive.yaml", "- ref: old_versions", "- ref: store_page_copy"),
        "compile: Duplicate symbol registration for file:store_page_copy",
    ),
    (
        "slide ref in two decks",
        _swap("slides/showcase_pitch_2027.yaml", "ref: cover_2027", "ref: cover"),
        "compile: Duplicate symbol registration for slide:cover",
    ),
    (
        "chat message ref in two spaces",
        _swap("chat.yaml", "- ref: store_page_m1", "- ref: cert_candidate_m1"),
        "compile: Duplicate symbol registration for chat_message:cert_candidate_m1",
    ),
    (
        "thread and standalone message share a ref",
        _swap("gmail.yaml", "  - ref: lumo_partner_digest", "  - ref: farid_key_art"),
        "compile: Duplicate symbol registration for thread:farid_key_art",
    ),
    (
        "Gmail date is not a date",
        _swap("gmail.yaml", "2028-07-14T18:40:00+08:00", "2028-07-45T18:40:00+08:00"),
        "compile: Invalid Gmail date '2028-07-45T18:40:00+08:00'",
    ),
    (
        "bad sheet cell key",
        _swap("sheets/milestone_budget.yaml", '"5,3":', '"D":'),
        "compile: Invalid sheet cell coordinate: 'D'",
    ),
    (
        "hand-made thread ID",
        _swap("gmail.yaml", 'thread: "@thread:farid_key_art"', 'thread_id: "thread_1"'),
        "synthetic ID 'thread_1' on 'thread_id' in gmail.yaml",
    ),
    (
        "hand-made event ID",
        _swap("calendar.yaml", "  - ref: lunch_grace\n", "  - ref: lunch_grace\n    id: evt_1\n"),
        "synthetic ID 'evt_1' on 'id' in calendar.yaml",
    ),
    (
        "a short number as parent",
        _swap(
            "drive.yaml",
            OLD_VERSIONS_PARENT,
            OLD_VERSIONS_PARENT.replace('"@folder:saltwind_marketing"', '"42"'),
        ),
        "synthetic ID '42' on 'parent' in drive.yaml",
    ),
    (
        "hand-made sheetId",
        _swap("sheets/bug_triage.yaml", "  - ref: summary\n", "  - ref: summary\n    sheetId: 7\n"),
        "synthetic sheetId 7 in sheets/bug_triage.yaml",
    ),
    (
        "second is_self",
        _swap(
            "people.yaml",
            "    email: darren@kopicatgames.sg\n",
            "    email: darren@kopicatgames.sg\n    is_self: true\n",
        ),
        "expected exactly 1 is_self PersonRecord, found 2",
    ),
    (
        "owner entry has another name",
        _swap("people.yaml", "name: Jiayi Ong", "name: Jiayi Ong Li Ting"),
        "is_self (Jiayi Ong Li Ting <jiayi@kopicatgames.sg>) mismatches persona.yaml",
    ),
    (
        "owner entry has another role",
        _swap("people.yaml", "role: Producer\n", "role: Senior Producer\n"),
        "self role 'Senior Producer' disagrees with persona.yaml 'Producer'",
    ),
    (
        "email outside the domain",
        _swap("persona.yaml", "domain: kopicatgames.sg", "domain: kopicat.sg"),
        "email 'jiayi@kopicatgames.sg' mismatches domain 'kopicat.sg'",
    ),
    (
        "timezone is not an IANA name",
        _swap("persona.yaml", "timezone: Asia/Singapore", "timezone: Singapore/Tai_Seng"),
        "invalid IANA timezone: 'Singapore/Tai_Seng'",
    ),
    (
        "now_iso without offset",
        _swap("persona.yaml", "2028-08-16T09:30:00+08:00", "2028-08-16T09:30:00"),
        "now_iso must include offset or Z: '2028-08-16T09:30:00'",
    ),
    (
        "now_iso is not a time",
        _swap("persona.yaml", "2028-08-16T09:30:00+08:00", "16 August 2028"),
        "invalid ISO now_iso: '16 August 2028'",
    ),
    (
        "personal account with a directory",
        _swap("persona.yaml", "account_type: workspace", "account_type: personal"),
        "personal account has directory_source='DOMAIN_PROFILE' on darren@kopicatgames.sg",
    ),
    (
        "personal account with shared drives",
        _swap("persona.yaml", "account_type: workspace", "account_type: personal"),
        "personal account must not define shared_drives",
    ),
    (
        "parent is a plain name",
        _swap("docs/playtest_plan.yaml", 'parent: "@folder:saltwind_qa"', "parent: Saltwind QA"),
        "drive 'Saltwind External Playtest Plan': missing parent 'Saltwind QA'",
    ),
    (
        "parent is a file",
        _swap(
            "drive.yaml",
            OLD_VERSIONS_PARENT,
            OLD_VERSIONS_PARENT.replace("@folder:saltwind_marketing", "@file:cert_requirements"),
        ),
        "is not a folder",
    ),
    (
        "shared_drive is a plain name",
        _swap("docs/playtest_plan.yaml", '"@shared_drive:studio_drive"', "Kopi Cat Studio Drive"),
        "missing shared_drive 'Kopi Cat Studio Drive'",
    ),
    (
        "title read as a number",
        _swap(
            "sheets/bug_triage_demo.yaml", "title: Saltwind Prologue Demo Bug Triage", "title: 2028"
        ),
        "sheet 2028: invalid sheet_state",
    ),
    (
        "label that does not exist",
        _swap(
            "gmail.yaml",
            "          - INBOX\n          - STARRED",
            "          - Inbox\n          - STARRED",
        ),
        "unknown label 'Inbox'",
    ),
    (
        "SENT message from someone else",
        _swap(
            "gmail.yaml",
            "        sender: jiayi@kopicatgames.sg\n        to:\n          - grace",
            "        sender: darren@kopicatgames.sg\n        to:\n          - grace",
        ),
        "sender 'darren@kopicatgames.sg' mismatches persona email 'jiayi@kopicatgames.sg'",
    ),
    (
        "draft from someone else",
        _swap(
            "gmail.yaml",
            "  - ref: farid_feedback_draft\n",
            "  - ref: farid_feedback_draft\n    sender: huimin@kopicatgames.sg\n",
        ),
        "sender 'huimin@kopicatgames.sg' mismatches persona email 'jiayi@kopicatgames.sg'",
    ),
    (
        "filter with a label that does not exist",
        _swap(
            "gmail.yaml",
            'addLabelIds:\n        - "@label:publisher"',
            "addLabelIds:\n        - Publisher",
        ),
        "unknown label 'Publisher'",
    ),
    (
        "attachment points at no Drive file",
        _swap(
            "gmail.yaml",
            "            mime_type: application/pdf\n",
            "            mime_type: application/pdf\n            drive_file_id: 1AbCdEfGhIjKlMnOpQrStUvWxYz0123456\n",
        ),
        "gmail att 'fernandez_invoice_0714.pdf': missing drive file",
    ),
    (
        "primary calendar in another timezone",
        _swap(
            "calendar.yaml",
            "    summary: Jiayi Ong\n    time_zone: Asia/Singapore",
            "    summary: Jiayi Ong\n    time_zone: Asia/Jakarta",
        ),
        "primary calendar timezone 'Asia/Jakarta' mismatches persona.yaml 'Asia/Singapore'",
    ),
    (
        "second primary calendar",
        _swap(
            "calendar.yaml",
            "    summary: Saltwind Milestones\n",
            "    summary: Saltwind Milestones\n    is_primary: true\n",
        ),
        "calendar expected 1 primary calendar, found 2",
    ),
    (
        "event on a plain calendar name",
        _swap(
            "calendar.yaml",
            'calendar: "@calendar:milestones_cal"\n    summary: Day-one',
            "calendar: milestones\n    summary: Day-one",
        ),
        "event 'Day-one patch locked': missing calendar 'milestones'",
    ),
    (
        "task on a plain list name",
        _swap("tasks.yaml", '"@task_list:office_admin"', "Office Admin"),
        "missing task_list_id 'Office Admin'",
    ),
    (
        "subtask of a plain name",
        _swap(
            "tasks.yaml",
            'parent: "@task:prepare_playtest"\n    title: Print',
            "parent: Prepare playtest\n    title: Print",
        ),
        "missing parent_task_id 'Prepare playtest'",
    ),
    (
        "chat message in no space",
        _append(
            "chat.yaml",
            '\nmessages:\n  - ref: loose\n    space: spaces/AAQAnotreal1\n    text: "hi"\n',
        ),
        "missing space_id 'spaces/AAQAnotreal1'",
    ),
]


@pytest.mark.parametrize(("what", "edit", "expected"), REPORTED, ids=[r[0] for r in REPORTED])
def test_problems_the_check_reports(tmp_path: Path, what: str, edit: Edit, expected: str) -> None:
    problems = _lint_after(tmp_path, edit)
    assert any(expected in problem for problem in problems), f"{what}: {problems}"


def test_a_failed_compile_hides_the_later_checks(tmp_path: Path) -> None:
    """One `compile:` line, and nothing from the checks that need a compiled world."""

    def two_mistakes(world_dir: Path) -> None:
        _swap("tasks.yaml", "@task_list:office_admin", "@task_list:no_such_list")(world_dir)
        _swap("persona.yaml", "domain: kopicatgames.sg", "domain: kopicat.sg")(world_dir)

    assert _lint_after(tmp_path, two_mistakes) == [
        "compile: Unresolved symbolic reference: @task_list:no_such_list"
    ]


def test_prompt_leaks_are_reported() -> None:
    world = worlds.compile_world(WORLD)
    runbook_id = world.symbols.resolve("doc:launch_runbook")

    def lint(prompt: str) -> list[str]:
        return worlds.lint_world(WORLD, task_prompts=[prompt])

    assert lint("Open @doc:launch_runbook") == [
        "prompt[0] leaks symbolic ref: '@doc:launch_runbook'"
    ]
    assert lint(f"Open the file {runbook_id}") == [f"prompt[0] leaks opaque ID: {runbook_id!r}"]
    assert lint(f"Open https://docs.google.com/document/d/{runbook_id}/edit") == []
    assert lint("Email jiayi@kopicatgames.sg and tell @Arjun: well done") == []

    task = dataclasses.replace(registry.all_tasks()[0], turns=("See {{url:doc:no_such_doc}}",))
    with pytest.raises(ValueError, match="Unresolved prompt placeholder: {{url:doc:no_such_doc}}"):
        task.render_turns(world)
    task = dataclasses.replace(task, turns=("The runbook is at {{url:doc:launch_runbook}}",))
    assert task.render_turns(world) == (
        f"The runbook is at https://docs.google.com/document/d/{runbook_id}/edit",
    )


# --- Section 6: missing required fields are Python errors ---

PYTHON_ERRORS: list[tuple[str, Edit, type[Exception], str]] = [
    (
        "event without summary",
        _swap("calendar.yaml", "    summary: Lunch with Grace (Lingua Loop)\n", ""),
        TypeError,
        "CalendarEvent.__init__() missing 1 required positional argument: 'summary'",
    ),
    (
        "event without end",
        _swap("calendar.yaml", '    end: "2028-08-18T13:30:00+08:00"\n', ""),
        TypeError,
        "CalendarEvent.__init__() missing 1 required positional argument: 'end'",
    ),
    (
        "task without title",
        _swap("tasks.yaml", "    title: Reply to the GameDeck Asia interview request\n", ""),
        TypeError,
        "TaskRecord.__init__() missing 1 required positional argument: 'title'",
    ),
    (
        "person without name",
        _swap("people.yaml", "    name: Daniel Khoo\n", ""),
        TypeError,
        "PersonRecord.__init__() missing 1 required positional argument: 'name'",
    ),
    (
        "folder without title",
        _swap("drive.yaml", "    title: Old Versions\n", ""),
        TypeError,
        "WorkspaceFile.__init__() missing 1 required positional argument: 'title'",
    ),
    (
        "label without name",
        _swap("gmail.yaml", "    name: Contractors\n", ""),
        TypeError,
        "GmailLabel.__init__() missing 1 required positional argument: 'name'",
    ),
    (
        "Doc without title",
        _swap("docs/playtest_plan.yaml", "title: Saltwind External Playtest Plan\n", ""),
        KeyError,
        "'title'",
    ),
    (
        "event without ref",
        _swap("calendar.yaml", "  - ref: lunch_grace\n    summary", "  - summary"),
        KeyError,
        "'ref'",
    ),
]


@pytest.mark.parametrize(
    ("what", "edit", "error", "message"), PYTHON_ERRORS, ids=[r[0] for r in PYTHON_ERRORS]
)
def test_missing_required_fields_are_python_errors(
    tmp_path: Path, what: str, edit: Edit, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=re.escape(message)):
        _lint_after(tmp_path, edit)


# --- Section 6: what the check does not catch ---


def _compiled_after(tmp_path: Path, edit: Edit) -> Any:
    """The edit must pass the check. Returns the compiled world."""
    assert _lint_after(tmp_path, edit) == []
    return worlds.compile_world(tmp_path / "jiayi_ong")


def test_a_folder_without_persona_yaml_is_not_a_world(tmp_path: Path) -> None:
    shutil.copytree(WORLD, tmp_path / "jiayi_ong")
    shutil.copytree(WORLD, tmp_path / "second_world")
    (tmp_path / "second_world" / "persona.yaml").unlink()
    assert [d.name for d in worlds.discover_worlds(tmp_path)] == ["jiayi_ong"]


def test_a_top_level_file_ending_in_yml_is_not_read(tmp_path: Path) -> None:
    world = _compiled_after(tmp_path, lambda d: (d / "tasks.yaml").rename(d / "tasks.yml"))
    assert len(world.tasks.tasks) == 0


def test_a_misspelt_key_is_ignored(tmp_path: Path) -> None:
    edit = _swap("calendar.yaml", "location: Tai Seng food court", "locaton: Tai Seng food court")
    world = _compiled_after(tmp_path, edit)
    assert world.calendar.events[world.symbols.resolve("event:lunch_grace")].location == ""


def test_a_repeated_ref_silently_replaces_the_earlier_object(tmp_path: Path) -> None:
    before = worlds.compile_world(WORLD)
    edit = _swap("tasks.yaml", "  - ref: order_playtest_food", "  - ref: print_consent_forms")
    after = _compiled_after(tmp_path, edit)
    assert len(after.tasks.tasks) == len(before.tasks.tasks) - 1
    survivor = after.tasks.tasks[after.symbols.resolve("task:print_consent_forms")]
    assert survivor.title == "Order drinks and curry puffs for 14 testers"


def test_a_sheet_and_a_doc_with_one_ref_become_one_file(tmp_path: Path) -> None:
    before = worlds.compile_world(WORLD)
    edit = _swap("sheets/bug_triage_demo.yaml", "ref: bug_triage_demo", "ref: launch_runbook")
    after = _compiled_after(tmp_path, edit)
    assert len(after.drive.files) == len(before.drive.files) - 1
    survivor = after.drive.files[after.symbols.resolve("file:launch_runbook")]
    assert survivor.title == "Saltwind Prologue Demo Bug Triage"


@pytest.mark.parametrize(
    "edit",
    [
        _swap("calendar.yaml", "2028-08-18T12:30:00+08:00", "2028-02-31T12:30:00+08:00"),
        _swap(
            "calendar.yaml", 'end: "2028-08-18T13:30:00+08:00"', 'end: "2028-08-18T11:00:00+08:00"'
        ),
        _swap("tasks.yaml", 'due: "2028-08-17"', 'due: "2028-13-45"'),
        _swap("chat.yaml", "2028-08-15T11:20:00+08:00", "2028-08-45T11:20:00+08:00"),
        _swap("drive.yaml", "2028-08-15T14:40:00+08:00", "not a time"),
    ],
    ids=["31 February", "ends before it starts", "month 13", "chat day 45", "drive text"],
)
def test_other_dates_are_not_checked(tmp_path: Path, edit: Edit) -> None:
    assert _lint_after(tmp_path, edit) == []


def test_a_message_without_labels_is_in_no_mailbox(tmp_path: Path) -> None:
    edit = _swap("gmail.yaml", "    labels:\n      - INBOX\n      - CATEGORY_UPDATES\n", "")
    world = _compiled_after(tmp_path, edit)
    assert (
        world.gmail.messages[world.symbols.resolve("message:lumo_partner_digest")].label_ids == []
    )


def test_a_space_without_the_owner_cannot_be_read(tmp_path: Path) -> None:
    edit = _swap(
        "chat.yaml", '      - person: "@person:jiayi_ong"\n        role: ROLE_MANAGER\n', ""
    )
    world = _compiled_after(tmp_path, edit)
    space = world.symbols.resolve("space:build_release")
    with pytest.raises(ToolError, match="PERMISSION_DENIED"):
        chat.HANDLERS["list_messages"](world, {"conversationId": space})


# --- Sections 2 to 5: other statements worth pinning down ---


def test_the_owner_needs_no_is_self_line(tmp_path: Path) -> None:
    world = _compiled_after(tmp_path, _swap("people.yaml", "    is_self: true\n", ""))
    assert world.self_person().email == "jiayi@kopicatgames.sg"
    assert world.self_person().department == "Production"


def test_the_system_prompt_clock_line() -> None:
    world = worlds.compile_world(WORLD)
    prompt = env.render_system_prompt(
        now_iso=world.account.now_iso, timezone=world.account.timezone
    )
    assert "Current local time: Wednesday, 2028-08-16 09:30 (Asia/Singapore)." in prompt


def test_times_that_are_left_out(tmp_path: Path) -> None:
    world = worlds.compile_world(WORLD)
    now = world.account.now_iso
    store_copy = world.drive.files[world.symbols.resolve("file:store_page_copy")]
    assert store_copy.modified_time == store_copy.created_time == "2028-08-15T14:40:00+08:00"
    done = world.tasks.tasks[world.symbols.resolve("task:send_milestone_3_build")]
    assert done.updated == done.completed_at == "2028-08-09T17:20:00+08:00"
    assert world.tasks.tasks[world.symbols.resolve("task:reply_gamedeck")].updated == now
    assert world.calendar.events[world.symbols.resolve("event:lunch_grace")].created == now
    dm = world.chat.spaces[world.symbols.resolve("space:dm_arjun")]
    assert dm.last_active_time == "2028-08-14T11:02:00+08:00"

    edit = _swap("chat.yaml", '    create_time: "2027-06-14T09:20:00+08:00"\n', "")
    undated = _compiled_after(tmp_path, edit)
    dm = undated.chat.spaces[undated.symbols.resolve("space:dm_arjun")]
    assert dm.create_time == dm.last_active_time == now


def test_cell_keys_count_from_zero() -> None:
    world = worlds.compile_world(WORLD)
    sheet = world.drive.files[world.symbols.resolve("sheet:milestone_budget")].sheet_state
    cells = sheet["sheets"][0]["cells"]
    # The world file writes this cell as "5,3". Row 5 and column 3, counted from 0, is D6.
    assert cells["5,3"]["formula"] == "=SUM(D2:D5)"
    assert cells["5,1"]["note"] == "Agreed with Brightreef on 3 July."  # written as B6
    assert cells["1,3"]["value"] is None  # "=B2-C2": stored without a result


def test_which_calls_advance_the_clock() -> None:
    world = worlds.compile_world(WORLD)
    thread = world.symbols.resolve("thread:haruki_submission_date")
    task = world.symbols.resolve("task:reply_gamedeck")
    space = world.symbols.resolve("space:build_release")
    quiet: list[tuple[Any, str, dict[str, Any]]] = [
        (gmail, "search_threads", {"query": "Isabel"}),
        (gmail, "label_thread", {"threadId": thread, "labelIds": ["STARRED"]}),
        (gmail, "unlabel_thread", {"threadId": thread, "labelIds": ["UNREAD"]}),
        (gmail, "create_label", {"displayName": "Later"}),
        (
            gmail,
            "create_filter",
            {"criteria": {"from": "a@b.sg"}, "action": {"addLabelIds": ["STARRED"]}},
        ),
        (gmail, "trash_thread", {"threadId": thread}),
        (chat, "mark_as_read", {"conversationIds": [space]}),
        (tasks, "update_task", {"taskId": task, "title": world.tasks.tasks[task].title}),
    ]
    for module, tool, args in quiet:
        module.HANDLERS[tool](world, args)
        assert world.clock_seq == 0, f"{tool} advanced the clock"

    tasks.HANDLERS["update_task"](world, {"taskId": task, "title": "Reply to GameDeck Asia"})
    assert world.tasks.tasks[task].updated == "2028-08-16T09:30:01+08:00"
    gmail.HANDLERS["create_draft"](world, {"to": ["a@b.sg"], "body": "x"})
    assert world.clock_seq == 2
