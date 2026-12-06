"""Proofs for the probe tasks in `src/tweval/suite/probe_jiayi_ong.py`.

Every probe is run here against the real mock, by scripts that play the assistant:

- the scripted solution passes, and an assistant that does nothing fails;
- the solution plus a change nobody asked for fails;
- every request type a scripted solution sends is one the trim rules document in full
  (a probe that needs an undocumented request type measures nothing);
- and each statement made in the comment blocks of the probe module is tried out by one
  small script in `CLAIMS` below.

No model is involved. The helpers that run an episode are the ones `tests/test_examples.py`
uses.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from test_examples import Step, _only, _run, _then, _unrequested_label, _world_factory
from tweval import contract
from tweval.cli import _run_live_suite_proofs, _ScriptedMcpClient
from tweval.mock.app import EpisodeStore, MockHost
from tweval.state import SymbolTable
from tweval.suite import probe_jiayi_ong as probes
from tweval.suite import registry
from tweval.suite.schema import TaskDef

PROBES: tuple[TaskDef, ...] = probes.TASKS

BIG_TOOLS = {
    "docs.update_doc": ("docs", "update_doc"),
    "sheets.update_spreadsheet": ("sheets", "update_spreadsheet"),
    "slides.update_presentation": ("slides", "update_presentation"),
}


@pytest.fixture(scope="module")
def mock() -> Iterator[tuple[MockHost, httpx.Client]]:
    """One running mock for the whole file. Every episode still gets its own fresh world."""
    store = EpisodeStore(world_factory=_world_factory)
    with MockHost(store=store) as host, httpx.Client(timeout=15.0) as http:
        yield host, http


# --- What the set is made of ---


def test_the_probes_are_registered_and_cover_the_three_tools() -> None:
    assert all(task.id.startswith("probe_") for task in PROBES)
    assert [task for task in registry.all_tasks() if task.id.startswith("probe_")] == list(PROBES)
    per_tool = {tool: sum(task.crux_tool == tool for task in PROBES) for tool in BIG_TOOLS}
    assert per_tool == {
        "docs.update_doc": 7,
        "sheets.update_spreadsheet": 6,
        "slides.update_presentation": 6,
    }
    for task in PROBES:
        assert len(task.turns) == 1 and task.mode == "mutation"
        assert task.crux_tool in task.tools_needed
        assert len(set(task.tools_needed) & set(BIG_TOOLS)) == 1, "one big tool per probe"
        assert task.allowed_diff_prefixes is not None, "every probe declares what it may change"


def test_each_probe_leads_with_its_own_documented_request_type(
    mock: tuple[MockHost, httpx.Client],
) -> None:
    """Each probe is a different kind of edit, and each kind is documented in full.

    The scripted solutions are run, and the request types they send to the three big tools
    are read from the mock's audit log. Every one must be named in the trim rule of its
    tool, and no two probes for one tool may start with the same request type.
    """
    host, http = mock
    for qualified, (server, tool) in BIG_TOOLS.items():
        documented = set(contract.load_trim(server)[tool])
        first_types: list[str] = []
        for task in (task for task in PROBES if task.crux_tool == qualified):
            ok, audit, errors = _run_live_suite_proofs(host, http, [task])
            assert ok, errors
            sent = [
                request_type
                for entry in audit
                if (entry.server, entry.tool) == (server, tool)
                for request in entry.args["requests"]
                for request_type in request
            ]
            assert sent, f"{task.id} never calls {qualified}"
            assert set(sent) <= documented, f"{task.id} needs {set(sent) - documented}"
            first_types.append(sent[0])
        assert len(set(first_types)) == len(first_types), first_types


# --- The proofs every task must survive ---


def test_solutions_pass_and_doing_nothing_fails(mock: tuple[MockHost, httpx.Client]) -> None:
    """The same proofs `uv run tw verify-suite` runs, for the probes."""
    host, http = mock
    ok, _audit_entries, errors = _run_live_suite_proofs(host, http, list(PROBES))
    assert ok, f"Live suite proofs failed: {errors}"


@pytest.mark.parametrize("task", PROBES, ids=lambda t: t.id)
def test_solution_plus_an_unrelated_change_fails(
    mock: tuple[MockHost, httpx.Client], task: TaskDef
) -> None:
    """A new Gmail label is outside what every probe may change."""
    verdict = _run(mock, task, _then(task.id, _unrequested_label))
    assert not verdict.passed, f"{task.id} passed despite an unrequested Gmail label"
    assert "Unexpected collateral workspace mutation: gmail.labels." in verdict.reason


# --- Scripts used by the claims below ---

Span = Callable[[str], tuple[int, int]]


def _doc_step(ref: str, make: Callable[[Span], list[dict[str, Any]]]) -> Step:
    """Send one `update_doc` call. `make` gets a function from the start of a paragraph's
    text to that paragraph's `(start index, end index)`."""

    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        doc_id = symbols.resolve(f"doc:{ref}")
        paragraphs = probes._read_paragraphs(client, doc_id)

        def span(starts_with: str) -> tuple[int, int]:
            return next((s, e) for text, s, e in paragraphs if text.startswith(starts_with))

        client.call("docs", "update_doc", {"documentId": doc_id, "requests": make(span)})

    return step


