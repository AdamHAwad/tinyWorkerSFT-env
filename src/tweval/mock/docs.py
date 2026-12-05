"""Mock MCP handlers for the official Google Docs MCP server (`read_doc`, `update_doc`).

Operates on `WorkspaceFile.doc_state` with strict UTF-16 code-unit reindexing after every edit,
copy-on-write atomic batch execution, `DriveRevision` history, and `comment_threads` sync.

Intentionally rejected exotic requests (raise faithful `ToolError`):
- `deletePositionedObject`, `updateNamedStyle`, `insertPerson`, `insertRichLink`, `insertDate`
- `acceptSuggestion`, `rejectSuggestion`, `deleteSuggestion` (and `writeControl.writeMode="SUGGEST"`)
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterator
from typing import Any

from tweval.mock._helpers import (
    drop_none,
    init_native_payload,
    require_file,
    require_world,
    require_writable_file,
    touch_file,
)
from tweval.mock.core import Handler, ToolError
from tweval.state import (
    MIME_DOC,
    DriveCommentReply,
    DriveCommentThread,
    DriveRevision,
    WorkspaceFile,
    WorkspaceState,
)

D = dict[str, Any]
_PENDING_TS = "__PENDING__"
_SECTION_TYPES = frozenset({"CONTINUOUS", "NEXT_PAGE"})
_HF_TYPES = frozenset({"DEFAULT", "FIRST_PAGE"})
_COMMENT_ACTIONS = frozenset({"NO_COMMENT_ACTION_CHANGE", "RESOLVE", "REOPEN"})
_TAB_BUCKETS = ("headers", "footers", "footnotes", "lists", "namedRanges", "documentStyle")
_BULLET_PRESETS = frozenset(
    {
        "BULLET_DISC_CIRCLE_SQUARE",
        "BULLET_DIAMONDX_ARROW3D_SQUARE",
        "BULLET_CHECKBOX",
        "BULLET_ARROW_DIAMOND_DISC",
        "BULLET_STAR_CIRCLE_SQUARE",
        "BULLET_ARROW3D_CIRCLE_SQUARE",
        "BULLET_LEFTTRIANGLE_DIAMOND_DISC",
        "BULLET_DIAMONDX_HOLLOWDIAMOND_SQUARE",
        "BULLET_DIAMOND_CIRCLE_SQUARE",
        "NUMBERED_DECIMAL_ALPHA_ROMAN",
        "NUMBERED_DECIMAL_ALPHA_ROMAN_PARENS",
        "NUMBERED_DECIMAL_NESTED",
        "NUMBERED_UPPERALPHA_ALPHA_ROMAN",
        "NUMBERED_UPPERROMAN_UPPERALPHA_DECIMAL",
        "NUMBERED_ZERODECIMAL_ALPHA_ROMAN",
    }
)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _u16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _u16_to_py(text: str, offset: int) -> int:
    if offset < 0:
        raise ToolError(f"Invalid negative UTF-16 offset: {offset}")
    units = 0
    for py_idx, ch in enumerate(text):
        if units == offset:
            return py_idx
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > offset:
            raise ToolError(f"UTF-16 offset {offset} splits a surrogate pair.")
    if units == offset:
        return len(text)
    raise ToolError(f"UTF-16 offset {offset} exceeds text length {units}.")


def _strip_none(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _strip_none(val) for k, val in v.items() if val is not None}
    if isinstance(v, list):
        return [_strip_none(item) for item in v if item is not None]
    return v


def _apply_mask(target: D, source: D, fields_str: Any) -> None:
    if not isinstance(fields_str, str) or not fields_str.strip():
        raise ToolError("fields mask must be a non-empty comma-separated string.")
    tokens = [t.strip() for t in fields_str.split(",") if t.strip()]
    if "*" in tokens:
        target.update({k: copy.deepcopy(v) for k, v in source.items() if v is not None})
        return
    for tok in tokens:
        top, _, rest = tok.partition(".")
        if top in source and source[top] is not None:
            if rest and isinstance(source[top], dict) and isinstance(target.get(top, {}), dict):
                _apply_mask(target.setdefault(top, {}), source[top], rest)
            else:
                target[top] = copy.deepcopy(source[top])
        elif not rest:
            target.pop(top, None)


def _run(content: str, style: D | None = None) -> D:
    return {
        "textRun": {"content": content, **({"textStyle": copy.deepcopy(style)} if style else {})}
    }


def _empty_para(style: D | None = None, bullet: D | None = None) -> D:
    p: D = {
        "elements": [_run("\n")],
        "paragraphStyle": copy.deepcopy(style) if style else {"namedStyleType": "NORMAL_TEXT"},
    }
    if bullet:
        p["bullet"] = copy.deepcopy(bullet)
    return {"paragraph": p}


def _empty_cell() -> D:
    return {"content": [_empty_para()], "tableCellStyle": {"columnSpan": 1, "rowSpan": 1}}


def _seg_list(seg: Any) -> list[D]:
    if isinstance(seg, list):
        return seg
    if isinstance(seg, dict) and isinstance(seg.get("content"), list):
        return seg["content"]
    raise ToolError("Malformed document segment.")


def _slice_para_runs(para: D, start: int, end: int) -> tuple[list[D], list[D], list[D]]:
    """Split a paragraph's inline elements into (before, middle, after) at UTF-16 [start, end)."""
    before, mid, after = [], [], []
    for it in para["paragraph"]["elements"]:
        s, e = it["startIndex"], it["endIndex"]
        if e <= start:
            before.append(it)
        elif s >= end:
            after.append(it)
        elif "textRun" not in it:
            mid.append(it)
        else:
            txt, st = it["textRun"]["content"], it["textRun"].get("textStyle")
            lo = _u16_to_py(txt, max(s, start) - s)
            hi = _u16_to_py(txt, min(e, end) - s)
            if lo > 0:
                before.append(_run(txt[:lo], st))
            if hi > lo:
                mid.append(_run(txt[lo:hi], st))
            if hi < len(txt):
                after.append(_run(txt[hi:], st))
    return before, mid, after


def _reindex_elements(elements: list[D], start: int = 0) -> int:
    idx = start
    for el in elements:
        el["startIndex"] = idx
        if "paragraph" in el:
            merged: list[D] = []
            for item in el["paragraph"].get("elements", []):
                if "textRun" not in item:
                    merged.append(item)
                    continue
                txt, st = item["textRun"].get("content", ""), item["textRun"].get("textStyle") or {}
                if not txt:
                    continue
                prev = merged[-1]["textRun"] if merged and "textRun" in merged[-1] else None
                if prev is not None and (prev.get("textStyle") or {}) == st:
                    prev["content"] += txt
                else:
                    merged.append(_run(txt, st))
            if (
                not merged
                or "textRun" not in merged[-1]
                or not merged[-1]["textRun"]["content"].endswith("\n")
            ):
                merged.append(_run("\n"))
            el["paragraph"]["elements"] = merged
            for item in merged:
                item["startIndex"] = idx
                idx += _u16_len(item["textRun"]["content"]) if "textRun" in item else 1
                item["endIndex"] = idx
        elif "table" in el:
            tbl = el["table"]
            idx += 1
            for row in tbl.get("tableRows", []):
                row["startIndex"] = idx
                idx += 1
                for cell in row.get("tableCells", []):
                    cell["startIndex"] = idx
                    idx = _reindex_elements(cell.setdefault("content", [_empty_para()]), idx + 1)
                    cell["endIndex"] = idx
                row["endIndex"] = idx
            tbl["rows"] = len(tbl.get("tableRows", []))
            tbl["columns"] = len(tbl["tableRows"][0]["tableCells"]) if tbl["rows"] else 0
        else:
            idx += 1
        el["endIndex"] = idx
    return idx


