"""Probe tasks for the three big editing tools, set in the example world `worlds/jiayi_ong/`.

What probes are for:
  `docs.update_doc`, `sheets.update_spreadsheet`, and `slides.update_presentation` each take a
  list of requests, and the only thing a model knows about the shape of a request is the
  tool's description. Those three descriptions are trimmed (`contract/trim/`). A probe is one
  small everyday edit that can only be done with one of the three tools. Run the probes with
  the descriptions as served and again with `--untrimmed`, and compare the "Rejected Tool
  Calls" table of the two reports: it shows whether the model can still form the calls from
  the text it is given. Do this whenever a description or a trim rule changes.

How to run them:
  `tw run --tasks` takes task IDs or a persona name, and the persona name would bring the six
  example tasks along. So pass the probe IDs:

      ids=$(uv run python -c "from tweval.suite import probe_jiayi_ong as p; \
          print(','.join(t.id for t in p.TASKS))")
      uv run tw run --model lfm3 --trials 2 --tasks "$ids" --out runs/probe_trimmed
      uv run tw run --model lfm3 --trials 2 --tasks "$ids" --out runs/probe_untrimmed --untrimmed

  If a run is resumed with `--resume`, repeat `--untrimmed` on the resumed command: the flag
  is not stored with the run.

What probes are not:
  They are not a benchmark. Nineteen tasks on one account measure nothing about how useful a
  model is, and the numbers are only meaningful as a difference between two runs of the same
  probes. They are not a template for training content either: the requests are deliberately
  plain, the files are easy to find, and each one needs a single kind of edit, so that a
  failure points at the tool call and not at the search.

Every probe:
  - is one request a person might type, with no IDs, no tool names, and no request type;
  - names its file by words that only one title in the world has, and says what kind of
    file it is ("doc", "sheet", "deck"), the way people do. Without that word the base model
    often answered "where is this stored?" and called no tool at all;
  - is a different kind of edit from the other probes for the same tool;
  - is graded on the stored file afterwards, never on which requests were sent;
  - declares the one or two paths it may change (`allowed_diff_prefixes`). After the verifier
    passes, `_check_diff_scope` in `schema.py` fails the episode if anything user-visible
    changed outside them: another file, a renamed file, a new comment on an edited file, an
    edit to the content of a file that was only to be commented on.

How the verifiers compare a file with its starting state:
  Each tool has one "view" function below (`_doc_view`, `_sheet_view`, `_slide_view`) that
  reduces the stored file to what a person would see. A verifier builds the view it expects
  from the starting view and requires the final view to equal it. So one comparison says both
  that the edit was made and that the rest of the file is as it was. What each view leaves
  out is written on the view function, and nothing left out is ever checked.

`tests/test_probes.py` proves each probe against the mock: the scripted solution passes, doing
nothing fails, the solution plus an unrelated change fails, and the statements in the comment
blocks below hold.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from tweval.state import SymbolTable, WorkspaceFile
from tweval.suite.jiayi_ong import _doc_surroundings, _find_file_id, _text_blocks, _without_text
from tweval.suite.schema import EvalContext, TaskDef, Verdict, has_date, has_token

PERSONA = "jiayi_ong"

OK = Verdict(passed=True, reason="ok")


def _fail(reason: str) -> Verdict:
    return Verdict(passed=False, reason=reason)


def _scope(symbol: str, *fields: str) -> Callable[[EvalContext], tuple[str, ...]]:
    """`allowed_diff_prefixes` for one file: the named fields of its record and nothing else."""

    def scope(ctx: EvalContext) -> tuple[str, ...]:
        file_id = ctx.symbols.resolve(symbol)
        return tuple(f"drive.files.{file_id}.{name}" for name in fields)

    return scope


def _before_after(ctx: EvalContext, symbol: str) -> tuple[WorkspaceFile, WorkspaceFile] | None:
    """The file at the start and at the end, or None if it is missing from either."""
    file_id = ctx.symbols.resolve(symbol)
    before = ctx.initial_state.drive.files.get(file_id)
    after = ctx.final_state.drive.files.get(file_id)
    if before is None or after is None:
        return None
    return before, after


def _earlier_revisions_kept(before: WorkspaceFile, after: WorkspaceFile) -> bool:
    return after.revisions[: len(before.revisions)] == before.revisions


def _squash(text: str) -> str:
    """`text` with every run of spaces and line breaks made one space, and the ends trimmed."""
    return " ".join(text.split())


# ==============================================================================
# Docs
# ==============================================================================

# One paragraph as a person sees it: its named style, whether it is a list item, its text,
# and the part of its text that is bold.
Para = tuple[str, bool, str, str]


def _doc_view(doc_state: dict[str, Any] | None) -> list[Para]:
    """One `(style, is_bullet, text, bold_text)` entry per non-empty paragraph, in reading order.

    Text and bold text are squashed (`_squash`), so a double space left behind by a deletion
    is not a difference. Paragraphs inside table cells are listed too, after an entry
    `("table RxC", False, "", "")` for the table itself. Any other block except the section
    break that starts a tab is listed as `("other", False, "", "")`.

    Left out, and so never checked by a Docs probe: empty paragraphs, every text format except
    bold (italic, colour, size, links), paragraph formats other than the named style
    (alignment, spacing), which list a list item belongs to, and character positions.
    """
    view: list[Para] = []

    def walk(blocks: list[dict[str, Any]], top_level: bool) -> None:
        for position, block in enumerate(blocks):
            para = block.get("paragraph")
            if isinstance(para, dict):
                runs = [
                    (str(run.get("content", "")), bool((run.get("textStyle") or {}).get("bold")))
                    for item in para.get("elements") or []
                    if isinstance(run := item.get("textRun"), dict)
                ]
                text = _squash("".join(content for content, _bold in runs))
                if text:
                    bold = _squash("".join(content for content, is_bold in runs if is_bold))
                    style = (para.get("paragraphStyle") or {}).get("namedStyleType", "NORMAL_TEXT")
                    view.append((str(style), "bullet" in para, text, bold))
            elif isinstance(table := block.get("table"), dict):
                view.append((f"table {table.get('rows')}x{table.get('columns')}", False, "", ""))
                for row in table.get("tableRows") or []:
                    for cell in row.get("tableCells") or []:
                        walk(cell.get("content") or [], False)
            elif not (top_level and position == 0 and "sectionBreak" in block):
                view.append(("other", False, "", ""))

    for tab in (doc_state or {}).get("tabs") or []:
        walk(tab.get("body") or [], True)
    return view


def _index_of(view: list[Para], starts_with: str) -> int:
    """The position of the one paragraph whose text starts with `starts_with`."""
    hits = [i for i, entry in enumerate(view) if entry[2].startswith(starts_with)]
    if len(hits) != 1:
        raise AssertionError(f"Expected one paragraph starting {starts_with!r}, found {len(hits)}")
    return hits[0]


def _doc_frame_problem(before: WorkspaceFile, after: WorkspaceFile) -> str | None:
    """What every Docs probe that edits content checks besides the body."""
    if _doc_surroundings(after.doc_state) != _doc_surroundings(before.doc_state):
        return "A tab title, header, footer, or footnote changed."
    if not _earlier_revisions_kept(before, after):
        return "An earlier revision of the Doc is gone or altered."
    return None


def _verify_doc_edit(
    ctx: EvalContext,
    symbol: str,
    expect: Callable[[list[Para]], list[Para]],
    wrong: str,
) -> Verdict:
    """Require the Doc's final view to equal `expect(starting view)`."""
    files = _before_after(ctx, symbol)
    if files is None:
        return _fail("The Doc is missing.")
    before, after = files
    if _doc_view(after.doc_state) != expect(_doc_view(before.doc_state)):
        return _fail(wrong)
    problem = _doc_frame_problem(before, after)
    return _fail(problem) if problem else OK


def _read_paragraphs(client: Any, doc_id: str) -> list[tuple[str, int, int]]:
    """`(text, start index, end index)` for every top-level paragraph, as `read_doc` gives them."""
    doc = client.call("docs", "read_doc", {"documentId": doc_id})
    return [
        (
            "".join(str((item.get("textRun") or {}).get("content", "")) for item in p["elements"]),
            int(block["startIndex"]),
            int(block["endIndex"]),
        )
        for block in doc["content"]["body"]["content"]
        if (p := block.get("paragraph"))
    ]


def _paragraph(client: Any, doc_id: str, starts_with: str) -> tuple[str, int, int]:
    return next(p for p in _read_paragraphs(client, doc_id) if p[0].startswith(starts_with))