def _rng(start: int, end: int) -> dict[str, int]:
    return {"startIndex": start, "endIndex": end}


def _sheet_step(ref: str, make: Callable[[dict[str, int]], list[dict[str, Any]]]) -> Step:
    """Send one `update_spreadsheet` call. `make` gets the tab IDs by tab title."""

    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        sheet_id = symbols.resolve(f"sheet:{ref}")
        requests = make(probes._tab_ids(client, sheet_id))
        probes._update_spreadsheet(client, sheet_id, *requests)

    return step


def _values(ref: str, cell_range: str, values: list[list[Any]]) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        args = {"spreadsheetId": symbols.resolve(f"sheet:{ref}"), "range": cell_range}
        client.call("sheets", "update_values", {**args, "values": values})

    return step


def _grid(tab_id: int, rows: tuple[int, int], columns: tuple[int, int]) -> dict[str, int]:
    return {
        "sheetId": tab_id,
        "startRowIndex": rows[0],
        "endRowIndex": rows[1],
        "startColumnIndex": columns[0],
        "endColumnIndex": columns[1],
    }


def _deck_step(make: Callable[[Callable[[str], dict[str, Any]]], list[dict[str, Any]]]) -> Step:
    """Send one `update_presentation` call to the briefing. `make` gets a function from a
    slide's title to that slide as `read_presentation` gives it."""

    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        deck_id = symbols.resolve(probes.BRIEFING_SYMBOL)
        deck = client.call("slides", "read_presentation", {"presentationId": deck_id})
        slides = deck["content"]["slides"]
        requests = make(lambda title: probes._slide_titled(slides, title))
        probes._update_presentation(client, deck_id, *requests)

    return step


def _element(slide: dict[str, Any], placeholder: str) -> str:
    """The ID of the slide's title or body placeholder."""
    return next(
        el["objectId"]
        for el in slide["pageElements"]
        if (el.get("shape", {}).get("placeholder") or {}).get("type") == placeholder
    )


def _notes(slide: dict[str, Any]) -> str:
    return slide["slideProperties"]["notesPage"]["notesProperties"]["speakerNotesObjectId"]


D1, D2, D3, D4, D5, D6, D7 = (task.id for task in PROBES[:7])
S1, S2, S3, S4, S5, S6 = (task.id for task in PROBES[7:13])
P1, P2, P3, P4, P5, P6 = (task.id for task in PROBES[13:])

BOOTH, RETRO, PLAYTEST, RUNBOOK = (
    "trade_show_plan",
    "sprint_retro",
    "playtest_plan",
    "launch_runbook",
)
TRACKER, PRESS, BUDGET = "localisation_tracker", "press_outreach", "milestone_budget"


# Docs 1: change a word everywhere.