def _reindex_doc(doc: D) -> None:
    for i, tab in enumerate(doc.get("tabs", [])):
        tab["index"] = i
        _reindex_elements(_seg_list(tab["body"]), 0)
        for bucket in ("headers", "footers", "footnotes"):
            for seg in tab.get(bucket, {}).values():
                _reindex_elements(_seg_list(seg), 0)


def _iter_paras(elements: list[D]) -> Iterator[D]:
    for el in elements:
        if "paragraph" in el:
            yield el
        elif "table" in el:
            for row in el["table"]["tableRows"]:
                for cell in row["tableCells"]:
                    yield from _iter_paras(cell["content"])


def _overlapping_paras(elements: list[D], start: int, end: int) -> Iterator[D]:
    for p in _iter_paras(elements):
        if p["endIndex"] > start and (p["startIndex"] < end or p["startIndex"] == start):
            yield p


def _tab_props(tab: D, index: int) -> D:
    return drop_none(
        {
            "tabId": tab["tabId"],
            "title": tab.get("title", f"Tab {index + 1}"),
            "index": index,
            "parentTabId": tab.get("parentTabId"),
            "iconEmoji": tab.get("iconEmoji"),
        }
    )


def _ensure_doc_state(ws: WorkspaceState, record: WorkspaceFile) -> D:
    if record.doc_state is not None:
        return record.doc_state
    doc_state, _, _ = init_native_payload(
        ws, file_id=record.id, title=record.title, mime_type=MIME_DOC
    )
    assert doc_state is not None
    return doc_state