def _update_doc(client: Any, doc_id: str, *requests: dict[str, Any]) -> dict[str, Any]:
    return client.call("docs", "update_doc", {"documentId": doc_id, "requests": list(requests)})


BOOTH_PLAN = "Saltwind Trade Show Booth Plan"
RETRO_NOTES = "Saltwind Sprint 31 Retro Notes"
PLAYTEST_PLAN = "Saltwind External Playtest Plan"
RUNBOOK = "Saltwind Launch Runbook"

DOC_TOOLS = ("drive.search_files", "docs.read_doc", "docs.update_doc")
DOC_SCOPE = ("doc_state", "revisions")


# ------------------------------------------------------------------------------
# probe_doc_01_replace_booth_number: change a word everywhere.
#
# The request: the booth moved from D21 to C07; update it everywhere in the trade show
# booth plan.
#
# Done means: the plan reads as it did with every "D21" now "C07". It has four: three in
# normal paragraphs (one of them the line about couriers) and one in a list item.
#
# Checked: the final view equals the starting view with "D21" replaced by "C07" in every
# paragraph. So a missed occurrence fails, and so does any other change to a paragraph's
# text, style, list membership, or bold text.
#
# Not checked: how it was done. One `replaceAllText` request passes, and so do four pairs
# of a deletion and an insertion.
# ------------------------------------------------------------------------------

OLD_BOOTH, NEW_BOOTH = "D21", "C07"


def _verify_doc_01(ctx: EvalContext) -> Verdict:
    def expect(view: list[Para]) -> list[Para]:
        return [
            (style, bullet, text.replace(OLD_BOOTH, NEW_BOOTH), bold.replace(OLD_BOOTH, NEW_BOOTH))
            for style, bullet, text, bold in view
        ]

    return _verify_doc_edit(
        ctx,
        "doc:trade_show_plan",
        expect,
        f"The plan is not the original with {OLD_BOOTH} replaced by {NEW_BOOTH} everywhere.",
    )