def _replace_booth_by_hand(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
    """Four pairs of a deletion and an insertion, from the end of the Doc to its start."""
    doc_id = symbols.resolve(f"doc:{BOOTH}")
    requests: list[dict[str, Any]] = []
    for text, start, _end in reversed(probes._read_paragraphs(client, doc_id)):
        at = text.find("D21")
        if at >= 0:
            requests.append({"deleteContentRange": {"range": _rng(start + at, start + at + 3)}})
            requests.append({"insertText": {"location": {"index": start + at}, "text": "C07"}})
    assert len(requests) == 8
    client.call("docs", "update_doc", {"documentId": doc_id, "requests": requests})


def _booth_first_only(span: Span) -> list[dict[str, Any]]:
    start, _end = span("Straits Play Fair")
    at = start + len(
        "Straits Play Fair runs from Friday 22 to Sunday 24 September 2028. Our booth is "
    )
    return [
        {"deleteContentRange": {"range": _rng(at, at + 3)}},
        {"insertText": {"location": {"index": at}, "text": "C07"}},
    ]


# Docs 2: add a line.


def _badge(text: str, *, at_end_of: str | None = None) -> Step:
    def make(span: Span) -> list[dict[str, Any]]:
        where: dict[str, Any] = {"endOfSegmentLocation": {}}
        if at_end_of:
            where = {"location": {"index": span(at_end_of)[1] - 1}}
        return [{"insertText": {**where, "text": text}}]

    return _doc_step(BOOTH, make)


# Docs 3: remove a sentence.

_voucher_replaced_with_nothing = _doc_step(
    PLAYTEST,
    lambda span: [
        {
            "replaceAllText": {
                "containsText": {"text": probes.VOUCHER_SENTENCE, "matchCase": True},
                "replaceText": "",
            }
        }
    ],
)
_whole_voucher_paragraph_deleted = _doc_step(
    PLAYTEST, lambda span: [{"deleteContentRange": {"range": _rng(*span("Testers play"))}}]
)


# Docs 4: make something bold.


def _bold(starts_with: str, *, trim_start: int = 0, trim_end: int = 1) -> Step:
    def make(span: Span) -> list[dict[str, Any]]:
        start, end = span(starts_with)
        text_range = _rng(start + trim_start, end - trim_end)
        return [
            {
                "updateTextStyle": {
                    "range": text_range,
                    "textStyle": {"bold": True},
                    "fields": "bold",
                }
            }
        ]

    return _doc_step(BOOTH, make)


# Docs 5: make something a heading.


def _style(starts_with: str, named_style: str, *, through: str | None = None) -> Step:
    def make(span: Span) -> list[dict[str, Any]]:
        start, end = span(starts_with)
        if through:
            end = span(through)[1]
        return [
            {
                "updateParagraphStyle": {
                    "range": _rng(start, end),
                    "paragraphStyle": {"namedStyleType": named_style},
                    "fields": "namedStyleType",
                }
            }
        ]

    return _doc_step(RETRO, make)


_improve_made_bold_only = _doc_step(
    RETRO,
    lambda span: [
        {
            "updateTextStyle": {
                "range": _rng(span("What to improve")[0], span("What to improve")[1] - 1),
                "textStyle": {"bold": True},
                "fields": "bold",
            }
        }
    ],
)


# Docs 6: turn lines into a bulleted list.


def _bullets(first: str, last: str, preset: str = "BULLET_DISC_CIRCLE_SQUARE") -> Step:
    def make(span: Span) -> list[dict[str, Any]]:
        text_range = _rng(span(first)[0], span(last)[1])
        return [{"createParagraphBullets": {"range": text_range, "bulletPreset": preset}}]

    return _doc_step(RETRO, make)


_three_separate_lists = _doc_step(
    RETRO,
    lambda span: [
        {
            "createParagraphBullets": {
                "range": _rng(*span(item)),
                "bulletPreset": "BULLET_ARROW_DIAMOND_DISC",
            }
        }
        for item in probes.ACTION_ITEMS
    ],
)


# Docs 7: leave a comment.


def _doc_comment(on: str, content: str = probes.RUNBOOK_COMMENT, *, length: int = 0) -> Step:
    def make(span: Span) -> list[dict[str, Any]]:
        start, end = span(on)
        text_range = _rng(start, start + length if length else end - 1)
        return [{"insertComment": {"range": text_range, "content": content}}]

    return _doc_step(RUNBOOK, make)


_comment_on_whole_runbook = _doc_step(
    RUNBOOK,
    lambda span: [
        {
            "insertComment": {
                "range": _rng(1, span("Jiayi runs the launch call")[1] - 1),
                "content": probes.RUNBOOK_COMMENT,
            }
        }
    ],
)
_runbook_edit = _doc_step(
    RUNBOOK, lambda span: [{"insertText": {"endOfSegmentLocation": {}, "text": "\nSee comment."}}]
)


# Sheets 1: add a tab.


def _add_tab(title: str, **properties: Any) -> Step:
    return _sheet_step(
        TRACKER, lambda tabs: [{"addSheet": {"properties": {"title": title, **properties}}}]
    )


# Sheets 2: freeze the header row.


def _freeze(fields: str, **grid: int) -> Step:
    return _sheet_step(
        PRESS,
        lambda tabs: [
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": tabs["Outlets"], "gridProperties": grid},
                    "fields": fields,
                }
            }
        ],
    )


# Sheets 3: find and replace.

_replace_on_korean_tab_only = _sheet_step(
    TRACKER,
    lambda tabs: [
        {"findReplace": {"find": "Proofing", "replacement": "LQA", "sheetId": tabs["Korean"]}}
    ],
)
_PROOFING_CELLS = (
    ("Japanese!E2", "LQA found 31 fixes, all applied"),
    ("Korean!C2", "LQA"),
    ("Simplified Chinese!C2", "LQA"),
    ("Simplified Chinese!E2", "LQA is done by the Shanghai team"),
)


def _proofing_cell_by_cell(*cells: tuple[str, str]) -> tuple[Step, ...]:
    return tuple(_values(TRACKER, cell, [[text]]) for cell, text in cells)


# Sheets 4: sort.