class _DocEditor:
    """Copy-on-write executor for Google Docs `batchUpdate` requests."""

    def __init__(self, doc: D, comments: list[DriveCommentThread], world: WorkspaceState) -> None:
        self.doc, self.comments, self.world = doc, comments, world

    def _tab(self, tab_id: str | None) -> D:
        tabs = self.doc.get("tabs", [])
        if not tabs:
            raise ToolError("Document has no tabs.")
        if not tab_id:
            return tabs[0]
        if (tab := next((t for t in tabs if t.get("tabId") == tab_id), None)) is None:
            raise ToolError(f"Tab not found: {tab_id}")
        return tab

    def _seg(self, tab_id: str | None, seg_id: str | None) -> tuple[D, list[D], bool]:
        tab = self._tab(tab_id)
        if not seg_id:
            return tab, _seg_list(tab["body"]), True
        for bucket in ("headers", "footers", "footnotes"):
            if seg_id in tab.get(bucket, {}):
                return tab, _seg_list(tab[bucket][seg_id]), False
        raise ToolError(f"Segment not found: {seg_id}")

    def _loc(self, req: D, *, body_only: bool = False) -> tuple[D, list[D], int, str, bool]:
        loc, eos = req.get("location"), req.get("endOfSegmentLocation")
        src = loc if loc is not None else eos
        if (loc is None) == (eos is None) or not isinstance(src, dict):
            raise ToolError("Exactly one of location or endOfSegmentLocation is required.")
        seg_id = src.get("segmentId") or ""
        if body_only and seg_id:
            raise ToolError("This operation is only supported in the document body.")
        tab, els, is_body = self._seg(src.get("tabId"), seg_id or None)
        end = els[-1]["endIndex"] if els else 0
        if eos is not None:
            return tab, els, max(1 if is_body else 0, end - 1), seg_id, True
        idx = loc.get("index")
        if not _is_int(idx):
            raise ToolError("location.index must be an integer.")
        if is_body and idx == 0:
            raise ToolError("Index 0 is the leading section break; first valid body index is 1.")
        if not (0 <= idx < end):
            raise ToolError(f"Index {idx} out of bounds for segment ending at {end}.")
        return tab, els, idx, seg_id, False

    def _rng(
        self, rng: Any, *, allow_empty: bool = False, body_only: bool = False
    ) -> tuple[D, list[D], int, int, str]:
        if not isinstance(rng, dict):
            raise ToolError("range must be an object.")
        seg_id = rng.get("segmentId") or ""
        if body_only and seg_id:
            raise ToolError("This operation is only supported in the document body.")
        tab, els, is_body = self._seg(rng.get("tabId"), seg_id or None)
        end_bound = els[-1]["endIndex"] if els else 0
        s, e = rng.get("startIndex"), rng.get("endIndex")
        if not (_is_int(s) and _is_int(e)):
            raise ToolError("range.startIndex and range.endIndex must be integers.")
        if is_body and s < 1:
            raise ToolError("Body range startIndex cannot be 0 (section break); body starts at 1.")
        if s < 0 or e > end_bound or s > e or (not allow_empty and s == e):
            raise ToolError(f"Invalid range [{s}, {e}) for segment [0, {end_bound}).")
        return tab, els, s, e, seg_id

    def _para_at(self, els: list[D], idx: int) -> tuple[list[D], int, D]:
        for i, el in enumerate(els):
            if not (el["startIndex"] <= idx < el["endIndex"]):
                continue
            if "paragraph" in el:
                return els, i, el
            if "table" in el:
                for row in el["table"]["tableRows"]:
                    if row["startIndex"] <= idx < row["endIndex"]:
                        for cell in row["tableCells"]:
                            if cell["startIndex"] <= idx < cell["endIndex"]:
                                return self._para_at(cell["content"], idx)
        raise ToolError(f"Index {idx} must be inside an existing paragraph.")

    def _table_at(self, els: list[D], idx: int) -> tuple[list[D], int, D] | None:
        for i, el in enumerate(els):
            if "table" not in el:
                continue
            if el["startIndex"] == idx:
                return els, i, el["table"]
            if el["startIndex"] < idx < el["endIndex"]:
                for row in el["table"]["tableRows"]:
                    for cell in row["tableCells"]:
                        if (found := self._table_at(cell["content"], idx)) is not None:
                            return found
        return None

    def _table(self, loc: Any) -> tuple[list[D], int, D]:
        if not isinstance(loc, dict) or not _is_int(loc.get("index")):
            raise ToolError("tableStartLocation.index must be an integer.")
        _, els, _ = self._seg(loc.get("tabId"), loc.get("segmentId") or None)
        if (found := self._table_at(els, loc["index"])) is None:
            raise ToolError(f"No table starts at index {loc['index']}.")
        return found

    def _table_cell(self, loc: Any) -> tuple[list[D], int, D, int, int]:
        if not isinstance(loc, dict):
            raise ToolError("tableCellLocation must be an object.")
        owner, pos, tbl = self._table(loc.get("tableStartLocation"))
        r, c = loc.get("rowIndex"), loc.get("columnIndex")
        if not (_is_int(r) and _is_int(c) and 0 <= r < tbl["rows"] and 0 <= c < tbl["columns"]):
            raise ToolError(f"Cell ({r}, {c}) out of bounds for {tbl['rows']}x{tbl['columns']}.")
        return owner, pos, tbl, r, c

    def _table_range(self, tr: Any) -> tuple[D, int, int, int, int]:
        if not isinstance(tr, dict):
            raise ToolError("tableRange must be an object.")
        _, _, tbl, r0, c0 = self._table_cell(tr.get("tableCellLocation"))
        rs, cs = tr.get("rowSpan"), tr.get("columnSpan")
        if not (_is_int(rs) and _is_int(cs) and rs >= 1 and cs >= 1):
            raise ToolError("tableRange rowSpan and columnSpan must be positive integers.")
        if r0 + rs > tbl["rows"] or c0 + cs > tbl["columns"]:
            raise ToolError("tableRange exceeds table bounds.")
        return tbl, r0, c0, rs, cs

    def _shift_ranges(
        self, tab: D, seg_id: str, start: int, end: int, delta: int, skip: D | None = None
    ) -> None:
        for name in list(tab.get("namedRanges", {})):
            bucket, kept_entries = tab["namedRanges"][name], []
            for entry in bucket.get("namedRanges", []):
                kept = []
                for r in entry.get("ranges", []):
                    if r is skip or (r.get("segmentId") or "") != seg_id:
                        kept.append(r)
                        continue
                    rs, re_ = r["startIndex"], r["endIndex"]
                    if delta >= 0:
                        rs += delta if rs >= start else 0
                        re_ += delta if re_ > start or rs >= start else 0
                    else:
                        rm = end - start
                        rs = start if start <= rs < end else (rs - rm if rs >= end else rs)
                        re_ = start if start <= re_ < end else (re_ - rm if re_ >= end else re_)
                    if rs < re_:
                        r["startIndex"], r["endIndex"] = rs, re_
                        kept.append(r)
                if kept:
                    entry["ranges"] = kept
                    kept_entries.append(entry)
            if kept_entries:
                bucket["namedRanges"] = kept_entries
            else:
                del tab["namedRanges"][name]

    def _insert_text(
        self, tab: D, els: list[D], idx: int, text: str, seg_id: str, skip: D | None = None
    ) -> None:
        if not text:
            return
        owner, pos, para = self._para_at(els, idx)
        before, _, after = _slice_para_runs(para, idx, idx)
        src = (
            before[-1]
            if before and "textRun" in before[-1]
            else (after[0] if after and "textRun" in after[0] else None)
        )
        style = copy.deepcopy(src["textRun"].get("textStyle") or {}) if src else {}
        p_st, bul = para["paragraph"].get("paragraphStyle"), para["paragraph"].get("bullet")
        if "\n" not in text:
            para["paragraph"]["elements"] = before + [_run(text, style)] + after
        else:
            parts = text.split("\n")
            first = copy.deepcopy(para)
            first["paragraph"]["elements"] = before + [_run(parts[0] + "\n", style)]
            mids = []
            for chunk in parts[1:-1]:
                mp = _empty_para(p_st, bul)
                mp["paragraph"]["elements"] = [_run(chunk + "\n", style)]
                mids.append(mp)
            last = _empty_para(p_st, bul)
            last["paragraph"]["elements"] = ([_run(parts[-1], style)] if parts[-1] else []) + after
            owner[pos : pos + 1] = [first, *mids, last]
        self._shift_ranges(tab, seg_id, idx, idx, _u16_len(text), skip=skip)

    def _insert_block(
        self, tab: D, els: list[D], idx: int, block: D, seg_id: str, is_eos: bool
    ) -> None:
        before_end = els[-1]["endIndex"]
        owner, pos, para = self._para_at(els, idx)
        if not is_eos and idx == para["startIndex"]:
            owner.insert(pos, block)
        elif idx == para["endIndex"] - 1:
            owner.insert(pos + 1, block)
            if pos + 1 == len(owner) - 1:
                owner.append(_empty_para())
        else:
            before, _, after = _slice_para_runs(para, idx, idx)
            p_st, bul = para["paragraph"].get("paragraphStyle"), para["paragraph"].get("bullet")
            pb, pa = _empty_para(p_st, bul), _empty_para(p_st, bul)
            pb["paragraph"]["elements"], pa["paragraph"]["elements"] = before + [_run("\n")], after
            owner[pos : pos + 1] = [pb, block, pa]
        delta = _reindex_elements(els, 0) - before_end
        if delta > 0:
            self._shift_ranges(tab, seg_id, idx, idx, delta)

    def _insert_inline(self, tab: D, els: list[D], idx: int, item: D, seg_id: str) -> None:
        _, _, para = self._para_at(els, idx)
        before, _, after = _slice_para_runs(para, idx, idx)
        para["paragraph"]["elements"] = before + [item] + after
        self._shift_ranges(tab, seg_id, idx, idx, 1)

    def _delete_range(self, els: list[D], start: int, end: int) -> None:
        if end >= els[-1]["endIndex"]:
            raise ToolError("Cannot delete the trailing newline of a segment or table cell.")
        for el in els:
            if "table" in el and el["startIndex"] < end and start < el["endIndex"]:
                if start <= el["startIndex"] and el["endIndex"] <= end:
                    continue
                for row in el["table"]["tableRows"]:
                    for cell in row["tableCells"]:
                        if cell["content"][0]["startIndex"] <= start and end <= cell["endIndex"]:
                            self._delete_range(cell["content"], start, end)
                            return
                raise ToolError("Cannot delete a range that crosses a table or spans cells.")
        out: list[D] = []
        head: D | None = None
        for el in els:
            s, e = el["startIndex"], el["endIndex"]
            if e <= start:
                out.append(el)
            elif s >= end:
                if head is not None:
                    if "paragraph" not in el:
                        raise ToolError("Cannot delete newline immediately before a non-paragraph.")
                    head["paragraph"]["elements"].extend(el["paragraph"]["elements"])
                    out.append(head)
                    head = None
                else:
                    out.append(el)
            elif start <= s and e <= end:
                continue
            elif "paragraph" in el:
                before, _, after = _slice_para_runs(el, start, end)
                kept = before + after
                if e <= end:
                    head = copy.deepcopy(el)
                    head["paragraph"]["elements"] = kept
                elif head is not None:
                    head["paragraph"]["elements"].extend(kept)
                    out.append(head)
                    head = None
                else:
                    el["paragraph"]["elements"] = kept
                    out.append(el)
            else:
                raise ToolError("Cannot partially delete a non-paragraph structural element.")
        if head is not None:
            raise ToolError("Cannot delete the trailing newline of a segment.")
        els[:] = out

    def _replace_span(
        self, tab: D, els: list[D], seg_id: str, s: int, e: int, text: str, skip: D | None = None
    ) -> None:
        self._delete_range(els, s, e)
        self._shift_ranges(tab, seg_id, s, e, -(e - s), skip=skip if text else None)
        _reindex_elements(els, 0)
        if text:
            self._insert_text(tab, els, s, text, seg_id, skip=skip)
            _reindex_elements(els, 0)

    def _extract_text(self, els: list[D], start: int, end: int) -> str:
        parts: list[str] = []
        for para in _iter_paras(els):
            if para["endIndex"] > start and para["startIndex"] < end:
                _, mid, _ = _slice_para_runs(para, start, end)
                parts.extend(it["textRun"]["content"] for it in mid if "textRun" in it)
        return "".join(parts)

    def _comment_thread(self, req: D) -> DriveCommentThread:
        if req.get("suggestionId"):
            raise ToolError("Unsupported Docs request: suggestion threads are not supported.")
        cid = req.get("commentId")
        if (thread := next((t for t in self.comments if t.id == cid), None)) is None:
            raise ToolError(f"Comment thread not found: {cid}")
        return thread

    # --- Batch Request Operations ---

    def _op_insert_text(self, req: D) -> None:
        if not isinstance(req.get("text"), str):
            raise ToolError("insertText requires string 'text'.")
        tab, els, idx, seg_id, _ = self._loc(req)
        self._insert_text(tab, els, idx, req["text"], seg_id)

    def _op_delete_content_range(self, req: D) -> None:
        tab, els, start, end, seg_id = self._rng(req.get("range"))
        self._delete_range(els, start, end)
        self._shift_ranges(tab, seg_id, start, end, -(end - start))

    def _op_replace_all_text(self, req: D) -> D:
        rep, crit = req.get("replaceText"), req.get("containsText")
        needle = crit.get("text") if isinstance(crit, dict) else None
        if not isinstance(rep, str) or not isinstance(needle, str) or not needle:
            raise ToolError("replaceAllText requires replaceText and non-empty containsText.text.")
        flags = 0 if crit.get("matchCase") else re.IGNORECASE
        try:
            pat = re.compile(needle if crit.get("searchByRegex") else re.escape(needle), flags)
        except re.error as exc:
            raise ToolError(f"Invalid regex in replaceAllText: {exc}") from exc
        tab_ids = (req.get("tabsCriteria") or {}).get("tabIds")
        changed = 0
        for tab in self.doc["tabs"]:
            if tab_ids and tab["tabId"] not in tab_ids:
                continue
            segs = [("", _seg_list(tab["body"]))]
            for b in ("headers", "footers", "footnotes"):
                segs.extend((sid, _seg_list(seg)) for sid, seg in tab.get(b, {}).items())
            for seg_id, els in segs:
                spans: list[tuple[int, int]] = []
                for p in _iter_paras(els):
                    flat = "".join(
                        it["textRun"]["content"] if "textRun" in it else "\ufffc"
                        for it in p["paragraph"]["elements"]
                    ).removesuffix("\n")
                    p0 = p["startIndex"]
                    for m in pat.finditer(flat):
                        if m.start() < m.end():
                            spans.append(
                                (p0 + _u16_len(flat[: m.start()]), p0 + _u16_len(flat[: m.end()]))
                            )
                for ms, me in reversed(spans):
                    self._replace_span(tab, els, seg_id, ms, me, rep)
                    changed += 1
        return {"replaceAllText": {"occurrencesChanged": changed}}

    def _op_update_text_style(self, req: D) -> None:
        style, fields_str = req.get("textStyle"), req.get("fields")
        if not isinstance(style, dict) or not isinstance(fields_str, str) or not fields_str.strip():
            raise ToolError("updateTextStyle requires textStyle and non-empty fields.")
        _, els, start, end, _ = self._rng(req.get("range"), allow_empty=True)
        for para in _iter_paras(els):
            if start == end or para["endIndex"] <= start or para["startIndex"] >= end:
                continue
            before, mid, after = _slice_para_runs(para, start, end)
            for it in mid:
                if "textRun" in it:
                    st = copy.deepcopy(it["textRun"].get("textStyle") or {})
                    _apply_mask(st, style, fields_str)
                    if st:
                        it["textRun"]["textStyle"] = st
                    else:
                        it["textRun"].pop("textStyle", None)
            para["paragraph"]["elements"] = before + mid + after

    def _op_update_paragraph_style(self, req: D) -> None:
        if not isinstance(req.get("paragraphStyle"), dict):
            raise ToolError("updateParagraphStyle requires paragraphStyle.")
        _, els, start, end, _ = self._rng(req.get("range"), allow_empty=True)
        for p in _overlapping_paras(els, start, end):
            _apply_mask(
                p["paragraph"].setdefault("paragraphStyle", {}),
                req["paragraphStyle"],
                req.get("fields"),
            )

    def _op_create_paragraph_bullets(self, req: D) -> None:
        preset = req.get("bulletPreset")
        if preset not in _BULLET_PRESETS:
            raise ToolError(f"Invalid bulletPreset: {preset!r}")
        tab, els, start, end, _ = self._rng(req.get("range"), allow_empty=True)
        lid = self.world.id_mint.docs_object_id(self.world.id_mint.next_key("list"))
        lvl = (
            {"glyphType": "DECIMAL", "glyphFormat": "%0."}
            if preset.startswith("NUMBERED_")
            else {"glyphSymbol": "\u2610" if preset == "BULLET_CHECKBOX" else "\u25cf"}
        )
        tab.setdefault("lists", {})[lid] = {"listProperties": {"nestingLevels": [lvl]}}
        for p in _overlapping_paras(els, start, end):
            p["paragraph"]["bullet"] = {"listId": lid, "nestingLevel": 0}

    def _op_delete_paragraph_bullets(self, req: D) -> None:
        _, els, start, end, _ = self._rng(req.get("range"), allow_empty=True)
        for p in _overlapping_paras(els, start, end):
            p["paragraph"].pop("bullet", None)

    def _op_insert_page_break(self, req: D) -> None:
        tab, els, idx, seg_id, _ = self._loc(req)
        self._insert_inline(tab, els, idx, {"pageBreak": {}}, seg_id)

    def _op_insert_section_break(self, req: D) -> None:
        if req.get("sectionType") not in _SECTION_TYPES:
            raise ToolError(f"Invalid sectionType: {req.get('sectionType')!r}")
        tab, els, idx, seg_id, is_eos = self._loc(req, body_only=True)
        sb = {"sectionBreak": {"sectionStyle": {"sectionType": req["sectionType"]}}}
        self._insert_block(tab, els, idx, sb, seg_id, is_eos)

    def _op_insert_inline_image(self, req: D) -> D:
        uri = req.get("uri")
        if not isinstance(uri, str) or not uri or len(uri.encode("utf-8")) > 2048:
            raise ToolError("insertInlineImage requires a non-empty uri up to 2048 bytes.")
        tab, els, idx, seg_id, _ = self._loc(req)
        oid = self.world.id_mint.docs_object_id(self.world.id_mint.next_key("img"))
        props: D = {"imageProperties": {"contentUri": uri}}
        if isinstance(req.get("objectSize"), dict):
            props["size"] = copy.deepcopy(req["objectSize"])
        tab.setdefault("inlineObjects", {})[oid] = {
            "objectId": oid,
            "inlineObjectProperties": {"embeddedObject": props},
        }
        self._insert_inline(tab, els, idx, {"inlineObjectElement": {"inlineObjectId": oid}}, seg_id)
        return {"insertInlineImage": {"objectId": oid}}

    def _op_replace_image(self, req: D) -> None:
        oid, uri = req.get("imageObjectId"), req.get("uri")
        if not isinstance(oid, str) or not isinstance(uri, str) or not uri:
            raise ToolError("replaceImage requires imageObjectId and uri.")
        obj = self._tab(req.get("tabId")).get("inlineObjects", {}).get(oid)
        if obj is None:
            raise ToolError(f"Image object not found: {oid}")
        obj["inlineObjectProperties"]["embeddedObject"]["imageProperties"]["contentUri"] = uri

    def _op_insert_table(self, req: D) -> None:
        rows, cols = req.get("rows"), req.get("columns")
        if not (_is_int(rows) and _is_int(cols) and rows >= 1 and cols >= 1):
            raise ToolError("insertTable requires positive integer rows and columns.")
        tab, els, idx, seg_id, is_eos = self._loc(req)
        t_rows = [
            {"tableCells": [_empty_cell() for _ in range(cols)], "tableRowStyle": {}}
            for _ in range(rows)
        ]
        cprops = [{"widthType": "EVENLY_DISTRIBUTED"} for _ in range(cols)]
        tbl = {
            "rows": rows,
            "columns": cols,
            "tableRows": t_rows,
            "tableStyle": {"tableColumnProperties": cprops},
        }
        self._insert_block(tab, els, idx, {"table": tbl}, seg_id, is_eos)

    def _op_insert_table_row(self, req: D) -> None:
        if not isinstance(req.get("insertBelow"), bool):
            raise ToolError("insertTableRow requires boolean insertBelow.")
        _, _, tbl, r, _ = self._table_cell(req.get("tableCellLocation"))
        row = {"tableCells": [_empty_cell() for _ in range(tbl["columns"])], "tableRowStyle": {}}
        tbl["tableRows"].insert(r + (1 if req["insertBelow"] else 0), row)

    def _op_insert_table_column(self, req: D) -> None:
        if not isinstance(req.get("insertRight"), bool):
            raise ToolError("insertTableColumn requires boolean insertRight.")
        _, _, tbl, _, c = self._table_cell(req.get("tableCellLocation"))
        pos = c + (1 if req["insertRight"] else 0)
        for row in tbl["tableRows"]:
            row["tableCells"].insert(pos, _empty_cell())
        cprops = tbl.setdefault("tableStyle", {}).setdefault("tableColumnProperties", [])
        if pos <= len(cprops):
            cprops.insert(pos, {"widthType": "EVENLY_DISTRIBUTED"})

    def _drop_empty_table(self, owner: list[D], pos: int, tbl: D) -> None:
        if not tbl["tableRows"] or not tbl["tableRows"][0]["tableCells"]:
            del owner[pos]
            if not owner or "paragraph" not in owner[-1]:
                owner.append(_empty_para())

    def _op_delete_table_row(self, req: D) -> None:
        owner, pos, tbl, r, _ = self._table_cell(req.get("tableCellLocation"))
        del tbl["tableRows"][r]
        self._drop_empty_table(owner, pos, tbl)

    def _op_delete_table_column(self, req: D) -> None:
        owner, pos, tbl, _, c = self._table_cell(req.get("tableCellLocation"))
        for row in tbl["tableRows"]:
            del row["tableCells"][c]
        cprops = tbl.get("tableStyle", {}).get("tableColumnProperties", [])
        if c < len(cprops):
            del cprops[c]
        self._drop_empty_table(owner, pos, tbl)

    def _op_merge_table_cells(self, req: D) -> None:
        tbl, r0, c0, rs, cs = self._table_range(req.get("tableRange"))
        anchor = tbl["tableRows"][r0]["tableCells"][c0]
        anchor.setdefault("tableCellStyle", {}).update({"rowSpan": rs, "columnSpan": cs})
        for r in range(r0, r0 + rs):
            for c in range(c0, c0 + cs):
                if (r, c) == (r0, c0):
                    continue
                cell = tbl["tableRows"][r]["tableCells"][c]
                extra = self._extract_text(
                    cell["content"], cell["startIndex"] + 1, cell["endIndex"] - 1
                )
                if extra:
                    cur = self._extract_text(
                        anchor["content"], anchor["startIndex"] + 1, anchor["endIndex"] - 1
                    )
                    if not cur and len(anchor["content"]) == 1:
                        anchor["content"][0]["paragraph"]["elements"] = [_run(extra + "\n")]
                    else:
                        p = _empty_para()
                        p["paragraph"]["elements"] = [_run(extra + "\n")]
                        anchor["content"].append(p)
                cell["content"] = [_empty_para()]
                cell.setdefault("tableCellStyle", {}).update({"rowSpan": 1, "columnSpan": 1})

    def _op_unmerge_table_cells(self, req: D) -> None:
        tbl, r0, c0, rs, cs = self._table_range(req.get("tableRange"))
        for r in range(r0, r0 + rs):
            for c in range(c0, c0 + cs):
                tbl["tableRows"][r]["tableCells"][c].setdefault("tableCellStyle", {}).update(
                    {"rowSpan": 1, "columnSpan": 1}
                )

    def _op_update_table_cell_style(self, req: D) -> None:
        style = req.get("tableCellStyle")
        has_tr = req.get("tableRange") is not None
        has_ts = req.get("tableStartLocation") is not None
        if not isinstance(style, dict) or has_tr == has_ts:
            raise ToolError(
                "updateTableCellStyle needs tableCellStyle and tableRange XOR tableStartLocation."
            )
        if has_tr:
            tbl, r0, c0, rs, cs = self._table_range(req["tableRange"])
        else:
            _, _, tbl = self._table(req["tableStartLocation"])
            r0, c0, rs, cs = 0, 0, tbl["rows"], tbl["columns"]
        for r in range(r0, r0 + rs):
            for c in range(c0, c0 + cs):
                cell_st = tbl["tableRows"][r]["tableCells"][c].setdefault("tableCellStyle", {})
                _apply_mask(cell_st, style, req.get("fields"))

    def _op_update_table_column_properties(self, req: D) -> None:
        if not isinstance(req.get("tableColumnProperties"), dict):
            raise ToolError("updateTableColumnProperties requires tableColumnProperties.")
        _, _, tbl = self._table(req.get("tableStartLocation"))
        cprops = tbl.setdefault("tableStyle", {}).setdefault("tableColumnProperties", [])
        while len(cprops) < tbl["columns"]:
            cprops.append({"widthType": "EVENLY_DISTRIBUTED"})
        for idx in req.get("columnIndices") or range(tbl["columns"]):
            if not (_is_int(idx) and 0 <= idx < tbl["columns"]):
                raise ToolError(f"Invalid column index: {idx}")
            _apply_mask(cprops[idx], req["tableColumnProperties"], req.get("fields"))

    def _op_update_table_row_style(self, req: D) -> None:
        if not isinstance(req.get("tableRowStyle"), dict):
            raise ToolError("updateTableRowStyle requires tableRowStyle.")
        _, _, tbl = self._table(req.get("tableStartLocation"))
        for idx in req.get("rowIndices") or range(tbl["rows"]):
            if not (_is_int(idx) and 0 <= idx < tbl["rows"]):
                raise ToolError(f"Invalid row index: {idx}")
            row_st = tbl["tableRows"][idx].setdefault("tableRowStyle", {})
            _apply_mask(row_st, req["tableRowStyle"], req.get("fields"))

    def _op_pin_table_header_rows(self, req: D) -> None:
        count = req.get("pinnedHeaderRowsCount")
        _, _, tbl = self._table(req.get("tableStartLocation"))
        if not (_is_int(count) and 0 <= count <= tbl["rows"]):
            raise ToolError(f"Invalid pinnedHeaderRowsCount: {count}")
        tbl.setdefault("tableStyle", {})["pinnedHeaderRowsCount"] = count
        for i, row in enumerate(tbl["tableRows"]):
            row.setdefault("tableRowStyle", {})["tableHeader"] = i < count

    def _op_create_named_range(self, req: D) -> D:
        name = req.get("name")
        if not isinstance(name, str) or not (1 <= len(name) <= 256):
            raise ToolError("createNamedRange requires name (1-256 chars).")
        tab, _, start, end, seg_id = self._rng(req.get("range"))
        nrid = self.world.id_mint.docs_object_id(self.world.id_mint.next_key("nr"))
        norm = drop_none({"startIndex": start, "endIndex": end, "segmentId": seg_id or None})
        bucket = tab.setdefault("namedRanges", {}).setdefault(
            name, {"name": name, "namedRanges": []}
        )
        bucket["namedRanges"].append({"namedRangeId": nrid, "name": name, "ranges": [norm]})
        return {"createNamedRange": {"namedRangeId": nrid}}

    def _op_delete_named_range(self, req: D) -> None:
        nr_id, name = req.get("namedRangeId"), req.get("name")
        if bool(nr_id) == bool(name):
            raise ToolError("deleteNamedRange requires namedRangeId XOR name.")
        tab_ids = (req.get("tabsCriteria") or {}).get("tabIds")
        removed = 0
        for tab in self.doc["tabs"]:
            if tab_ids and tab["tabId"] not in tab_ids:
                continue
            nr_map = tab.get("namedRanges", {})
            if name:
                removed += len(nr_map.pop(name, {}).get("namedRanges", []))
            else:
                for k in list(nr_map):
                    before = nr_map[k].get("namedRanges", [])
                    after = [e for e in before if e.get("namedRangeId") != nr_id]
                    removed += len(before) - len(after)
                    if after:
                        nr_map[k]["namedRanges"] = after
                    else:
                        del nr_map[k]
        if not removed:
            raise ToolError(f"Named range not found: {nr_id or name}")

    def _op_replace_named_range_content(self, req: D) -> None:
        text, nr_id, nr_name = req.get("text"), req.get("namedRangeId"), req.get("namedRangeName")
        if not isinstance(text, str) or bool(nr_id) == bool(nr_name):
            raise ToolError(
                "replaceNamedRangeContent needs text and namedRangeId XOR namedRangeName."
            )
        tab_ids = (req.get("tabsCriteria") or {}).get("tabIds")
        targets = [
            (tab, r)
            for tab in self.doc["tabs"]
            if not tab_ids or tab["tabId"] in tab_ids
            for k, bucket in tab.get("namedRanges", {}).items()
            for entry in bucket.get("namedRanges", [])
            if (nr_name and k == nr_name) or (nr_id and entry.get("namedRangeId") == nr_id)
            for r in entry.get("ranges", [])
        ]
        if not targets:
            raise ToolError(f"Named range not found: {nr_id or nr_name}")
        for tab, r in sorted(targets, key=lambda item: item[1]["startIndex"], reverse=True):
            seg_id = r.get("segmentId") or ""
            _, els, _ = self._seg(tab["tabId"], seg_id or None)
            s, e = r["startIndex"], r["endIndex"]
            self._replace_span(tab, els, seg_id, s, e, text, skip=r)
            if text:
                r["startIndex"], r["endIndex"] = s, s + _u16_len(text)

    def _create_hf(self, req: D, kind: str) -> D:
        hf_type = req.get("type")
        if hf_type not in _HF_TYPES:
            raise ToolError(f"Invalid {kind} type: {hf_type!r}")
        cap, bucket, id_field = kind.capitalize(), f"{kind}s", f"{kind}Id"
        loc = req.get("sectionBreakLocation")
        tab = self._tab(loc.get("tabId") if isinstance(loc, dict) else None)
        style_key = f"default{cap}Id" if hf_type == "DEFAULT" else f"firstPage{cap}Id"
        target_style = tab.setdefault("documentStyle", {})
        if isinstance(loc, dict) and loc.get("index"):
            sb = next(
                (
                    el
                    for el in _seg_list(tab["body"])
                    if "sectionBreak" in el and el["startIndex"] == loc["index"]
                ),
                None,
            )
            if sb is None:
                raise ToolError(f"No section break at index {loc['index']}.")
            target_style = sb["sectionBreak"].setdefault("sectionStyle", {})
        if target_style.get(style_key) in tab.get(bucket, {}):
            raise ToolError(f"A {hf_type} {kind} already exists for this section.")
        hf_id = self.world.id_mint.docs_object_id(self.world.id_mint.next_key(kind))
        tab.setdefault(bucket, {})[hf_id] = {id_field: hf_id, "content": [_empty_para()]}
        target_style[style_key] = hf_id
        return {f"create{cap}": {id_field: hf_id}}

    def _delete_hf(self, req: D, kind: str) -> None:
        cap, bucket, id_field = kind.capitalize(), f"{kind}s", f"{kind}Id"
        hf_id, tab = req.get(id_field), self._tab(req.get("tabId"))
        if not isinstance(hf_id, str) or hf_id not in tab.get(bucket, {}):
            raise ToolError(f"{cap} not found: {hf_id}")
        del tab[bucket][hf_id]
        for key in (f"default{cap}Id", f"firstPage{cap}Id"):
            if tab.get("documentStyle", {}).get(key) == hf_id:
                del tab["documentStyle"][key]
            for el in _seg_list(tab["body"]):
                ss = el.get("sectionBreak", {}).get("sectionStyle", {})
                if ss.get(key) == hf_id:
                    del ss[key]

    def _op_create_footnote(self, req: D) -> D:
        tab, els, idx, seg_id, _ = self._loc(req, body_only=True)
        fn_id = self.world.id_mint.docs_object_id(self.world.id_mint.next_key("footnote"))
        num = str(len(tab.get("footnotes", {})) + 1)
        ref = {"footnoteReference": {"footnoteId": fn_id, "footnoteNumber": num}}
        self._insert_inline(tab, els, idx, ref, seg_id)
        tab.setdefault("footnotes", {})[fn_id] = {"footnoteId": fn_id, "content": [_empty_para()]}
        return {"createFootnote": {"footnoteId": fn_id}}

    def _op_add_document_tab(self, req: D) -> D:
        props = req.get("tabProperties") or {}
        if not isinstance(props, dict):
            raise ToolError("addDocumentTab.tabProperties must be an object.")
        tabs = self.doc["tabs"]
        tid = props.get("tabId") or self.world.id_mint.docs_tab_id(
            self.world.id_mint.next_key("tab")
        )
        if any(t["tabId"] == tid for t in tabs):
            raise ToolError(f"Duplicate tabId: {tid}")
        pid = props.get("parentTabId")
        if pid and not any(t["tabId"] == pid for t in tabs):
            raise ToolError(f"Parent tab not found: {pid}")
        idx = props.get("index", len(tabs))
        if not (_is_int(idx) and 0 <= idx <= len(tabs)):
            raise ToolError(f"Invalid tab index: {idx}")
        tab: D = {
            "tabId": tid,
            "title": props.get("title") or f"Tab {len(tabs) + 1}",
            "index": idx,
            "body": [
                {"startIndex": 0, "endIndex": 1, "sectionBreak": {"sectionStyle": {}}},
                _empty_para(),
            ],
            **{k: {} for k in _TAB_BUCKETS},
            **{k: props[k] for k in ("parentTabId", "iconEmoji") if props.get(k)},
        }
        tabs.insert(idx, tab)
        return {"addDocumentTab": {"tabProperties": _tab_props(tab, idx)}}

    def _op_delete_tab(self, req: D) -> None:
        tabs, tid = self.doc["tabs"], req.get("tabId")
        if len(tabs) <= 1:
            raise ToolError("Cannot delete the last remaining tab in a document.")
        if (pos := next((i for i, t in enumerate(tabs) if t["tabId"] == tid), None)) is None:
            raise ToolError(f"Tab not found: {tid}")
        del tabs[pos]
        for tab in tabs:
            if tab.get("parentTabId") == tid:
                tab.pop("parentTabId", None)

    def _op_update_document_tab_properties(self, req: D) -> None:
        props = req.get("tabProperties")
        if not isinstance(props, dict) or not props.get("tabId"):
            raise ToolError("updateDocumentTabProperties requires tabProperties.tabId.")
        tabs = self.doc["tabs"]
        if (
            pos := next((i for i, t in enumerate(tabs) if t["tabId"] == props["tabId"]), None)
        ) is None:
            raise ToolError(f"Tab not found: {props['tabId']}")
        pid = props.get("parentTabId")
        if pid and (pid == props["tabId"] or not any(t["tabId"] == pid for t in tabs)):
            raise ToolError(f"Invalid parentTabId: {pid}")
        updatable = {k: props[k] for k in ("title", "parentTabId", "iconEmoji") if k in props}
        _apply_mask(tabs[pos], updatable, req.get("fields"))
        tokens = {t.strip() for t in str(req.get("fields", "")).split(",")}
        if ("index" in tokens or "*" in tokens) and "index" in props:
            new_idx = props["index"]
            if not (_is_int(new_idx) and 0 <= new_idx < len(tabs)):
                raise ToolError(f"Invalid tab index: {new_idx}")
            tabs.insert(new_idx, tabs.pop(pos))

    def _op_update_document_style(self, req: D) -> None:
        if not isinstance(req.get("documentStyle"), dict):
            raise ToolError("updateDocumentStyle requires documentStyle.")
        target = self._tab(req.get("tabId")).setdefault("documentStyle", {})
        _apply_mask(target, req["documentStyle"], req.get("fields"))

    def _op_update_section_style(self, req: D) -> None:
        if not isinstance(req.get("sectionStyle"), dict):
            raise ToolError("updateSectionStyle requires sectionStyle.")
        _, body, start, end, _ = self._rng(req.get("range"), allow_empty=True, body_only=True)
        breaks = [el for el in body if "sectionBreak" in el]
        for i, sb in enumerate(breaks):
            sec_end = breaks[i + 1]["startIndex"] if i + 1 < len(breaks) else body[-1]["endIndex"]
            if sb["startIndex"] <= end and sec_end > start:
                ss = sb["sectionBreak"].setdefault("sectionStyle", {})
                _apply_mask(ss, req["sectionStyle"], req.get("fields"))

    def _op_insert_comment(self, req: D) -> D:
        content = req.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ToolError("insertComment requires non-empty content.")
        tab, els, start, end, seg_id = self._rng(req.get("range"))
        me = self.world.self_person()
        cid = self.world.id_mint.drive_comment_id(self.world.id_mint.next_key("comment"))
        anchor = drop_none(
            {
                "tabId": tab["tabId"],
                "segmentId": seg_id or None,
                "startIndex": start,
                "endIndex": end,
            }
        )
        self.comments.append(
            DriveCommentThread(
                id=cid,
                author_email=me.email,
                author_name=me.name,
                content=content,
                created_time=_PENDING_TS,
                modified_time=_PENDING_TS,
                status="OPEN",
                quoted_content=self._extract_text(els, start, end) or None,
                anchor=json.dumps(anchor),
                assignee_email=req.get("assigneeEmailAddress") or None,
            )
        )
        return {"insertComment": {"commentId": cid}}

    def _op_add_comment_reply(self, req: D) -> D:
        thread, post = self._comment_thread(req), req.get("post")
        if not isinstance(post, dict):
            raise ToolError("addCommentReply requires object 'post'.")
        action = post.get("commentAction", "NO_COMMENT_ACTION_CHANGE")
        if action not in _COMMENT_ACTIONS:
            raise ToolError(f"Invalid commentAction: {action!r}")
        content = post.get("content", "")
        if action == "NO_COMMENT_ACTION_CHANGE" and (
            not isinstance(content, str) or not content.strip()
        ):
            raise ToolError("addCommentReply requires post.content unless resolving or reopening.")
        me = self.world.self_person()
        pid = self.world.id_mint.drive_reply_id(self.world.id_mint.next_key("reply"))
        thread.replies.append(
            DriveCommentReply(
                id=pid,
                author_email=me.email,
                author_name=me.name,
                content=content,
                created_time=_PENDING_TS,
                modified_time=_PENDING_TS,
                action=action.lower() if action in ("RESOLVE", "REOPEN") else None,
            )
        )
        if action in ("RESOLVE", "REOPEN"):
            thread.status = "RESOLVED" if action == "RESOLVE" else "OPEN"
        if post.get("assigneeEmail"):
            thread.assignee_email = post["assigneeEmail"]
        thread.modified_time = _PENDING_TS
        return {"addCommentReply": {"postId": pid}}

    def _op_update_comment_post(self, req: D) -> None:
        thread, pid, content = self._comment_thread(req), req.get("postId"), req.get("content")
        if not isinstance(pid, str) or not isinstance(content, str):
            raise ToolError("updateCommentPost requires postId and content.")
        if pid == thread.id:
            thread.content, thread.modified_time = content, _PENDING_TS
            return
        if (reply := next((r for r in thread.replies if r.id == pid), None)) is None:
            raise ToolError(f"Comment post not found: {pid}")
        reply.content, reply.modified_time, thread.modified_time = content, _PENDING_TS, _PENDING_TS

    def _op_delete_comment(self, req: D) -> None:
        cid = req.get("commentId")
        if (pos := next((i for i, t in enumerate(self.comments) if t.id == cid), None)) is None:
            raise ToolError(f"Comment thread not found: {cid}")
        del self.comments[pos]

    def _op_delete_comment_reply(self, req: D) -> None:
        thread, pid = self._comment_thread(req), req.get("postId")
        if (pos := next((i for i, r in enumerate(thread.replies) if r.id == pid), None)) is None:
            raise ToolError(f"Comment reply not found: {pid}")
        del thread.replies[pos]
        thread.modified_time = _PENDING_TS

    def apply(self, op_name: str, payload: D) -> D:
        if not op_name or "_" in op_name or not op_name[0].islower():
            raise ToolError(f"Unsupported Docs request: {op_name}")
        if op_name in ("createHeader", "createFooter"):
            return self._create_hf(payload, "header" if op_name == "createHeader" else "footer")
        if op_name in ("deleteHeader", "deleteFooter"):
            self._delete_hf(payload, "header" if op_name == "deleteHeader" else "footer")
            return {}
        snake = re.sub(r"([A-Z])", r"_\1", op_name).lower()
        method = getattr(self, f"_op_{snake}", None)
        if method is None:
            raise ToolError(f"Unsupported Docs request: {op_name}")
        return method(payload) or {}