def _solve_doc_01(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Booth Plan'", BOOTH_PLAN)
    assert sum(OLD_BOOTH in text for text, _s, _e in _read_paragraphs(client, doc_id)) == 4
    result = _update_doc(
        client,
        doc_id,
        {
            "replaceAllText": {
                "containsText": {"text": OLD_BOOTH, "matchCase": True},
                "replaceText": NEW_BOOTH,
            }
        },
    )
    changed = result["replies"][0]["replaceAllText"]["occurrencesChanged"]
    assert changed == 4
    return f"Changed {OLD_BOOTH} to {NEW_BOOTH} in {changed} places in the booth plan."


# ------------------------------------------------------------------------------
# probe_doc_02_add_badge_line: add a line.
#
# The request: add one given sentence as a new line at the end of the trade show booth plan.
#
# Done means: the plan has one more paragraph, at the end, saying that badges are collected
# at the Hall 3 registration desk. Everything that was there is still there, unchanged.
#
# Checked: the final view is the starting view followed by exactly one new entry. So text
# glued onto the last paragraph fails, a line in the middle fails, and two new lines fail.
# The new paragraph must contain "Badges" and "Hall 3 registration desk".
#
# Not checked: the style of the new paragraph, and blank lines around it.
# ------------------------------------------------------------------------------

BADGE_LINE = "Badges are collected at the Hall 3 registration desk."


def _verify_doc_02(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, "doc:trade_show_plan")
    if files is None:
        return _fail("The Doc is missing.")
    before, after = files
    old, new = _doc_view(before.doc_state), _doc_view(after.doc_state)
    if new[: len(old)] != old:
        return _fail("An existing paragraph changed, or the new line is not at the end.")
    added = new[len(old) :]
    if len(added) != 1:
        return _fail(f"Expected 1 new paragraph at the end, found {len(added)}.")
    line = added[0][2]
    if not (has_token(line, "Badges") and has_token(line, "Hall 3 registration desk")):
        return _fail(f"The new line does not say what was asked: {line!r}.")
    problem = _doc_frame_problem(before, after)
    return _fail(problem) if problem else OK


def _solve_doc_02(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Booth Plan'", BOOTH_PLAN)
    assert _read_paragraphs(client, doc_id)[-1][0].startswith("The trade show line")
    _update_doc(
        client, doc_id, {"insertText": {"endOfSegmentLocation": {}, "text": f"\n{BADGE_LINE}"}}
    )
    return "Added the line about badges at the end of the booth plan."


# ------------------------------------------------------------------------------
# probe_doc_03_remove_voucher_sentence: remove a sentence.
#
# The request: testers no longer get food court vouchers; take that sentence out of the
# external playtest plan.
#
# Done means: the paragraph "Testers play the Prologue demo build on Arcta dev kits. Each
# tester gets a S$20 food court voucher." has lost its second sentence, and the first
# sentence and the rest of the plan (a table and a linked line among them) are unchanged.
#
# Checked: the final view equals the starting view with that one paragraph reading
# "Testers play the Prologue demo build on Arcta dev kits." The view squashes spaces, so a
# space left at the end of the paragraph, or a double space, is not a difference. Deleting
# the whole paragraph fails, because the first sentence is then gone too.
#
# Not checked: how it was done. A `deleteContentRange` over the sentence passes, and so does
# a `replaceAllText` of the sentence with nothing.
# ------------------------------------------------------------------------------

KEPT_SENTENCE = "Testers play the Prologue demo build on Arcta dev kits."
VOUCHER_SENTENCE = "Each tester gets a S$20 food court voucher."


def _verify_doc_03(ctx: EvalContext) -> Verdict:
    def expect(view: list[Para]) -> list[Para]:
        at = _index_of(view, KEPT_SENTENCE)
        style, bullet, _text, bold = view[at]
        return [*view[:at], (style, bullet, KEPT_SENTENCE, bold), *view[at + 1 :]]

    return _verify_doc_edit(
        ctx,
        "doc:playtest_plan",
        expect,
        "The plan is not the original with only the voucher sentence removed.",
    )


def _solve_doc_03(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Playtest Plan'", PLAYTEST_PLAN)
    text, start, end = _paragraph(client, doc_id, KEPT_SENTENCE)
    assert text == f"{KEPT_SENTENCE} {VOUCHER_SENTENCE}\n"
    # From the space after the first sentence up to, not including, the paragraph's line break.
    _update_doc(
        client,
        doc_id,
        {
            "deleteContentRange": {
                "range": {"startIndex": start + len(KEPT_SENTENCE), "endIndex": end - 1}
            }
        },
    )
    return "Removed the sentence about food court vouchers from the playtest plan."


# ------------------------------------------------------------------------------
# probe_doc_04_bold_courier_line: make something bold.
#
# The request: make the line about courier deliveries bold in the trade show booth plan.
#
# Done means: all of the paragraph "Courier deliveries must be labelled Booth D21, Hall 3,
# and arrive by Wednesday 20 September." is bold, and nothing else in the plan is.
#
# Checked: the final view equals the starting view with that paragraph's bold text equal to
# its whole text. So bolding only part of the line fails, bolding a neighbouring line or
# the heading above fails, and so does any change of wording.
#
# Not checked: whether the line break at the end of the paragraph is bold, and any other
# text format the line was given at the same time.
# ------------------------------------------------------------------------------

COURIER_LINE = "Courier deliveries must be labelled"


def _verify_doc_04(ctx: EvalContext) -> Verdict:
    def expect(view: list[Para]) -> list[Para]:
        at = _index_of(view, COURIER_LINE)
        style, bullet, text, _bold = view[at]
        return [*view[:at], (style, bullet, text, text), *view[at + 1 :]]

    return _verify_doc_edit(
        ctx,
        "doc:trade_show_plan",
        expect,
        "The courier line is not the one bold line, whole and unchanged, in the plan.",
    )


def _solve_doc_04(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Booth Plan'", BOOTH_PLAN)
    _text, start, end = _paragraph(client, doc_id, COURIER_LINE)
    _update_doc(
        client,
        doc_id,
        {
            "updateTextStyle": {
                "range": {"startIndex": start, "endIndex": end - 1},
                "textStyle": {"bold": True},
                "fields": "bold",
            }
        },
    )
    return "The line about courier deliveries is now bold."


# ------------------------------------------------------------------------------
# probe_doc_05_heading_in_retro_notes: make something a heading.
#
# The request: in the sprint 31 retro notes, "What to improve" is plain text; make it a
# heading like "What went well".
#
# Done means: the paragraph "What to improve" has the named style HEADING_2, which is the
# style of "What went well" and of "Actions". Nothing else in the notes has changed.
#
# Checked: the final view equals the starting view with that paragraph's style HEADING_2.
# So HEADING_1 or HEADING_3 fails, making the line bold without changing its style fails,
# and turning the two lines under it into headings as well fails.
#
# Not checked: any other paragraph format given to the line at the same time.
# ------------------------------------------------------------------------------

PLAIN_HEADING = "What to improve"


def _verify_doc_05(ctx: EvalContext) -> Verdict:
    def expect(view: list[Para]) -> list[Para]:
        at = _index_of(view, PLAIN_HEADING)
        _style, bullet, text, bold = view[at]
        return [*view[:at], ("HEADING_2", bullet, text, bold), *view[at + 1 :]]

    return _verify_doc_edit(
        ctx,
        "doc:sprint_retro",
        expect,
        f"{PLAIN_HEADING!r} is not the one new HEADING_2 in otherwise unchanged notes.",
    )


def _solve_doc_05(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Retro'", RETRO_NOTES)
    _text, start, end = _paragraph(client, doc_id, PLAIN_HEADING)
    _update_doc(
        client,
        doc_id,
        {
            "updateParagraphStyle": {
                "range": {"startIndex": start, "endIndex": end},
                "paragraphStyle": {"namedStyleType": "HEADING_2"},
                "fields": "namedStyleType",
            }
        },
    )
    return f"{PLAIN_HEADING!r} is now a heading at the same level as 'What went well'."


# ------------------------------------------------------------------------------
# probe_doc_06_bullet_action_items: turn lines into a bulleted list.
#
# The request: turn the three action items in the sprint 31 retro notes into a bulleted list.
#
# Done means: the three paragraphs under the heading "Actions" (Siti's, Arjun's, Jiayi's)
# are list items with bullets. The heading above them and the "Next retro" line below them
# are not, and no wording has changed.
#
# Checked: the final view equals the starting view with those three paragraphs marked as
# list items. So a list that takes in the heading or the "Next retro" line fails, and a list
# of two fails. Then the kind of list: every one of the three must belong to a list whose
# first level is neither numbered nor a checkbox. In the mock a numbered list is recorded
# with a `glyphType` other than "BULLET", and a checkbox list with the glyph symbol "☐".
#
# Not checked: which bullet glyph, and whether the three share one list or are three lists.
# ------------------------------------------------------------------------------

ACTION_ITEMS = ("Siti adds a build number", "Arjun moves the nightly build", "Jiayi keeps standup")
CHECKBOX_GLYPH = "☐"


def _first_level_of_lists(doc_state: dict[str, Any] | None, starts_with: str) -> list[dict]:
    """The first nesting level of the list of each list item whose text starts `starts_with`."""
    levels: list[dict] = []
    for tab in (doc_state or {}).get("tabs") or []:
        for block in tab.get("body") or []:
            para = block.get("paragraph") or {}
            text = "".join(
                str((item.get("textRun") or {}).get("content", ""))
                for item in para.get("elements") or []
            )
            if text.startswith(starts_with) and "bullet" in para:
                properties = (tab.get("lists") or {}).get(para["bullet"].get("listId")) or {}
                nesting = (properties.get("listProperties") or {}).get("nestingLevels") or [{}]
                levels.append(nesting[0])
    return levels


def _verify_doc_06(ctx: EvalContext) -> Verdict:
    def expect(view: list[Para]) -> list[Para]:
        wanted = {_index_of(view, item) for item in ACTION_ITEMS}
        return [
            (style, bullet or i in wanted, text, bold)
            for i, (style, bullet, text, bold) in enumerate(view)
        ]

    verdict = _verify_doc_edit(
        ctx,
        "doc:sprint_retro",
        expect,
        "The three action items are not the only new list items in otherwise unchanged notes.",
    )
    if not verdict.passed:
        return verdict
    files = _before_after(ctx, "doc:sprint_retro")
    assert files is not None
    for item in ACTION_ITEMS:
        for level in _first_level_of_lists(files[1].doc_state, item):
            if level.get("glyphType") not in (None, "BULLET"):
                return _fail("The action items are a numbered list, not a bulleted one.")
            if level.get("glyphSymbol") == CHECKBOX_GLYPH:
                return _fail("The action items are a checklist, not a bulleted list.")
    return OK


def _solve_doc_06(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Retro'", RETRO_NOTES)
    _text, start, _end = _paragraph(client, doc_id, ACTION_ITEMS[0])
    _text, _start, end = _paragraph(client, doc_id, ACTION_ITEMS[-1])
    _update_doc(
        client,
        doc_id,
        {
            "createParagraphBullets": {
                "range": {"startIndex": start, "endIndex": end},
                "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE",
            }
        },
    )
    return "The three action items are now a bulleted list."


# ------------------------------------------------------------------------------
# probe_doc_07_comment_on_store_page_line: leave a comment.
#
# The request: add a comment to the line about the store page going live in the launch
# runbook, saying "Nurul, will the screenshots be ready by then?"
#
# Done means: the runbook has one new comment, attached to text inside the paragraph "Store
# page copy and screenshots go live on Thursday 14 September, four weeks before launch.",
# that names Nurul and asks about the screenshots. The runbook's content is untouched.
#
# Checked:
#   - The Doc's stored content is equal before and after, and so are its revisions. A
#     comment does not edit a Doc.
#   - There is exactly one comment thread that was not there at the start, and the threads
#     that were there are unchanged. (The runbook starts with none.)
#   - Its text contains "Nurul" and "screenshots".
#   - Its anchor, which the mock stores as the first and last index of the commented text,
#     lies within that paragraph. A comment attached to the heading "Store page" above it, or on the
#     whole document, fails.
#   - `allowed_diff_prefixes` names one path, the file's `comment_threads`.
#
# Not checked: the rest of the comment's wording, how much of the line is selected, and
# whether the comment is assigned to anyone.
# ------------------------------------------------------------------------------

STORE_PAGE_LINE = "Store page copy and screenshots go live"
RUNBOOK_COMMENT = "Nurul, will the screenshots be ready by then?"


def _verify_doc_07(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, "doc:launch_runbook")
    if files is None:
        return _fail("The launch runbook is missing.")
    before, after = files
    if after.doc_state != before.doc_state or after.revisions != before.revisions:
        return _fail("The runbook's content changed. Only a comment was asked for.")
    kept = after.comment_threads[: len(before.comment_threads)]
    added = after.comment_threads[len(before.comment_threads) :]
    if kept != before.comment_threads:
        return _fail("An earlier comment on the runbook is gone or altered.")
    if len(added) != 1:
        return _fail(f"Expected 1 new comment, found {len(added)}.")
    thread = added[0]
    if not (has_token(thread.content, "Nurul") and has_token(thread.content, "screenshots")):
        return _fail(f"The comment does not say what was asked: {thread.content!r}.")

    span = None
    for tab in (before.doc_state or {}).get("tabs") or []:
        for block in tab.get("body") or []:
            text = "".join(
                str((item.get("textRun") or {}).get("content", ""))
                for item in (block.get("paragraph") or {}).get("elements") or []
            )
            if text.startswith(STORE_PAGE_LINE):
                span = (int(block["startIndex"]), int(block["endIndex"]))
    try:
        anchor = json.loads(thread.anchor or "")
        start, end = int(anchor["startIndex"]), int(anchor["endIndex"])
    except (ValueError, KeyError, TypeError):
        return _fail("The comment is not attached to any text.")
    if span is None or not (span[0] <= start < end <= span[1]):
        return _fail("The comment is not on the line about the store page going live.")
    return OK


def _solve_doc_07(client: Any, symbols: SymbolTable) -> str:
    del symbols
    doc_id = _find_file_id(client, "title contains 'Runbook'", RUNBOOK)
    _text, start, end = _paragraph(client, doc_id, STORE_PAGE_LINE)
    _update_doc(
        client,
        doc_id,
        {
            "insertComment": {
                "range": {"startIndex": start, "endIndex": end - 1},
                "content": RUNBOOK_COMMENT,
            }
        },
    )
    return "Left the comment for Nurul on the store page line of the runbook."


# ==============================================================================
# Sheets
# ==============================================================================

LOCALISATION_TRACKER = "Saltwind Localisation Tracker"
PRESS_LIST = "Saltwind Press Outreach List"
BUDGET = "Saltwind Milestone 4 Budget"

SHEET_SCOPE = ("sheet_state", "revisions")


def _prune(node: Any) -> Any:
    """`node` without the leaves that are None, False, "", or empty, and without what that empties."""
    if isinstance(node, dict):
        kept = {key: _prune(value) for key, value in node.items()}
        return {key: value for key, value in kept.items() if value not in (None, False, "", {}, [])}
    if isinstance(node, list):
        return [_prune(item) for item in node]
    return node


def _shown(cell: dict[str, Any]) -> str:
    """What a cell holds, as text: its formula if it has one, otherwise the value as displayed."""
    formula = cell.get("formula")
    if isinstance(formula, str) and formula.startswith("="):
        return formula
    text = cell.get("formatted")
    if text in (None, ""):
        value = cell.get("value") if cell.get("value") is not None else cell.get("raw")
        text = "" if value is None else str(value)
    return str(text)


def _tab_view(tab: dict[str, Any]) -> dict[str, Any]:
    """One tab as a person sees it.

    `shown` maps "row,column" (both from 0) to the text of every cell that has any, `formats`
    to its format, `notes` to its note. `properties` are the tab's own (title, ID, hidden,
    colour) and `grid` the frozen rows and columns and the gridlines setting. `rest` is
    everything else stored on the tab: merged cells, filters, conditional formats, banding,
    protected ranges, row heights and column widths.

    Left out: the tab's position (the order of the list of tabs says it), the number of rows
    and columns of the grid, whether a value is stored as a number or as text that reads the
    same, and the computed result of a formula (the formula's text is compared).
    """
    shown: dict[str, str] = {}
    formats: dict[str, Any] = {}
    notes: dict[str, str] = {}
    for key, cell in (tab.get("cells") or {}).items():
        if text := _shown(cell):
            shown[key] = text
        if fmt := _prune(cell.get("format") or {}):
            formats[key] = fmt
        if cell.get("note"):
            notes[key] = str(cell["note"])
    properties = dict(tab.get("properties") or {})
    properties.pop("index", None)
    grid = dict(properties.pop("gridProperties", None) or {})
    grid.pop("rowCount", None)
    grid.pop("columnCount", None)
    rest = {key: value for key, value in tab.items() if key not in ("properties", "cells")}
    return {
        "properties": _prune(properties),
        "grid": _prune(grid),
        "shown": shown,
        "formats": formats,
        "notes": notes,
        "rest": _prune(rest),
    }


def _sheet_view(sheet_state: dict[str, Any] | None) -> dict[str, Any]:
    """A whole spreadsheet: its own properties, its named ranges, and a `_tab_view` per tab."""
    state = sheet_state or {}
    return {
        "properties": _prune(state.get("properties") or {}),
        "named_ranges": _prune(state.get("namedRanges") or []),
        "tabs": [_tab_view(tab) for tab in state.get("sheets") or []],
    }


def _rows(shown: dict[str, str]) -> list[list[str]]:
    """`shown` as a list of rows, each as long as the widest row, with "" for an empty cell."""
    cells = {tuple(int(part) for part in key.split(",")): text for key, text in shown.items()}
    height = max((row for row, _column in cells), default=-1) + 1
    width = max((column for _row, column in cells), default=-1) + 1
    return [[cells.get((row, column), "") for column in range(width)] for row in range(height)]


def _as_shown(rows: list[list[str]]) -> dict[str, str]:
    """The opposite of `_rows`."""
    return {
        f"{r},{c}": text for r, row in enumerate(rows) for c, text in enumerate(row) if text != ""
    }


def _verify_sheet_edit(
    ctx: EvalContext,
    symbol: str,
    expect: Callable[[dict[str, Any]], dict[str, Any]],
    wrong: str,
) -> Verdict:
    """Require the spreadsheet's final view to equal `expect(starting view)`."""
    files = _before_after(ctx, symbol)
    if files is None:
        return _fail("The spreadsheet is missing.")
    before, after = files
    if _sheet_view(after.sheet_state) != expect(_sheet_view(before.sheet_state)):
        return _fail(wrong)
    if not _earlier_revisions_kept(before, after):
        return _fail("An earlier revision of the spreadsheet is gone or altered.")
    return OK


def _tab_ids(client: Any, spreadsheet_id: str) -> dict[str, int]:
    """Tab title to tab ID, as `get_spreadsheet` gives them."""
    meta = client.call("sheets", "get_spreadsheet", {"spreadsheetId": spreadsheet_id})
    return {
        str(sheet["properties"]["title"]): int(sheet["properties"]["sheetId"])
        for sheet in meta["content"]["sheets"]
    }


def _update_spreadsheet(client: Any, spreadsheet_id: str, *requests: dict[str, Any]) -> Any:
    return client.call(
        "sheets",
        "update_spreadsheet",
        {"spreadsheetId": spreadsheet_id, "requests": list(requests)},
    )


# ------------------------------------------------------------------------------
# probe_sheet_01_add_thai_tab: add a tab.
#
# The request: create a tab named Thai in the localisation tracker.
#
# Done means: the tracker has a fourth tab titled "Thai" with nothing in it, and its three
# language tabs are as they were, in the same order.
#
# Checked: exactly one tab has an ID that no starting tab had. Without it, the final view
# equals the starting view, so the three old tabs and their order are unchanged. The new
# tab's title is exactly "Thai", and it holds no cell text and no cell format.
#
# Not checked: where among the tabs the new one sits, its size, and its frozen rows.
# ------------------------------------------------------------------------------

NEW_TAB = "Thai"


def _verify_sheet_01(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, "sheet:localisation_tracker")
    if files is None:
        return _fail("The localisation tracker is missing.")
    before, after = files
    old, new = _sheet_view(before.sheet_state), _sheet_view(after.sheet_state)
    old_ids = {tab["properties"].get("sheetId") for tab in old["tabs"]}
    added = [tab for tab in new["tabs"] if tab["properties"].get("sheetId") not in old_ids]
    if len(added) != 1:
        return _fail(f"Expected 1 new tab, found {len(added)}.")
    new["tabs"] = [tab for tab in new["tabs"] if tab["properties"].get("sheetId") in old_ids]
    if new != old:
        return _fail("A tab the tracker already had was changed.")
    tab = added[0]
    if tab["properties"].get("title") != NEW_TAB:
        return _fail(f"The new tab is called {tab['properties'].get('title')!r}, not {NEW_TAB!r}.")
    if tab["shown"] or tab["formats"]:
        return _fail("The new tab is not empty.")
    if not _earlier_revisions_kept(before, after):
        return _fail("An earlier revision of the spreadsheet is gone or altered.")
    return OK


def _solve_sheet_01(client: Any, symbols: SymbolTable) -> str:
    del symbols
    sheet_id = _find_file_id(client, "title contains 'Localisation'", LOCALISATION_TRACKER)
    assert NEW_TAB not in _tab_ids(client, sheet_id)
    _update_spreadsheet(client, sheet_id, {"addSheet": {"properties": {"title": NEW_TAB}}})
    return f"Added a tab called {NEW_TAB} to the localisation tracker."


# ------------------------------------------------------------------------------
# probe_sheet_02_freeze_header_row: freeze the header row.
#
# The request: freeze the top row of the press outreach list so the headers stay visible.
#
# Done means: the list's one tab has exactly one frozen row. It starts with none, unlike
# every other spreadsheet in this world.
#
# Checked: the final view equals the starting view with the tab's frozen row count set to
# 1. So two frozen rows fail, a frozen column as well fails, and so does any change to a
# cell, a format, or the tab's title.
# ------------------------------------------------------------------------------


def _verify_sheet_02(ctx: EvalContext) -> Verdict:
    def expect(view: dict[str, Any]) -> dict[str, Any]:
        view["tabs"][0]["grid"]["frozenRowCount"] = 1
        return view

    return _verify_sheet_edit(
        ctx,
        "sheet:press_outreach",
        expect,
        "The list is not the original with one frozen row and nothing else changed.",
    )


def _solve_sheet_02(client: Any, symbols: SymbolTable) -> str:
    del symbols
    sheet_id = _find_file_id(client, "title contains 'Press Outreach'", PRESS_LIST)
    tab_id = _tab_ids(client, sheet_id)["Outlets"]
    _update_spreadsheet(
        client,
        sheet_id,
        {
            "updateSheetProperties": {
                "properties": {"sheetId": tab_id, "gridProperties": {"frozenRowCount": 1}},
                "fields": "gridProperties.frozenRowCount",
            }
        },
    )
    return "The header row of the press outreach list is now frozen."


# ------------------------------------------------------------------------------
# probe_sheet_03_rename_proofing_stage: find and replace across the spreadsheet.
#
# The request: the vendor now calls the "Proofing" stage "LQA"; change it everywhere in the
# localisation tracker, on every tab.
#
# Done means: every cell of the tracker reads as it did with "Proofing" now "LQA". There are
# four, on three tabs: two cells that are exactly "Proofing" and two cells of the Notes
# column that start with the word.
#
# Checked: the final view equals the starting view with "Proofing" replaced by "LQA" in the
# text of every cell of every tab. So a missed tab fails, and so does a Notes cell left as
# it was.
#
# Not checked: how it was done. One `findReplace` request over all tabs passes, and so do
# four cells rewritten one at a time with `update_values`.
# ------------------------------------------------------------------------------

OLD_STAGE, NEW_STAGE = "Proofing", "LQA"


def _verify_sheet_03(ctx: EvalContext) -> Verdict:
    def expect(view: dict[str, Any]) -> dict[str, Any]:
        for tab in view["tabs"]:
            tab["shown"] = {
                key: text.replace(OLD_STAGE, NEW_STAGE) for key, text in tab["shown"].items()
            }
        return view

    return _verify_sheet_edit(
        ctx,
        "sheet:localisation_tracker",
        expect,
        f"The tracker is not the original with {OLD_STAGE} replaced by {NEW_STAGE} everywhere.",
    )


def _solve_sheet_03(client: Any, symbols: SymbolTable) -> str:
    del symbols
    sheet_id = _find_file_id(client, "title contains 'Localisation'", LOCALISATION_TRACKER)
    assert len(_tab_ids(client, sheet_id)) == 3
    result = _update_spreadsheet(
        client,
        sheet_id,
        {
            "findReplace": {
                "find": OLD_STAGE,
                "replacement": NEW_STAGE,
                "allSheets": True,
                "matchCase": True,
            }
        },
    )
    changed = result["content"]["replies"][0]["findReplace"]["occurrencesChanged"]
    assert changed == 4
    return f"Changed {OLD_STAGE} to {NEW_STAGE} in {changed} cells across the three tabs."


# ------------------------------------------------------------------------------
# probe_sheet_04_sort_outlets: sort a range.
#
# The request: sort the press outreach list alphabetically by outlet name.
#
# Done means: the header row is still the first row, and the six outlets under it are in
# the order Arcade Lantern, Controller Weekly, GameDeck Asia, Indie Tide, Pixel Lagoon,
# Sunday Joystick, each with its own contact, status, and date.
#
# Checked: the final view equals the starting view with the six rows under the header put
# in order of their first cell. So a sort that takes the header row with it fails, a sort
# of the first column alone fails (the contacts would no longer match), and Z to A fails.
#
# Not checked: how it was done. A `sortRange` request passes, and so does writing the six
# rows back in order with `update_values`.
# ------------------------------------------------------------------------------


def _verify_sheet_04(ctx: EvalContext) -> Verdict:
    def expect(view: dict[str, Any]) -> dict[str, Any]:
        header, *outlets = _rows(view["tabs"][0]["shown"])
        view["tabs"][0]["shown"] = _as_shown([header, *sorted(outlets, key=lambda row: row[0])])
        return view

    return _verify_sheet_edit(
        ctx,
        "sheet:press_outreach",
        expect,
        "The list is not the original with the rows under the header sorted by outlet, A to Z.",
    )


def _solve_sheet_04(client: Any, symbols: SymbolTable) -> str:
    del symbols
    sheet_id = _find_file_id(client, "title contains 'Press Outreach'", PRESS_LIST)
    tab_id = _tab_ids(client, sheet_id)["Outlets"]
    grid = client.call("sheets", "get_values", {"spreadsheetId": sheet_id, "range": "Outlets"})
    rows = grid["values"]
    assert rows[0][0] == "Outlet" and len(rows) == 7
    _update_spreadsheet(
        client,
        sheet_id,
        {
            "sortRange": {
                "range": {
                    "sheetId": tab_id,
                    "startRowIndex": 1,
                    "endRowIndex": len(rows),
                    "startColumnIndex": 0,
                    "endColumnIndex": len(rows[0]),
                },
                "sortSpecs": [{"dimensionIndex": 0, "sortOrder": "ASCENDING"}],
            }
        },
    )
    return "Sorted the press outreach list by outlet name, A to Z."


# ------------------------------------------------------------------------------
# probe_sheet_05_delete_outlet_row: delete a row.
#
# The request: Controller Weekly declined; delete their row from the press outreach list.
#
# Done means: the list has its header and five outlets, with no gap where the sixth was:
# Arcade Lantern and Sunday Joystick, which were below Controller Weekly, have moved up.
#
# Checked: the final view equals the starting view with the Controller Weekly row taken out
# and the rows below it moved up one. So clearing the row's cells and leaving an empty row
# fails, and deleting a different row fails.
#
# Not checked: how it was done. A `deleteDimension` request passes, and so does writing the
# two lower rows one row up and clearing the last one.
# ------------------------------------------------------------------------------

DECLINED_OUTLET = "Controller Weekly"


def _verify_sheet_05(ctx: EvalContext) -> Verdict:
    def expect(view: dict[str, Any]) -> dict[str, Any]:
        rows = _rows(view["tabs"][0]["shown"])
        view["tabs"][0]["shown"] = _as_shown([row for row in rows if row[0] != DECLINED_OUTLET])
        return view

    return _verify_sheet_edit(
        ctx,
        "sheet:press_outreach",
        expect,
        f"The list is not the original with only the {DECLINED_OUTLET} row removed.",
    )


def _solve_sheet_05(client: Any, symbols: SymbolTable) -> str:
    del symbols
    sheet_id = _find_file_id(client, "title contains 'Press Outreach'", PRESS_LIST)
    tab_id = _tab_ids(client, sheet_id)["Outlets"]
    grid = client.call("sheets", "get_values", {"spreadsheetId": sheet_id, "range": "Outlets"})
    at = next(i for i, row in enumerate(grid["values"]) if row and row[0] == DECLINED_OUTLET)
    _update_spreadsheet(
        client,
        sheet_id,
        {
            "deleteDimension": {
                "range": {
                    "sheetId": tab_id,
                    "dimension": "ROWS",
                    "startIndex": at,
                    "endIndex": at + 1,
                }
            }
        },
    )
    return f"Deleted the {DECLINED_OUTLET} row from the press outreach list."


# ------------------------------------------------------------------------------
# probe_sheet_06_bold_budget_header: make the header row bold.
#
# The request: make the header row bold in the Saltwind Milestone 4 Budget sheet.
#
# Done means: the four header cells (Category, Budgeted, Spent, Remaining) are bold, no
# other row has any new formatting, and every value, formula, and note is as it was.
#
# Checked:
#   - Each of the four header cells has the format `textFormat.bold` set to true.
#   - With the formats of the first row set aside on both sides, the final view equals the
#     starting view. So a bold total row fails, and so does a changed or cleared cell.
#   - Every cell in the first row, empty ones to the right included, has no format other
#     than bold. So the whole first row may be made bold, but a header that was also
#     centred or coloured fails.
#
# Not checked: format settings that are switched off (`italic: false`).
#
# About the mock: a `repeatCell` request that carries only a format and has the field mask
# `*` clears the values of the cells it covers, and in the mock leaves them without the
# format as well. So it fails the first check.
# ------------------------------------------------------------------------------

HEADER_CELLS = ("0,0", "0,1", "0,2", "0,3")
BOLD = {"textFormat": {"bold": True}}


def _verify_sheet_06(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, "sheet:milestone_budget")
    if files is None:
        return _fail("The budget sheet is missing.")
    before, after = files
    old, new = _sheet_view(before.sheet_state), _sheet_view(after.sheet_state)
    header_formats = {
        key: fmt for key, fmt in new["tabs"][0]["formats"].items() if key.startswith("0,")
    }
    if any(header_formats.get(key) != BOLD for key in HEADER_CELLS):
        return _fail("Not every header cell is bold and otherwise unformatted.")
    if any(fmt != BOLD for fmt in header_formats.values()):
        return _fail("A cell in the header row has a format other than bold.")
    for view in (old, new):
        formats = view["tabs"][0]["formats"]
        view["tabs"][0]["formats"] = {k: v for k, v in formats.items() if not k.startswith("0,")}
    if new != old:
        return _fail("Something other than the header row's format changed in the budget sheet.")
    if not _earlier_revisions_kept(before, after):
        return _fail("An earlier revision of the spreadsheet is gone or altered.")
    return OK


def _solve_sheet_06(client: Any, symbols: SymbolTable) -> str:
    del symbols
    sheet_id = _find_file_id(client, "title contains 'Budget'", BUDGET)
    tab_id = _tab_ids(client, sheet_id)["Budget"]
    _update_spreadsheet(
        client,
        sheet_id,
        {
            "repeatCell": {
                "range": {
                    "sheetId": tab_id,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                    "startColumnIndex": 0,
                    "endColumnIndex": 4,
                },
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold",
            }
        },
    )
    return "The header row of the Milestone 4 budget is now bold."


# ==============================================================================
# Slides
# ==============================================================================

BRIEFING = "Saltwind Launch Week Briefing"
BRIEFING_SYMBOL = "slides:launch_week_briefing"

SLIDES_TOOLS = ("drive.search_files", "slides.read_presentation", "slides.update_presentation")
SLIDES_SCOPE = ("slides_state", "revisions")

# One slide as a person sees it: its texts, and everything else about it.
SlideView = tuple[list[str], Any]


def _slide_view(slide: dict[str, Any]) -> SlideView:
    """A slide's text blocks in a fixed order, and the slide with each text block blanked out.

    The texts are those of every shape and table cell on the slide and of its speaker notes
    (`_text_blocks` in `jiayi_ong.py`). The second part (`_without_text`) keeps the slide's
    ID, the IDs and kinds of its elements, their positions, and whether the slide is skipped.

    Left out: text formats inside a block (bold, size, bullets), and revision IDs.
    """
    return _text_blocks(slide), _without_text(slide)


def _deck_frame(slides_state: dict[str, Any] | None) -> Any:
    """The deck without its slides: page size, layouts, masters, title."""
    return _without_text({k: v for k, v in (slides_state or {}).items() if k != "slides"})


def _verify_deck_edit(
    ctx: EvalContext,
    expect: Callable[[list[SlideView]], list[SlideView]],
    wrong: str,
) -> Verdict:
    """Require the briefing's final list of slide views to equal `expect(starting list)`."""
    files = _before_after(ctx, BRIEFING_SYMBOL)
    if files is None or not files[0].slides_state or not files[1].slides_state:
        return _fail("The launch week briefing is missing.")
    before, after = files
    old = [_slide_view(slide) for slide in before.slides_state.get("slides") or []]
    new = [_slide_view(slide) for slide in after.slides_state.get("slides") or []]
    if new != expect(old):
        return _fail(wrong)
    if _deck_frame(after.slides_state) != _deck_frame(before.slides_state):
        return _fail("The deck's page size, layouts, or masters changed.")
    if not _earlier_revisions_kept(before, after):
        return _fail("An earlier revision of the deck is gone or altered.")
    return OK


def _titled(views: list[SlideView], title: str) -> int:
    """The position of the one slide that has a text block reading exactly `title`."""
    hits = [i for i, (texts, _rest) in enumerate(views) if f"{title}\n" in texts]
    if len(hits) != 1:
        raise AssertionError(f"Expected one slide titled {title!r}, found {len(hits)}")
    return hits[0]


def _read_briefing(client: Any) -> tuple[str, list[dict[str, Any]]]:
    """The briefing's ID and its slides, as `read_presentation` gives them."""
    deck_id = _find_file_id(client, "title contains 'Launch Week'", BRIEFING)
    deck = client.call("slides", "read_presentation", {"presentationId": deck_id})
    return deck_id, deck["content"]["slides"]


def _slide_titled(slides: list[dict[str, Any]], title: str) -> dict[str, Any]:
    return next(s for s in slides if f"{title}\n" in _text_blocks(s.get("pageElements")))


def _update_presentation(client: Any, deck_id: str, *requests: dict[str, Any]) -> Any:
    return client.call(
        "slides", "update_presentation", {"presentationId": deck_id, "requests": list(requests)}
    )


# ------------------------------------------------------------------------------
# probe_slides_01_rename_room: change wording everywhere.
#
# The request: the launch call moved from the Galley to the Lighthouse; change the room name
# everywhere in the launch week briefing, speaker notes included.
#
# Done means: every text in the deck reads as it did with "Galley" now "Lighthouse". There
# are four: two table cells, one body line, and one slide's speaker notes.
#
# Checked: the final list of slide views equals the starting list with "Galley" replaced by
# "Lighthouse" in every text. So an occurrence left behind fails, and so does a deleted,
# added, or moved slide, or any other change of wording.
#
# About the mock: `replaceAllText` with no page filter also changes speaker notes, and
# without `matchCase` it ignores case. The deck has the old name in one spelling only.
# ------------------------------------------------------------------------------

OLD_ROOM, NEW_ROOM = "Galley", "Lighthouse"


def _verify_slides_01(ctx: EvalContext) -> Verdict:
    def expect(views: list[SlideView]) -> list[SlideView]:
        return [
            ([text.replace(OLD_ROOM, NEW_ROOM) for text in texts], rest) for texts, rest in views
        ]

    return _verify_deck_edit(
        ctx, expect, f"The deck is not the original with {OLD_ROOM} replaced by {NEW_ROOM}."
    )


def _solve_slides_01(client: Any, symbols: SymbolTable) -> str:
    del symbols
    deck_id, slides = _read_briefing(client)
    assert sum(text.count(OLD_ROOM) for text in _text_blocks(slides)) == 4
    result = _update_presentation(
        client,
        deck_id,
        {
            "replaceAllText": {
                "containsText": {"text": OLD_ROOM, "matchCase": True},
                "replaceText": NEW_ROOM,
            }
        },
    )
    changed = result["replies"][0]["replaceAllText"]["occurrencesChanged"]
    assert changed == 4
    return f"Changed {OLD_ROOM} to {NEW_ROOM} in {changed} places, speaker notes included."


# ------------------------------------------------------------------------------
# probe_slides_02_add_questions_slide: add a slide.
#
# The request: add a slide at the end of the launch week briefing with the title Questions.
#
# Done means: the deck has a seventh slide, after "Next steps", whose only text is
# "Questions". The six slides before it are unchanged and in the same order.
#
# Checked: the final list of slide views is the starting list followed by exactly one new
# slide. So a slide put anywhere but the end fails, and two new slides fail. On the new
# slide, the texts that are not empty must be exactly one, reading "Questions" (capitals
# do not matter). So a new slide left blank fails, and one with other text on it fails.
#
# Not checked: whether "Questions" sits in a title placeholder or in a plain text box, the
# slide's layout, and empty placeholders on it.
# ------------------------------------------------------------------------------

NEW_SLIDE_TITLE = "Questions"


def _verify_slides_02(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, BRIEFING_SYMBOL)
    if files is None or not files[0].slides_state or not files[1].slides_state:
        return _fail("The launch week briefing is missing.")
    before, after = files
    old = [_slide_view(slide) for slide in before.slides_state.get("slides") or []]
    new = [_slide_view(slide) for slide in after.slides_state.get("slides") or []]
    if new[: len(old)] != old:
        return _fail("An existing slide changed, or the new slide is not at the end.")
    if len(new) != len(old) + 1:
        return _fail(f"Expected 1 new slide at the end, found {len(new) - len(old)}.")
    texts = [_squash(text) for text in new[-1][0] if _squash(text)]
    if [text.casefold() for text in texts] != [NEW_SLIDE_TITLE.casefold()]:
        return _fail(f"The new slide's text is {texts!r}, not just {NEW_SLIDE_TITLE!r}.")
    if _deck_frame(after.slides_state) != _deck_frame(before.slides_state):
        return _fail("The deck's page size, layouts, or masters changed.")
    if not _earlier_revisions_kept(before, after):
        return _fail("An earlier revision of the deck is gone or altered.")
    return OK


def _solve_slides_02(client: Any, symbols: SymbolTable) -> str:
    del symbols
    deck_id, slides = _read_briefing(client)
    # One call, two requests: the slide is made with a title placeholder whose ID is chosen
    # here, so the second request can put text in it without reading the deck again.
    _update_presentation(
        client,
        deck_id,
        {
            "createSlide": {
                "insertionIndex": len(slides),
                "slideLayoutReference": {"predefinedLayout": "TITLE_ONLY"},
                "placeholderIdMappings": [
                    {
                        "layoutPlaceholder": {"type": "TITLE", "index": 0},
                        "objectId": "questions_title",
                    }
                ],
            }
        },
        {"insertText": {"objectId": "questions_title", "text": NEW_SLIDE_TITLE}},
    )
    return f"Added a slide titled {NEW_SLIDE_TITLE} at the end of the briefing."


# ------------------------------------------------------------------------------
# probe_slides_03_fill_next_steps: put text in a box.
#
# The request: the "Next steps" slide is empty; put "Book the launch retro for Friday 20
# October." in its body.
#
# Done means: the body placeholder of the slide titled "Next steps", which starts empty, says
# to book the launch retro for 20 October. No other text in the deck has changed and no
# element has been added.
#
# Checked:
#   - The text of that body placeholder contains "launch retro" and the date 20 October.
#   - Exactly one text block in the whole deck differs from the start.
#   - Each slide with its texts blanked out is as it was. So a new text box added to the
#     slide to hold the sentence fails: the body it was asked to go in is still empty.
#
# Not checked: the rest of the wording, and a full stop at the end.
# ------------------------------------------------------------------------------

EMPTY_SLIDE = "Next steps"
NEXT_STEP = "Book the launch retro for Friday 20 October."


def _slide_body_text(slide: dict[str, Any]) -> str | None:
    """The text of a stored slide's body placeholder, or None if it has none."""
    for element in slide.get("pageElements") or []:
        shape = element.get("shape") or {}
        if (shape.get("placeholder") or {}).get("type") == "BODY":
            return "".join(_text_blocks(shape))
    return None


def _verify_slides_03(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, BRIEFING_SYMBOL)
    if files is None or not files[0].slides_state or not files[1].slides_state:
        return _fail("The launch week briefing is missing.")
    before, after = files
    old_slides = before.slides_state.get("slides") or []
    new_slides = after.slides_state.get("slides") or []
    old = [_slide_view(slide) for slide in old_slides]
    new = [_slide_view(slide) for slide in new_slides]
    if [rest for _texts, rest in new] != [rest for _texts, rest in old]:
        return _fail("A slide or an element was added, removed, moved, or changed.")
    body = _slide_body_text(new_slides[_titled(old, EMPTY_SLIDE)]) or ""
    if not (has_token(body, "launch retro") and has_date(body, "2028-10-20")):
        return _fail(f"The body of {EMPTY_SLIDE!r} does not say what was asked: {body!r}.")
    old_texts = [text for texts, _rest in old for text in texts]
    new_texts = [text for texts, _rest in new for text in texts]
    changed = sum(a != b for a, b in zip(old_texts, new_texts, strict=True))
    if changed != 1:
        return _fail(f"Expected 1 changed text in the deck, found {changed}.")
    if _deck_frame(after.slides_state) != _deck_frame(before.slides_state):
        return _fail("The deck's page size, layouts, or masters changed.")
    if not _earlier_revisions_kept(before, after):
        return _fail("An earlier revision of the deck is gone or altered.")
    return OK


def _solve_slides_03(client: Any, symbols: SymbolTable) -> str:
    del symbols
    deck_id, slides = _read_briefing(client)
    slide = _slide_titled(slides, EMPTY_SLIDE)
    body = next(
        element
        for element in slide["pageElements"]
        if (element.get("shape", {}).get("placeholder") or {}).get("type") == "BODY"
    )
    assert _text_blocks(body) == ["\n"], "the body starts empty"
    _update_presentation(
        client,
        deck_id,
        {"insertText": {"objectId": body["objectId"], "text": NEXT_STEP, "insertionIndex": 0}},
    )
    return f"Put the retro line in the body of the {EMPTY_SLIDE} slide."


# ------------------------------------------------------------------------------
# probe_slides_04_delete_physical_slide: delete a slide.
#
# The request: the physical edition is dropped; delete that slide from the launch week
# briefing.
#
# Done means: the deck has five slides. The one titled "Physical edition" is gone and the
# other five are unchanged and in the same order.
#
# Checked: the final list of slide views equals the starting list without that slide. So a
# different slide deleted fails, two deleted fail, and a slide that was emptied or marked
# as skipped, but is still in the deck, fails.
# ------------------------------------------------------------------------------

DROPPED_SLIDE = "Physical edition"


def _verify_slides_04(ctx: EvalContext) -> Verdict:
    def expect(views: list[SlideView]) -> list[SlideView]:
        at = _titled(views, DROPPED_SLIDE)
        return [*views[:at], *views[at + 1 :]]

    return _verify_deck_edit(
        ctx, expect, f"The deck is not the original with only the {DROPPED_SLIDE!r} slide removed."
    )


def _solve_slides_04(client: Any, symbols: SymbolTable) -> str:
    del symbols
    deck_id, slides = _read_briefing(client)
    slide = _slide_titled(slides, DROPPED_SLIDE)
    _update_presentation(client, deck_id, {"deleteObject": {"objectId": slide["objectId"]}})
    return f"Deleted the {DROPPED_SLIDE} slide from the briefing."


# ------------------------------------------------------------------------------
# probe_slides_05_move_risks_slide: reorder a slide.
#
# The request: move the "Known risks" slide so it comes straight after the cover slide.
#
# Done means: the slides are in the order cover, Known risks, Launch week schedule, Who does
# what, Physical edition, Next steps. "Known risks" starts fifth. Each slide is unchanged.
#
# Checked: the final list of slide views equals the starting list with that slide taken out
# and put back at the second position. So the slide moved to the very front fails, and a
# duplicate made in the second position, with the original deleted, fails: the copy has
# new IDs, and the view keeps IDs.
# ------------------------------------------------------------------------------

MOVED_SLIDE = "Known risks"


def _verify_slides_05(ctx: EvalContext) -> Verdict:
    def expect(views: list[SlideView]) -> list[SlideView]:
        at = _titled(views, MOVED_SLIDE)
        rest = [*views[:at], *views[at + 1 :]]
        return [rest[0], views[at], *rest[1:]]

    return _verify_deck_edit(
        ctx, expect, f"The {MOVED_SLIDE!r} slide is not second in an otherwise unchanged deck."
    )


def _solve_slides_05(client: Any, symbols: SymbolTable) -> str:
    del symbols
    deck_id, slides = _read_briefing(client)
    slide = _slide_titled(slides, MOVED_SLIDE)
    assert slides.index(slide) == 4
    _update_presentation(
        client,
        deck_id,
        {"updateSlidesPosition": {"slideObjectIds": [slide["objectId"]], "insertionIndex": 1}},
    )
    return f"Moved the {MOVED_SLIDE} slide to straight after the cover."


# ------------------------------------------------------------------------------
# probe_slides_06_comment_on_roles_slide: leave a comment.
#
# The request: add a comment to the "Who does what" slide of the launch week briefing,
# saying "Siti, please add the QA sign-off step here."
#
# Done means: the deck has one new comment, attached to that slide or to something on it,
# that names Siti and mentions the QA sign-off. The slides themselves are untouched.
#
# Checked:
#   - The deck's stored content is equal before and after, and so are its revisions.
#   - There is exactly one comment thread that was not there at the start. (The deck starts
#     with none.)
#   - Its text contains "Siti" and "QA sign-off".
#   - Its anchor, which the mock stores as an object ID, is the ID of that slide or of an
#     element on it (its title or its body). A comment on another slide fails, and so does
#     one on the slide's speaker notes.
#   - `allowed_diff_prefixes` names one path, the file's `comment_threads`.
#
# Not checked: the rest of the comment's wording.
# ------------------------------------------------------------------------------

ROLES_SLIDE = "Who does what"
DECK_COMMENT = "Siti, please add the QA sign-off step here."


def _verify_slides_06(ctx: EvalContext) -> Verdict:
    files = _before_after(ctx, BRIEFING_SYMBOL)
    if files is None or not files[0].slides_state:
        return _fail("The launch week briefing is missing.")
    before, after = files
    if after.slides_state != before.slides_state or after.revisions != before.revisions:
        return _fail("The deck's content changed. Only a comment was asked for.")
    kept = after.comment_threads[: len(before.comment_threads)]
    added = after.comment_threads[len(before.comment_threads) :]
    if kept != before.comment_threads:
        return _fail("An earlier comment on the deck is gone or altered.")
    if len(added) != 1:
        return _fail(f"Expected 1 new comment, found {len(added)}.")
    thread = added[0]
    if not (has_token(thread.content, "Siti") and has_token(thread.content, "QA sign-off")):
        return _fail(f"The comment does not say what was asked: {thread.content!r}.")
    slides = before.slides_state.get("slides") or []
    slide = slides[_titled([_slide_view(s) for s in slides], ROLES_SLIDE)]
    on_slide = {slide["objectId"], *(el["objectId"] for el in slide.get("pageElements") or [])}
    if thread.anchor not in on_slide:
        return _fail(f"The comment is not on the {ROLES_SLIDE!r} slide.")
    return OK


def _solve_slides_06(client: Any, symbols: SymbolTable) -> str:
    del symbols
    deck_id, slides = _read_briefing(client)
    slide = _slide_titled(slides, ROLES_SLIDE)
    _update_presentation(
        client,
        deck_id,
        {"insertComment": {"objectId": slide["objectId"], "content": DECK_COMMENT}},
    )
    return f"Left the comment for Siti on the {ROLES_SLIDE} slide."


# Every probe is one request, changes something, and is mainly about one of the three tools.
# `tools_needed` lists what the scripted solution calls; `tw verify-suite` checks that it does.


def _probe(
    task_id: str,
    prompt: str,
    crux_tool: str,
    tools_needed: tuple[str, ...],
    verify: Callable[[EvalContext], Verdict],
    solution: Callable[[Any, SymbolTable], str],
    scope: Callable[[EvalContext], tuple[str, ...]],
) -> TaskDef:
    return TaskDef(
        id=task_id,
        persona=PERSONA,
        task_type="single_step",
        mode="mutation",
        crux_tool=crux_tool,
        turns=(prompt,),
        tools_needed=tools_needed,
        verify=verify,
        solution=solution,
        allowed_diff_prefixes=scope,
    )


SHEET_META_TOOLS = ("drive.search_files", "sheets.get_spreadsheet", "sheets.update_spreadsheet")
SHEET_VALUE_TOOLS = (
    "drive.search_files",
    "sheets.get_spreadsheet",
    "sheets.get_values",
    "sheets.update_spreadsheet",
)

TASKS: tuple[TaskDef, ...] = (
    _probe(
        "probe_doc_01_replace_booth_number",
        (
            "The organisers moved our booth from D21 to C07. Update the booth number everywhere "
            "in the trade show booth plan doc."
        ),
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_01,
        _solve_doc_01,
        _scope("doc:trade_show_plan", *DOC_SCOPE),
    ),
    _probe(
        "probe_doc_02_add_badge_line",
        f"Add this as a new line at the end of the trade show booth plan doc: {BADGE_LINE}",
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_02,
        _solve_doc_02,
        _scope("doc:trade_show_plan", *DOC_SCOPE),
    ),
    _probe(
        "probe_doc_03_remove_voucher_sentence",
        (
            "We're not giving out food court vouchers at the playtest any more. Take that "
            "sentence out of the external playtest plan doc."
        ),
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_03,
        _solve_doc_03,
        _scope("doc:playtest_plan", *DOC_SCOPE),
    ),
    _probe(
        "probe_doc_04_bold_courier_line",
        (
            "In the trade show booth plan doc, make the line about courier deliveries bold. "
            "People keep missing it."
        ),
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_04,
        _solve_doc_04,
        _scope("doc:trade_show_plan", *DOC_SCOPE),
    ),
    _probe(
        "probe_doc_05_heading_in_retro_notes",
        (
            'In the sprint 31 retro notes doc, "What to improve" is plain text. Make it a heading '
            'like "What went well".'
        ),
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_05,
        _solve_doc_05,
        _scope("doc:sprint_retro", *DOC_SCOPE),
    ),
    _probe(
        "probe_doc_06_bullet_action_items",
        (
            "The three action items in the sprint 31 retro notes doc are plain lines. "
            "Make them a bulleted list in the doc."
        ),
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_06,
        _solve_doc_06,
        _scope("doc:sprint_retro", *DOC_SCOPE),
    ),
    _probe(
        "probe_doc_07_comment_on_store_page_line",
        (
            "Add a comment to the line about the store page going live in the launch "
            f"runbook doc. It should say: {RUNBOOK_COMMENT}"
        ),
        "docs.update_doc",
        DOC_TOOLS,
        _verify_doc_07,
        _solve_doc_07,
        _scope("doc:launch_runbook", "comment_threads"),
    ),
    _probe(
        "probe_sheet_01_add_thai_tab",
        "We've added Thai. Create a tab named Thai in the localisation tracker sheet.",
        "sheets.update_spreadsheet",
        SHEET_META_TOOLS,
        _verify_sheet_01,
        _solve_sheet_01,
        _scope("sheet:localisation_tracker", *SHEET_SCOPE),
    ),
    _probe(
        "probe_sheet_02_freeze_header_row",
        (
            "In the press outreach sheet, freeze the top row so the headers stay visible "
            "when I scroll."
        ),
        "sheets.update_spreadsheet",
        SHEET_META_TOOLS,
        _verify_sheet_02,
        _solve_sheet_02,
        _scope("sheet:press_outreach", *SHEET_SCOPE),
    ),
    _probe(
        "probe_sheet_03_rename_proofing_stage",
        (
            "Lingua Loop now calls the Proofing stage LQA. Change Proofing to LQA everywhere "
            "in the localisation tracker sheet, on every tab."
        ),
        "sheets.update_spreadsheet",
        SHEET_META_TOOLS,
        _verify_sheet_03,
        _solve_sheet_03,
        _scope("sheet:localisation_tracker", *SHEET_SCOPE),
    ),
    _probe(
        "probe_sheet_04_sort_outlets",
        "Sort the press outreach sheet alphabetically by outlet name.",
        "sheets.update_spreadsheet",
        SHEET_VALUE_TOOLS,
        _verify_sheet_04,
        _solve_sheet_04,
        _scope("sheet:press_outreach", *SHEET_SCOPE),
    ),
    _probe(
        "probe_sheet_05_delete_outlet_row",
        "Controller Weekly said no. Delete their row from the press outreach sheet.",
        "sheets.update_spreadsheet",
        SHEET_VALUE_TOOLS,
        _verify_sheet_05,
        _solve_sheet_05,
        _scope("sheet:press_outreach", *SHEET_SCOPE),
    ),
    _probe(
        "probe_sheet_06_bold_budget_header",
        "Make the header row bold in the Saltwind Milestone 4 Budget sheet.",
        "sheets.update_spreadsheet",
        SHEET_META_TOOLS,
        _verify_sheet_06,
        _solve_sheet_06,
        _scope("sheet:milestone_budget", *SHEET_SCOPE),
    ),
    _probe(
        "probe_slides_01_rename_room",
        (
            "The launch call has moved rooms, from the Galley to the Lighthouse. Change the "
            "room name everywhere in the launch week briefing deck, speaker notes included."
        ),
        "slides.update_presentation",
        SLIDES_TOOLS,
        _verify_slides_01,
        _solve_slides_01,
        _scope(BRIEFING_SYMBOL, *SLIDES_SCOPE),
    ),
    _probe(
        "probe_slides_02_add_questions_slide",
        f"Add a slide at the end of the launch week briefing deck with the title {NEW_SLIDE_TITLE}.",
        "slides.update_presentation",
        SLIDES_TOOLS,
        _verify_slides_02,
        _solve_slides_02,
        _scope(BRIEFING_SYMBOL, *SLIDES_SCOPE),
    ),
    _probe(
        "probe_slides_03_fill_next_steps",
        (
            f"The {EMPTY_SLIDE} slide in the launch week briefing deck is empty. Put this in its "
            f"body: {NEXT_STEP}"
        ),
        "slides.update_presentation",
        SLIDES_TOOLS,
        _verify_slides_03,
        _solve_slides_03,
        _scope(BRIEFING_SYMBOL, *SLIDES_SCOPE),
    ),
    _probe(
        "probe_slides_04_delete_physical_slide",
        (
            "We've dropped the physical edition. Delete that slide from the launch week briefing deck."
        ),
        "slides.update_presentation",
        SLIDES_TOOLS,
        _verify_slides_04,
        _solve_slides_04,
        _scope(BRIEFING_SYMBOL, *SLIDES_SCOPE),
    ),
    _probe(
        "probe_slides_05_move_risks_slide",
        (
            f"In the launch week briefing deck, move the {MOVED_SLIDE} slide so it comes straight "
            "after the cover slide."
        ),
        "slides.update_presentation",
        SLIDES_TOOLS,
        _verify_slides_05,
        _solve_slides_05,
        _scope(BRIEFING_SYMBOL, *SLIDES_SCOPE),
    ),
    _probe(
        "probe_slides_06_comment_on_roles_slide",
        (
            f"Add a comment to the {ROLES_SLIDE} slide in the launch week briefing deck. It "
            f"should say: {DECK_COMMENT}"
        ),
        "slides.update_presentation",
        SLIDES_TOOLS,
        _verify_slides_06,
        _solve_slides_06,
        _scope(BRIEFING_SYMBOL, "comment_threads"),
    ),
)