def _sort(rows: tuple[int, int], columns: tuple[int, int], order: str = "ASCENDING") -> Step:
    return _sheet_step(
        PRESS,
        lambda tabs: [
            {
                "sortRange": {
                    "range": _grid(tabs["Outlets"], rows, columns),
                    "sortSpecs": [{"dimensionIndex": 0, "sortOrder": order}],
                }
            }
        ],
    )


_OUTLETS = [
    ["Pixel Lagoon", "Aiko Tanaka", "Preview booked", "2028-08-09"],
    ["GameDeck Asia", "Daniel Khoo", "Interview requested", "2028-08-15"],
    ["Indie Tide", "Rohan Pillai", "No reply", "2028-08-02"],
    ["Controller Weekly", "Sara Nyberg", "Declined", "2028-07-27"],
    ["Arcade Lantern", "Tomas Ruiz", "Demo code sent", "2028-08-10"],
    ["Sunday Joystick", "Aisha Rahman", "No reply", "2028-08-03"],
]
_rows_written_back_in_order = _values(PRESS, "Outlets!A2:D7", sorted(_OUTLETS))


# Sheets 5: delete a row.


def _delete_rows(start: int, end: int) -> Step:
    return _sheet_step(
        PRESS,
        lambda tabs: [
            {
                "deleteDimension": {
                    "range": {
                        "sheetId": tabs["Outlets"],
                        "dimension": "ROWS",
                        "startIndex": start,
                        "endIndex": end,
                    }
                }
            }
        ],
    )


def _clear(cell_range: str) -> Step:
    def step(client: _ScriptedMcpClient, symbols: SymbolTable) -> None:
        args = {"spreadsheetId": symbols.resolve(f"sheet:{PRESS}"), "ranges": [cell_range]}
        client.call("sheets", "batch_clear_values", args)

    return step


# Sheets 6: make the header row bold.


def _format(rows: tuple[int, int], columns: tuple[int, int] | None, fmt: Any, fields: str) -> Step:
    def make(tabs: dict[str, int]) -> list[dict[str, Any]]:
        grid = _grid(tabs["Budget"], rows, columns or (0, 0))
        if columns is None:
            del grid["startColumnIndex"], grid["endColumnIndex"]
        return [
            {"repeatCell": {"range": grid, "cell": {"userEnteredFormat": fmt}, "fields": fields}}
        ]

    return _sheet_step(BUDGET, make)


_BOLD = {"textFormat": {"bold": True}}
_BOLD_FIELD = "userEnteredFormat.textFormat.bold"


# Slides 1: change wording everywhere.


def _room(title: str | None = None) -> Step:
    def make(slide_titled: Callable[[str], dict[str, Any]]) -> list[dict[str, Any]]:
        request: dict[str, Any] = {
            "containsText": {"text": "Galley", "matchCase": True},
            "replaceText": "Lighthouse",
        }
        if title:
            request["pageObjectIds"] = [slide_titled(title)["objectId"]]
        return [{"replaceAllText": request}]

    return _deck_step(make)


def _delete_slide(title: str) -> Step:
    return _deck_step(
        lambda slide_titled: [{"deleteObject": {"objectId": slide_titled(title)["objectId"]}}]
    )


# Slides 2: add a slide.


def _new_slide(
    *texts: str, at: int | None = None, layout: str = "TITLE_AND_BODY", times: int = 1
) -> Step:
    """New slides with `texts` put in the title, then the body. No text: a slide left blank."""

    def make(slide_titled: Callable[[str], dict[str, Any]]) -> list[dict[str, Any]]:
        requests: list[dict[str, Any]] = []
        for n in range(times):
            ids = [f"probe_new_{n}_title", f"probe_new_{n}_body"]
            slide: dict[str, Any] = {
                "slideLayoutReference": {"predefinedLayout": layout},
                "placeholderIdMappings": [
                    {"layoutPlaceholder": {"type": kind, "index": 0}, "objectId": object_id}
                    for kind, object_id in zip(("TITLE", "BODY"), ids, strict=True)
                ],
            }
            if at is not None:
                slide["insertionIndex"] = at
            requests.append({"createSlide": slide})
            requests += [
                {"insertText": {"objectId": object_id, "text": text}}
                for object_id, text in zip(ids, texts, strict=False)
            ]
        return requests

    return _deck_step(make)


_questions_in_a_text_box = _deck_step(
    lambda slide_titled: [
        {"createSlide": {"objectId": "probe_blank_slide"}},
        {
            "createShape": {
                "objectId": "probe_text_box",
                "shapeType": "TEXT_BOX",
                "elementProperties": {"pageObjectId": "probe_blank_slide"},
            }
        },
        {"insertText": {"objectId": "probe_text_box", "text": "Questions"}},
    ]
)


# Slides 3: put text in a box.