def _serialize_tab_body(tab: D) -> D:
    out: D = {"body": {"content": _seg_list(tab["body"])}}
    for key in (*_TAB_BUCKETS, "inlineObjects"):
        if tab.get(key):
            out[key] = tab[key]
    return out


def _serialize_post(post: DriveCommentThread | DriveCommentReply) -> D:
    return drop_none(
        {
            "postId": post.id,
            "author": {"displayName": post.author_name, "emailAddress": post.author_email},
            "content": post.content,
            "createdTime": post.created_time,
            "modifiedTime": post.modified_time,
            "action": getattr(post, "action", None),
        }
    )


def _serialize_comments(threads: list[DriveCommentThread]) -> list[D]:
    return [
        drop_none(
            {
                "commentId": t.id,
                "status": t.status,
                "resolved": t.status == "RESOLVED",
                "quotedContent": t.quoted_content,
                "anchor": t.anchor,
                "assigneeEmailAddress": t.assignee_email,
                "posts": [_serialize_post(t), *(_serialize_post(r) for r in t.replies)],
            }
        )
        for t in threads
    ]


def read_doc(world: Any, args: D) -> D:
    """Return the structured Google Docs JSON representation without mutating state."""
    ws = require_world(world)
    record = require_file(ws, args["documentId"], expected_mime=MIME_DOC)
    doc_copy = copy.deepcopy(_ensure_doc_state(ws, record))
    _reindex_doc(doc_copy)
    tabs = doc_copy.get("tabs", [])
    content: D = {
        "documentId": record.id,
        "title": record.title,
        "revisionId": doc_copy["revisionId"],
    }
    if len(tabs) == 1:
        content.update(_serialize_tab_body(tabs[0]))
        content["tabs"] = [{"tabProperties": _tab_props(tabs[0], 0)}]
    else:
        content["tabs"] = [
            {"tabProperties": _tab_props(t, i), "documentTab": _serialize_tab_body(t)}
            for i, t in enumerate(tabs)
        ]
    if args.get("commentsIncluded"):
        content["comments"] = _serialize_comments(record.comment_threads)
    return {"content": _strip_none(content)}


def update_doc(world: Any, args: D) -> D:
    """Atomically execute a batch of Google Docs requests with copy-on-write rollback."""
    ws = require_world(world)
    record = require_writable_file(ws, args["documentId"], expected_mime=MIME_DOC)
    me = ws.self_person()
    if record.owner_email.lower() != me.email.lower():
        perm = next(
            (p for p in record.permissions if (p.email_address or "").lower() == me.email.lower()),
            None,
        )
        if perm is not None and perm.role == "READER":
            raise ToolError(f"Permission denied: caller has READER access on {record.id}.")

    base_doc = _ensure_doc_state(ws, record)
    current_rev = base_doc["revisionId"]
    wc = args.get("writeControl") or {}
    if wc.get("requiredRevisionId") and wc.get("targetRevisionId"):
        raise ToolError("Only one of requiredRevisionId or targetRevisionId may be set.")
    if wc.get("requiredRevisionId") and wc["requiredRevisionId"] != current_rev:
        raise ToolError(f"Revision mismatch: {wc['requiredRevisionId']!r} != {current_rev!r}.")
    if wc.get("writeMode") == "SUGGEST":
        raise ToolError("Unsupported Docs writeMode: SUGGEST.")

    requests = args.get("requests") or []
    if not requests:
        return {"replies": [], "writeControl": {"requiredRevisionId": current_rev}}

    working_doc = copy.deepcopy(base_doc)
    working_comments = copy.deepcopy(record.comment_threads)
    _reindex_doc(working_doc)
    before_doc = copy.deepcopy(working_doc)
    before_comments = copy.deepcopy(working_comments)
    editor = _DocEditor(working_doc, working_comments, ws)
    replies: list[D] = []
    for idx, req in enumerate(requests):
        if not isinstance(req, dict) or len(req) != 1:
            raise ToolError(f"Request #{idx} must contain exactly one operation key.")
        op_name, payload = next(iter(req.items()))
        if not isinstance(payload, dict):
            raise ToolError(f"Request #{idx} ({op_name}) payload must be an object.")
        replies.append(editor.apply(op_name, payload))
        _reindex_doc(working_doc)

    doc_changed = working_doc != before_doc
    comments_changed = working_comments != before_comments
    cur_rev = str(working_doc.get("revisionId") or "")
    if not doc_changed and not comments_changed:
        return {"replies": _strip_none(replies), "writeControl": {"requiredRevisionId": cur_rev}}

    if not doc_changed:
        now = ws.tick_iso()
        for t in working_comments:
            for post in (t, *t.replies):
                if post.created_time == _PENDING_TS:
                    post.created_time = now
                if post.modified_time == _PENDING_TS:
                    post.modified_time = now
        record.comment_threads = working_comments
        record.etag = ws.id_mint.etag(f"{record.id}:{now}:{ws.clock_seq}")
        return {"replies": _strip_none(replies), "writeControl": {"requiredRevisionId": cur_rev}}

    now = touch_file(ws, record)
    for t in working_comments:
        for post in (t, *t.replies):
            if post.created_time == _PENDING_TS:
                post.created_time = now
            if post.modified_time == _PENDING_TS:
                post.modified_time = now

    new_rev = ws.id_mint.drive_revision_id(ws.id_mint.next_key(f"rev:{record.id}"))
    working_doc["revisionId"], working_doc["title"] = new_rev, record.title
    record.doc_state, record.comment_threads = working_doc, working_comments
    record.revisions.append(
        DriveRevision(
            id=new_rev,
            modified_time=now,
            modifier_email=me.email,
            modifier_name=me.name,
            mime_type=record.mime_type,
            file_size=len(json.dumps(working_doc, ensure_ascii=False).encode("utf-8")),
            doc_snapshot=copy.deepcopy(working_doc),
        )
    )
    return {"replies": _strip_none(replies), "writeControl": {"requiredRevisionId": new_rev}}


HANDLERS: dict[str, Handler] = {
    "read_doc": read_doc,
    "update_doc": update_doc,
}