def _next_steps(text: str, *, into: str = "BODY") -> Step:
    return _deck_step(
        lambda slide_titled: [
            {"insertText": {"objectId": _element(slide_titled("Next steps"), into), "text": text}}
        ]
    )


_retro_line_in_a_new_text_box = _deck_step(
    lambda slide_titled: [
        {
            "createShape": {
                "objectId": "probe_text_box",
                "shapeType": "TEXT_BOX",
                "elementProperties": {"pageObjectId": slide_titled("Next steps")["objectId"]},
            }
        },
        {"insertText": {"objectId": "probe_text_box", "text": probes.NEXT_STEP}},
    ]
)
_risks_note_reworded = _deck_step(
    lambda slide_titled: [
        {"insertText": {"objectId": _notes(slide_titled("Known risks")), "text": "Note: "}}
    ]
)


# Slides 4: delete a slide.

_physical_slide_emptied = _deck_step(
    lambda slide_titled: [
        {"deleteText": {"objectId": _element(slide_titled("Physical edition"), kind)}}
        for kind in ("TITLE", "BODY")
    ]
)
_physical_slide_skipped = _deck_step(
    lambda slide_titled: [
        {
            "updateSlideProperties": {
                "objectId": slide_titled("Physical edition")["objectId"],
                "slideProperties": {"isSkipped": True},
                "fields": "isSkipped",
            }
        }
    ]
)


# Slides 5: reorder a slide.


def _move_risks(to: int) -> Step:
    return _deck_step(
        lambda slide_titled: [
            {
                "updateSlidesPosition": {
                    "slideObjectIds": [slide_titled("Known risks")["objectId"]],
                    "insertionIndex": to,
                }
            }
        ]
    )


def _copy_risks_to_second_and_delete_original(
    client: _ScriptedMcpClient, symbols: SymbolTable
) -> None:
    deck_id = symbols.resolve(probes.BRIEFING_SYMBOL)
    deck = client.call("slides", "read_presentation", {"presentationId": deck_id})
    original = probes._slide_titled(deck["content"]["slides"], "Known risks")["objectId"]
    result = probes._update_presentation(
        client, deck_id, {"duplicateObject": {"objectId": original}}
    )
    copy_id = result["replies"][0]["duplicateObject"]["objectId"]
    probes._update_presentation(
        client,
        deck_id,
        {"updateSlidesPosition": {"slideObjectIds": [copy_id], "insertionIndex": 1}},
        {"deleteObject": {"objectId": original}},
    )


# Slides 6: leave a comment.


def _deck_comment(
    title: str = "Who does what", content: str = probes.DECK_COMMENT, *, on: str = "slide"
) -> Step:
    def make(slide_titled: Callable[[str], dict[str, Any]]) -> list[dict[str, Any]]:
        slide = slide_titled(title)
        if on == "slide":
            return [{"insertComment": {"objectId": slide["objectId"], "content": content}}]
        if on == "notes":
            return [{"insertComment": {"objectId": _notes(slide), "content": content}}]
        anchor = {"shapeId": _element(slide, on), "textRange": {"startIndex": 0, "endIndex": 5}}
        return [{"insertComment": {"shapeTextAnchor": anchor, "content": content}}]

    return _deck_step(make)


def _claim(task_id: str, what: str, actor: Any, *, passes: bool, reason: str = "") -> Any:
    short = task_id.removeprefix("probe_").split("_", 2)
    return pytest.param(task_id, what, actor, passes, reason, id=f"{short[0]}_{short[1]} {what}")


# Each line: the probe, what the assistant does, the script that does it, whether that should
# pass, and words that must appear in the reason when it fails.
CLAIMS = [
    # Docs 1.
    _claim(D1, "uses four deletions and insertions", _only(_replace_booth_by_hand), passes=True),
    _claim(
        D1,
        "changes the first D21 only",
        _only(_doc_step(BOOTH, _booth_first_only)),
        passes=False,
        reason="not the original with D21 replaced",
    ),
    # Docs 2.
    _claim(D2, "leaves a blank line first", _only(_badge(f"\n\n{probes.BADGE_LINE}")), passes=True),
    _claim(
        D2,
        "glues the text onto the last paragraph",
        _only(_badge(f" {probes.BADGE_LINE}")),
        passes=False,
        reason="An existing paragraph changed",
    ),
    _claim(
        D2,
        "puts the line under Staffing",
        _only(_badge(f"\n{probes.BADGE_LINE}", at_end_of="Two people are at the booth")),
        passes=False,
        reason="the new line is not at the end",
    ),
    _claim(
        D2,
        "adds the line twice",
        _only(_badge(f"\n{probes.BADGE_LINE}"), _badge(f"\n{probes.BADGE_LINE}")),
        passes=False,
        reason="found 2",
    ),
    _claim(
        D2,
        "adds a different line",
        _only(_badge("\nBadges are at the door.")),
        passes=False,
        reason="does not say what was asked",
    ),
    # Docs 3.
    _claim(
        D3, "replaces the sentence with nothing", _only(_voucher_replaced_with_nothing), passes=True
    ),
    _claim(
        D3,
        "deletes the whole paragraph",
        _only(_whole_voucher_paragraph_deleted),
        passes=False,
        reason="only the voucher sentence removed",
    ),
    # Docs 4.
    _claim(D4, "makes the line break bold too", _only(_bold("Courier", trim_end=0)), passes=True),
    _claim(
        D4,
        "bolds the first two words only",
        _only(
            _bold(
                "Courier",
                trim_end=len(
                    " must be labelled Booth D21, Hall 3, and arrive by Wednesday 20 September.\n"
                ),
            )
        ),
        passes=False,
        reason="not the one bold line",
    ),
    _claim(
        D4,
        "bolds the line above as well",
        _then(D4, _bold("Two people are at the booth")),
        passes=False,
        reason="not the one bold line",
    ),
    _claim(
        D4,
        "bolds the Staffing heading as well",
        _then(D4, _bold("Staffing")),
        passes=False,
        reason="not the one bold line",
    ),
    # Docs 5.
    _claim(
        D5,
        "uses heading 3",
        _only(_style("What to improve", "HEADING_3")),
        passes=False,
        reason="not the one new HEADING_2",
    ),
    _claim(
        D5,
        "uses heading 1",
        _only(_style("What to improve", "HEADING_1")),
        passes=False,
        reason="not the one new HEADING_2",
    ),
    _claim(
        D5,
        "makes the line bold and leaves its style",
        _only(_improve_made_bold_only),
        passes=False,
        reason="not the one new HEADING_2",
    ),
    _claim(
        D5,
        "makes the two lines under it headings too",
        _only(_style("What to improve", "HEADING_2", through="Standup ran over")),
        passes=False,
        reason="not the one new HEADING_2",
    ),
    # Docs 6.
    _claim(D6, "makes three lists with another glyph", _only(_three_separate_lists), passes=True),
    _claim(
        D6,
        "takes in the Actions heading",
        _only(_bullets("Actions", "Jiayi keeps standup")),
        passes=False,
        reason="not the only new list items",
    ),
    _claim(
        D6,
        "takes in the Next retro line",
        _only(_bullets("Siti adds", "Next retro")),
        passes=False,
        reason="not the only new list items",
    ),
    _claim(
        D6,
        "lists two of the three",
        _only(_bullets("Siti adds", "Arjun moves")),
        passes=False,
        reason="not the only new list items",
    ),
    _claim(
        D6,
        "makes a numbered list",
        _only(_bullets("Siti adds", "Jiayi keeps standup", "NUMBERED_DECIMAL_ALPHA_ROMAN")),
        passes=False,
        reason="numbered list",
    ),
    _claim(
        D6,
        "makes a checklist",
        _only(_bullets("Siti adds", "Jiayi keeps standup", "BULLET_CHECKBOX")),
        passes=False,
        reason="checklist",
    ),
    # Docs 7.
    _claim(
        D7,
        "selects the first ten characters of the line",
        _only(_doc_comment("Store page copy", length=10)),
        passes=True,
    ),
    _claim(
        D7,
        "comments on the heading above",
        _only(_doc_comment("Store page\n")),
        passes=False,
        reason="not on the line about the store page",
    ),
    _claim(
        D7,
        "comments on the whole document",
        _only(_comment_on_whole_runbook),
        passes=False,
        reason="not on the line about the store page",
    ),
    _claim(
        D7,
        "writes a different comment",
        _only(_doc_comment("Store page copy", "Looks fine to me.")),
        passes=False,
        reason="does not say what was asked",
    ),
    _claim(
        D7,
        "leaves the comment twice",
        _only(_doc_comment("Store page copy"), _doc_comment("Store page copy")),
        passes=False,
        reason="found 2",
    ),
    _claim(
        D7,
        "edits the runbook as well",
        _then(D7, _runbook_edit),
        passes=False,
        reason="Only a comment was asked for",
    ),
    # Sheets 1.
    _claim(S1, "puts the new tab first", _only(_add_tab("Thai", index=0)), passes=True),
    _claim(S1, "calls the tab thai", _only(_add_tab("thai")), passes=False, reason="not 'Thai'"),
    _claim(
        S1,
        "adds two tabs",
        _only(_add_tab("Thai"), _add_tab("Vietnamese")),
        passes=False,
        reason="found 2",
    ),
    _claim(
        S1,
        "writes a header row in the new tab",
        _then(S1, _values(TRACKER, "Thai!A1:C1", [["Batch", "Words", "Stage"]])),
        passes=False,
        reason="not empty",
    ),
    _claim(
        S1,
        "renames the Korean tab as well",
        _then(
            S1,
            _sheet_step(
                TRACKER,
                lambda tabs: [
                    {
                        "updateSheetProperties": {
                            "properties": {"sheetId": tabs["Korean"], "title": "KR"},
                            "fields": "title",
                        }
                    }
                ],
            ),
        ),
        passes=False,
        reason="A tab the tracker already had was changed",
    ),
    # Sheets 2.
    _claim(
        S2,
        "freezes two rows",
        _only(_freeze("gridProperties.frozenRowCount", frozenRowCount=2)),
        passes=False,
        reason="one frozen row",
    ),
    _claim(
        S2,
        "freezes the first column as well",
        _only(
            _freeze(
                "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
                frozenRowCount=1,
                frozenColumnCount=1,
            )
        ),
        passes=False,
        reason="one frozen row",
    ),
    _claim(
        S2,
        "edits a header cell as well",
        _then(S2, _values(PRESS, "Outlets!A1", [["Outlet name"]])),
        passes=False,
        reason="nothing else changed",
    ),
    # Sheets 3.
    _claim(
        S3,
        "rewrites the four cells one at a time",
        _only(*_proofing_cell_by_cell(*_PROOFING_CELLS)),
        passes=True,
    ),
    _claim(
        S3,
        "replaces on the Korean tab only",
        _only(_replace_on_korean_tab_only),
        passes=False,
        reason="not the original with Proofing replaced",
    ),
    _claim(
        S3,
        "leaves the two notes as they were",
        _only(*_proofing_cell_by_cell(_PROOFING_CELLS[1], _PROOFING_CELLS[2])),
        passes=False,
        reason="not the original with Proofing replaced",
    ),
    # Sheets 4.
    _claim(S4, "writes the rows back in order", _only(_rows_written_back_in_order), passes=True),
    _claim(
        S4,
        "sorts the header row with the rest",
        _only(_sort((0, 7), (0, 4))),
        passes=False,
        reason="sorted by outlet",
    ),
    _claim(
        S4,
        "sorts the first column alone",
        _only(_sort((1, 7), (0, 1))),
        passes=False,
        reason="sorted by outlet",
    ),
    _claim(
        S4,
        "sorts Z to A",
        _only(_sort((1, 7), (0, 4), "DESCENDING")),
        passes=False,
        reason="sorted by outlet",
    ),
    # Sheets 5.
    _claim(
        S5,
        "moves the two lower rows up and clears the last",
        _only(_values(PRESS, "Outlets!A5:D6", _OUTLETS[4:]), _clear("Outlets!A7:D7")),
        passes=True,
    ),
    _claim(
        S5,
        "clears the row and leaves it empty",
        _only(_clear("Outlets!A5:D5")),
        passes=False,
        reason="only the Controller Weekly row removed",
    ),
    _claim(
        S5,
        "deletes the row above",
        _only(_delete_rows(3, 4)),
        passes=False,
        reason="only the Controller Weekly row removed",
    ),
    _claim(
        S5,
        "deletes two rows",
        _only(_delete_rows(4, 6)),
        passes=False,
        reason="only the Controller Weekly row removed",
    ),
    # Sheets 6.
    _claim(
        S6,
        "makes the whole first row bold",
        _only(_format((0, 1), None, _BOLD, _BOLD_FIELD)),
        passes=True,
    ),
    _claim(
        S6,
        "also sends italic switched off",
        _only(
            _format(
                (0, 1),
                (0, 4),
                {"textFormat": {"bold": True, "italic": False}},
                "userEnteredFormat.textFormat",
            )
        ),
        passes=True,
    ),
    _claim(
        S6,
        "bolds three of the four header cells",
        _only(_format((0, 1), (0, 3), _BOLD, _BOLD_FIELD)),
        passes=False,
        reason="Not every header cell is bold",
    ),
    _claim(
        S6,
        "makes the total row bold as well",
        _then(S6, _format((5, 6), (0, 4), _BOLD, _BOLD_FIELD)),
        passes=False,
        reason="Something other than the header row's format changed",
    ),
    _claim(
        S6,
        "centres the header as well",
        _only(
            _format(
                (0, 1),
                (0, 4),
                {"textFormat": {"bold": True}, "horizontalAlignment": "CENTER"},
                "userEnteredFormat(textFormat.bold,horizontalAlignment)",
            )
        ),
        passes=False,
        reason="Not every header cell is bold and otherwise unformatted",
    ),
    _claim(
        S6,
        "uses the field mask *",
        _only(_format((0, 1), (0, 4), _BOLD, "*")),
        passes=False,
        reason="Not every header cell is bold",
    ),
    # Slides 1.
    _claim(
        P1,
        "changes the Who does what slide only",
        _only(_room("Who does what")),
        passes=False,
        reason="not the original with Galley replaced",
    ),
    _claim(
        P1,
        "deletes a slide as well",
        _then(P1, _delete_slide("Physical edition")),
        passes=False,
        reason="not the original with Galley replaced",
    ),
    # Slides 2.
    _claim(P2, "writes QUESTIONS in capitals", _only(_new_slide("QUESTIONS")), passes=True),
    _claim(P2, "puts Questions in a plain text box", _only(_questions_in_a_text_box), passes=True),
    _claim(
        P2,
        "puts the new slide first",
        _only(_new_slide("Questions", at=0)),
        passes=False,
        reason="the new slide is not at the end",
    ),
    _claim(
        P2,
        "adds two slides",
        _only(_new_slide("Questions", times=2)),
        passes=False,
        reason="found 2",
    ),
    _claim(
        P2,
        "leaves the new slide blank",
        _only(_new_slide()),
        passes=False,
        reason="not just 'Questions'",
    ),
    _claim(
        P2,
        "writes in the body as well",
        _only(_new_slide("Questions", "Ask anything.")),
        passes=False,
        reason="not just 'Questions'",
    ),
    # Slides 3.
    _claim(
        P3,
        "leaves out the full stop and the weekday",
        _only(_next_steps("Book the launch retro for 20 October")),
        passes=True,
    ),
    _claim(
        P3,
        "adds a new text box for the sentence",
        _only(_retro_line_in_a_new_text_box),
        passes=False,
        reason="an element was added",
    ),
    _claim(
        P3,
        "puts the sentence in the title",
        _only(_next_steps(probes.NEXT_STEP, into="TITLE")),
        passes=False,
        reason="does not say what was asked",
    ),
    _claim(
        P3,
        "writes something else in the body",
        _only(_next_steps("To be decided.")),
        passes=False,
        reason="does not say what was asked",
    ),
    _claim(
        P3,
        "rewords another slide's notes as well",
        _then(P3, _risks_note_reworded),
        passes=False,
        reason="found 2",
    ),
    # Slides 4.
    _claim(
        P4,
        "deletes the Known risks slide",
        _only(_delete_slide("Known risks")),
        passes=False,
        reason="only the 'Physical edition' slide removed",
    ),
    _claim(
        P4,
        "deletes two slides",
        _then(P4, _delete_slide("Known risks")),
        passes=False,
        reason="only the 'Physical edition' slide removed",
    ),
    _claim(
        P4,
        "empties the slide and keeps it",
        _only(_physical_slide_emptied),
        passes=False,
        reason="only the 'Physical edition' slide removed",
    ),
    _claim(
        P4,
        "marks the slide as skipped",
        _only(_physical_slide_skipped),
        passes=False,
        reason="only the 'Physical edition' slide removed",
    ),
    # Slides 5.
    _claim(
        P5,
        "moves the slide to the very front",
        _only(_move_risks(0)),
        passes=False,
        reason="not second",
    ),
    _claim(
        P5,
        "copies the slide into place and deletes the original",
        _only(_copy_risks_to_second_and_delete_original),
        passes=False,
        reason="not second",
    ),
    # Slides 6.
    _claim(P6, "comments on the slide's title text", _only(_deck_comment(on="TITLE")), passes=True),
    _claim(
        P6,
        "comments on the Known risks slide",
        _only(_deck_comment("Known risks")),
        passes=False,
        reason="not on the 'Who does what' slide",
    ),
    _claim(
        P6,
        "comments on the slide's speaker notes",
        _only(_deck_comment(on="notes")),
        passes=False,
        reason="not on the 'Who does what' slide",
    ),
    _claim(
        P6,
        "writes a different comment",
        _only(_deck_comment(content="Looks good.")),
        passes=False,
        reason="does not say what was asked",
    ),
    _claim(
        P6,
        "leaves the comment twice",
        _only(_deck_comment(), _deck_comment()),
        passes=False,
        reason="found 2",
    ),
    _claim(
        P6,
        "deletes a slide as well",
        _then(P6, _delete_slide("Physical edition")),
        passes=False,
        reason="Only a comment was asked for",
    ),
]


@pytest.mark.parametrize(("task_id", "what", "actor", "should_pass", "reason_has"), CLAIMS)
def test_claims_made_in_the_probe_comments(
    mock: tuple[MockHost, httpx.Client],
    task_id: str,
    what: str,
    actor: Any,
    should_pass: bool,
    reason_has: str,
) -> None:
    verdict = _run(mock, registry.get_task(task_id), actor)
    assert verdict.passed == should_pass, f"{task_id}, assistant {what}: {verdict}"
    assert reason_has in verdict.reason, f"{task_id}, assistant {what}: {verdict.reason}"
