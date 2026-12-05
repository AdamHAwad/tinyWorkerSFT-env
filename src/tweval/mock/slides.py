"""Mock MCP handlers for the official Google Slides MCP server (4 tools)."""

from __future__ import annotations

import copy
import math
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
    MIME_SLIDES,
    DriveCommentReply,
    DriveCommentThread,
    DriveRevision,
    WorkspaceFile,
    WorkspaceState,
)

_OBJ_ID_RE = re.compile(r"^[a-zA-Z0-9_:-]{5,50}$")
_MASK_TOK_RE = re.compile(r"\s*(?:([A-Za-z0-9_*]+)|([.,()])|(\S))")
_DEFAULT_PAGE_SIZE = {
    "width": {"magnitude": 9144000, "unit": "EMU"},
    "height": {"magnitude": 5143500, "unit": "EMU"},
}
_THUMB_WIDTHS = {
    "THUMBNAIL_SIZE_UNSPECIFIED": 1600,
    "LARGE": 1600,
    "MEDIUM": 800,
    "SMALL": 200,
    "WIDTH2000_PX": 2000,
}
_LAYOUT_PHS: dict[str, tuple[tuple[str, int], ...]] = {
    "PREDEFINED_LAYOUT_UNSPECIFIED": (),
    "BLANK": (),
    "TITLE": (("CENTERED_TITLE", 0), ("SUBTITLE", 0)),
    "TITLE_AND_BODY": (("TITLE", 0), ("BODY", 0)),
    "TITLE_ONLY": (("TITLE", 0),),
    "SECTION_HEADER": (("TITLE", 0), ("BODY", 0)),
    "SECTION_TITLE_AND_DESCRIPTION": (("TITLE", 0), ("SUBTITLE", 0), ("BODY", 0)),
    "ONE_COLUMN_TEXT": (("TITLE", 0), ("BODY", 0)),
    "MAIN_POINT": (("TITLE", 0),),
    "BIG_NUMBER": (("TITLE", 0), ("BODY", 0)),
    "TITLE_AND_TWO_COLUMNS": (("TITLE", 0), ("BODY", 0), ("BODY", 1)),
    "CAPTION_ONLY": (("BODY", 0),),
}
_LINE_CATS = frozenset({"STRAIGHT", "BENT", "CURVED"})
_COMMENT_OPS = frozenset(
    {"insertComment", "addCommentReply", "updateCommentPost", "deleteComment", "deleteCommentReply"}
)
_EXOTIC_OPS = frozenset(
    {
        "createVideo",
        "updateVideoProperties",
        "createAudio",
        "updateAudioProperties",
        "createSheetsChart",
        "refreshSheetsChart",
        "replaceAllShapesWithSheetsChart",
        "replaceAllShapesWithImage",
        "replaceImage",
        "updateImageProperties",
        "updateLineProperties",
        "updateLineCategory",
        "updatePageElementAltText",
        "updatePageElementsZOrder",
        "updateTableBorderProperties",
        "updateTableColumnProperties",
        "updateTableRowProperties",
        "mergeTableCells",
        "unmergeTableCells",
    }
)


# --- Recursive-descent Google FieldMask parser & projector ---


def _parse_fields(fields: list[str]) -> dict[str, Any]:
    text = ",".join(p.strip() for p in fields if p.strip())
    if not text:
        return {"*": True}
    toks: list[str] = []
    for m in _MASK_TOK_RE.finditer(text):
        if m.group(3):
            raise ToolError(f"Invalid fields mask character {m.group(3)!r}: {text!r}")
        toks.append(m.group(1) or m.group(2))
    pos, n = 0, len(toks)

    def merge(dst: dict[str, Any], src: dict[str, Any]) -> None:
        for k, v in src.items():
            if v is True or dst.get(k) is True:
                dst[k] = True
            elif k in dst:
                merge(dst[k], v)
            else:
                dst[k] = v

    def group(end: str | None) -> dict[str, Any]:
        nonlocal pos
        tree: dict[str, Any] = {}
        while pos < n and toks[pos] != end:
            path: list[str] = []
            while True:
                if pos >= n or toks[pos] in ".,()":
                    raise ToolError(f"Invalid fields mask: {text!r}")
                path.append(toks[pos])
                pos += 1
                if pos < n and toks[pos] == ".":
                    pos += 1
                    continue
                break
            sub: Any = True
            if pos < n and toks[pos] == "(":
                pos += 1
                sub = group(")")
                if pos >= n or toks[pos] != ")" or not sub:
                    raise ToolError(f"Invalid fields mask parentheses: {text!r}")
                pos += 1
            node: Any = sub
            for seg in reversed(path):
                node = {seg: node}
            merge(tree, node)
            if pos < n and toks[pos] == ",":
                pos += 1
                if pos >= n or toks[pos] == end:
                    raise ToolError(f"Trailing comma in fields mask: {text!r}")
                continue
            break
        return tree

    parsed = group(None)
    if pos != n or not parsed:
        raise ToolError(f"Invalid fields mask: {text!r}")
    return parsed


def _project(val: Any, tree: Any) -> Any:
    if tree is True or (isinstance(tree, dict) and tree.get("*") is True):
        return copy.deepcopy(val)
    if isinstance(val, list):
        out_l = []
        for item in val:
            sub = _project(item, tree)
            if not (isinstance(item, dict) and isinstance(sub, dict) and not sub):
                out_l.append(sub)
        return out_l
    if isinstance(val, dict) and isinstance(tree, dict):
        out: dict[str, Any] = {}
        for k, sub_tree in tree.items():
            if k in val:
                sub = _project(val[k], sub_tree)
                if sub_tree is True or not (isinstance(sub, dict) and not sub):
                    out[k] = sub
        return out
    return copy.deepcopy(val)


# --- General helpers & UTF-16 text engine ---


def _strip_nones(val: Any) -> Any:
    if isinstance(val, dict):
        return {k: _strip_nones(v) for k, v in val.items() if v is not None}
    if isinstance(val, list):
        return [_strip_nones(v) for v in val if v is not None]
    return val


def _req_int(val: Any, lo: int, hi: int, name: str) -> int:
    if not isinstance(val, int) or isinstance(val, bool) or not (lo <= val <= hi):
        raise ToolError(f"Invalid {name}: {val!r} (expected int in [{lo}, {hi}]).")
    return val


def _req_str(val: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(val, str) or (not allow_empty and not val.strip()):
        raise ToolError(f"Missing or invalid {name}.")
    return val


def _apply_mask(target: dict[str, Any], src: dict[str, Any], fields: Any) -> None:
    tokens = [t.strip() for t in _req_str(fields, "fields").split(",") if t.strip()]
    if "*" in tokens:
        target.update({k: copy.deepcopy(v) for k, v in src.items()})
        return
    for tok in tokens:
        parts, cur, found = tok.split("."), src, True
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                found = False
                break
        dst: Any = target
        for p in parts[:-1]:
            dst = dst.setdefault(p, {}) if found else dst.get(p)
            if not isinstance(dst, dict):
                dst = None
                break
        if dst is not None:
            if found:
                dst[parts[-1]] = copy.deepcopy(cur)
            else:
                dst.pop(parts[-1], None)


def _u16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _u16_to_py(s: str, u16: int) -> int:
    if u16 < 0:
        raise ToolError(f"Text index {u16} cannot be negative.")
    acc = 0
    for idx, ch in enumerate(s):
        if acc == u16:
            return idx
        step = 2 if ord(ch) > 0xFFFF else 1
        if acc + step > u16:
            raise ToolError(f"Text index {u16} splits a UTF-16 surrogate pair.")
        acc += step
    if acc == u16:
        return len(s)
    raise ToolError(f"Text index {u16} exceeds text length {acc}.")


def _load_text(obj: dict[str, Any]) -> tuple[list[list[Any]], list[dict[str, Any]]]:
    runs: list[list[Any]] = []
    paras: list[dict[str, Any]] = []
    for elem in obj.get("textElements", []):
        if "paragraphMarker" in elem:
            pm = elem["paragraphMarker"]
            paras.append(
                {
                    "style": copy.deepcopy(pm.get("style", {})),
                    "bullet": copy.deepcopy(pm.get("bullet")),
                }
            )
        elif "textRun" in elem and elem["textRun"].get("content"):
            tr = elem["textRun"]
            runs.append([str(tr["content"]), copy.deepcopy(tr.get("style", {}))])
    if not runs:
        runs = [["\n", {}]]
    elif not runs[-1][0].endswith("\n"):
        runs[-1][0] += "\n"
    n_paras = sum(r[0].count("\n") for r in runs)
    paras.extend({"style": {}, "bullet": None} for _ in range(max(0, n_paras - len(paras))))
    return runs, paras[:n_paras]


def _pack_text(runs: list[list[Any]], paras: list[dict[str, Any]]) -> dict[str, Any]:
    merged: list[list[Any]] = []
    for text, style in runs:
        if text:
            if merged and merged[-1][1] == style:
                merged[-1][0] += text
            else:
                merged.append([text, style])
    if not merged:
        merged = [["\n", {}]]
    elif not merged[-1][0].endswith("\n"):
        merged[-1][0] += "\n"
    p_runs: list[list[list[Any]]] = [[]]
    for text, style in merged:
        parts = text.split("\n")
        for i, part in enumerate(parts):
            frag = part + ("\n" if i < len(parts) - 1 else "")
            if frag:
                p_runs[-1].append([frag, style])
            if i < len(parts) - 1:
                p_runs.append([])
    if p_runs and not p_runs[-1]:
        p_runs.pop()
    paras.extend({"style": {}, "bullet": None} for _ in range(max(0, len(p_runs) - len(paras))))
    elems, cur = [], 0
    for pi, pr in enumerate(p_runs):
        plen = sum(_u16_len(r[0]) for r in pr)
        pm = drop_none({"style": paras[pi]["style"] or None, "bullet": paras[pi]["bullet"]})
        elems.append({"startIndex": cur, "endIndex": cur + plen, "paragraphMarker": pm})
        for frag, style in pr:
            rlen = _u16_len(frag)
            elems.append(
                {
                    "startIndex": cur,
                    "endIndex": cur + rlen,
                    "textRun": drop_none({"content": frag, "style": style or None}),
                }
            )
            cur += rlen
    return {"textElements": elems}


def _split_runs(runs: list[list[Any]], pos: int) -> int:
    acc = 0
    for i, (text, style) in enumerate(runs):
        end = acc + len(text)
        if pos == acc:
            return i
        if acc < pos < end:
            cut = pos - acc
            runs[i : i + 1] = [
                [text[:cut], copy.deepcopy(style)],
                [text[cut:], copy.deepcopy(style)],
            ]
            return i + 1
        acc = end
    return len(runs)


def _splice(
    runs: list[list[Any]], paras: list[dict[str, Any]], full: str, s: int, e: int, repl: str
) -> str:
    pi, old_nl, new_nl = full[:s].count("\n"), full[s:e].count("\n"), repl.count("\n")
    rs = _split_runs(runs, s)
    re_i = _split_runs(runs, e)
    src_i = rs if rs < re_i else max(0, rs - 1)
    style = copy.deepcopy(runs[src_i][1]) if runs and src_i < len(runs) else {}
    runs[rs:re_i] = [[repl, style]] if repl else []
    for _ in range(old_nl):
        if pi + 1 < len(paras):
            paras.pop(pi + 1)
    if new_nl:
        base = copy.deepcopy(paras[min(pi, len(paras) - 1)])
        for _ in range(new_nl):
            paras.insert(pi + 1, copy.deepcopy(base))
    return full[:s] + repl + full[e:]


def _text_range(full: str, tr: dict[str, Any] | None, *, delete: bool = False) -> tuple[int, int]:
    total = _u16_len(full)
    max_del = max(0, total - 1)
    rtype = (tr or {}).get("type", "ALL")
    if not tr or rtype in ("ALL", "RANGE_TYPE_UNSPECIFIED"):
        return (0, _u16_to_py(full, max_del) if delete else len(full))
    if rtype == "FROM_START_INDEX":
        end_u16 = max_del if delete else total
        s = _req_int(tr.get("startIndex"), 0, end_u16, "startIndex")
        return (_u16_to_py(full, s), _u16_to_py(full, end_u16))
    if rtype == "FIXED_RANGE":
        s = _req_int(tr.get("startIndex"), 0, total, "startIndex")
        e = _req_int(tr.get("endIndex"), s + 1, total, "endIndex")
        return (_u16_to_py(full, s), _u16_to_py(full, max(s, min(e, max_del)) if delete else e))
    raise ToolError(f"Unknown textRange type: {rtype!r}")


def _para_idxs(full: str, s: int, e: int) -> list[int]:
    spans, cur = [], 0
    for i, ch in enumerate(full):
        if ch == "\n":
            spans.append((cur, i + 1))
            cur = i + 1
    if s == e:
        return [i for i, (a, b) in enumerate(spans) if a <= s < b] or (
            [len(spans) - 1] if spans else []
        )
    return [i for i, (a, b) in enumerate(spans) if a < e and b > s]


# --- State indexing, IDs & serialization ---


def _notes_of(slide: dict[str, Any]) -> dict[str, Any]:
    notes = slide.get("notesPage") or slide.get("slideProperties", {}).get("notesPage")
    return (
        notes
        if isinstance(notes, dict)
        else {
            "objectId": f"{slide['objectId']}_notes",
            "speakerNotesObjectId": "",
            "pageElements": [],
        }
    )


def _iter_elems(elements: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for el in elements:
        yield el
        if isinstance(el.get("elementGroup"), dict):
            yield from _iter_elems(el["elementGroup"].get("children", []))


def _all_ids(obj: Any) -> set[str]:
    ids: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("objectId", "speakerNotesObjectId") and isinstance(v, str) and v:
                ids.add(v)
            else:
                ids.update(_all_ids(v))
    elif isinstance(obj, list):
        for item in obj:
            ids.update(_all_ids(item))
    return ids


def _alloc_id(w: WorkspaceState, existing: set[str], supplied: Any, prefix: str) -> str:
    if supplied is not None:
        if not isinstance(supplied, str) or not _OBJ_ID_RE.match(supplied):
            raise ToolError(f"Invalid objectId {supplied!r}: must be 5-50 chars [a-zA-Z0-9_:-].")
        if supplied in existing:
            raise ToolError(f"Duplicate objectId: {supplied}")
        existing.add(supplied)
        return supplied
    while True:
        cand = w.id_mint.slides_object_id(w.id_mint.next_key(prefix))
        if cand not in existing:
            existing.add(cand)
            return cand


def _remap_ids(obj: Any, id_map: dict[str, str], existing: set[str], w: WorkspaceState) -> Any:
    if isinstance(obj, list):
        return [_remap_ids(x, id_map, existing, w) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out: dict[str, Any] = {}
    for k, v in obj.items():
        if k in ("objectId", "speakerNotesObjectId") and isinstance(v, str) and v:
            if v not in id_map:
                id_map[v] = _alloc_id(w, existing, None, "dup")
            out[k] = id_map[v]
        else:
            out[k] = _remap_ids(v, id_map, existing, w)
    return out


def _find_page(state: dict[str, Any], pid: str) -> tuple[str, dict[str, Any]] | None:
    for s in state.get("slides", []):
        if s.get("objectId") == pid:
            return ("slide", s)
        notes = _notes_of(s)
        if notes.get("objectId") == pid:
            return ("notes", notes)
    for kind in ("layouts", "masters"):
        for p in state.get(kind, []):
            if p.get("objectId") == pid:
                return (kind[:-1], p)
    return None


def _find_elem(state: dict[str, Any], oid: str) -> Any:
    def scan(owner: dict[str, Any], elems: list[dict[str, Any]], grouped: bool) -> Any:
        for i, el in enumerate(elems):
            if el.get("objectId") == oid:
                return (owner, elems, i, el, grouped)
            if isinstance(el.get("elementGroup"), dict):
                hit = scan(owner, el["elementGroup"].get("children", []), True)
                if hit is not None:
                    return hit
        return None

    for s in state.get("slides", []):
        for page in (s, _notes_of(s)):
            hit = scan(page, page.get("pageElements", []), False)
            if hit is not None:
                return hit
    return None


def _text_owner(state: dict[str, Any], oid: str, cell_loc: dict[str, Any] | None) -> dict[str, Any]:
    hit = _find_elem(state, oid)
    if hit is None:
        raise ToolError(f"Object not found: {oid}")
    el = hit[3]
    if cell_loc is not None:
        table = el.get("table")
        if not isinstance(table, dict):
            raise ToolError(f"Object {oid} is not a table.")
        rows = table.get("tableRows", [])
        r = _req_int(cell_loc.get("rowIndex"), 0, len(rows) - 1, "rowIndex")
        cells = rows[r].get("tableCells", [])
        c = _req_int(cell_loc.get("columnIndex"), 0, len(cells) - 1, "columnIndex")
        return cells[c].setdefault("text", {"textElements": [{"textRun": {"content": "\n"}}]})
    if not isinstance(el.get("shape"), dict):
        raise ToolError(f"Object {oid} does not support text.")
    return el["shape"].setdefault("text", {"textElements": [{"textRun": {"content": "\n"}}]})


def _make_shape(
    oid: str, stype: str = "TEXT_BOX", ph: tuple[str, int] | None = None
) -> dict[str, Any]:
    shape: dict[str, Any] = {
        "shapeType": stype,
        "text": {"textElements": [{"textRun": {"content": "\n"}}]},
    }
    if ph is not None:
        shape["placeholder"] = {"type": ph[0], "index": ph[1]}
    return {"objectId": oid, "shape": shape}


def _empty_cell(r: int, c: int) -> dict[str, Any]:
    return {
        "location": {"rowIndex": r, "columnIndex": c},
        "rowSpan": 1,
        "columnSpan": 1,
        "text": {"textElements": [{"textRun": {"content": "\n"}}]},
    }


def _ser_elem(el: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(el)
    if isinstance(out.get("shape"), dict) and "text" in out["shape"]:
        out["shape"]["text"] = _pack_text(*_load_text(out["shape"]["text"]))
    if isinstance(out.get("table"), dict):
        for row in out["table"].get("tableRows", []):
            for cell in row.get("tableCells", []):
                if "text" in cell:
                    cell["text"] = _pack_text(*_load_text(cell["text"]))
    if isinstance(out.get("elementGroup"), dict):
        out["elementGroup"]["children"] = [
            _ser_elem(c) for c in out["elementGroup"].get("children", [])
        ]
    return _strip_nones(out)


def _ser_page(kind: str, page: dict[str, Any], rev_id: str) -> dict[str, Any]:
    if kind == "notes":
        sp = str(
            page.get("speakerNotesObjectId")
            or page.get("notesProperties", {}).get("speakerNotesObjectId")
            or ""
        )
        return _strip_nones(
            {
                "objectId": page["objectId"],
                "pageType": "NOTES",
                "notesProperties": {"speakerNotesObjectId": sp},
                "pageElements": [_ser_elem(el) for el in page.get("pageElements", [])],
            }
        )
    if kind != "slide":
        return _strip_nones(copy.deepcopy(page))
    skipped = bool(page.get("isSkipped", page.get("slideProperties", {}).get("isSkipped", False)))
    sprops: dict[str, Any] = {
        "isSkipped": skipped,
        "notesPage": _ser_page("notes", _notes_of(page), rev_id),
    }
    lid = page.get("layoutObjectId") or page.get("slideProperties", {}).get("layoutObjectId")
    if lid:
        sprops["layoutObjectId"] = lid
    out: dict[str, Any] = {
        "objectId": page["objectId"],
        "pageType": page.get("pageType", "SLIDE"),
        "revisionId": page.get("revisionId", rev_id),
        "slideProperties": sprops,
        "pageElements": [_ser_elem(el) for el in page.get("pageElements", [])],
    }
    if page.get("pageProperties"):
        out["pageProperties"] = copy.deepcopy(page["pageProperties"])
    return _strip_nones(out)


def _ser_comment(t: DriveCommentThread) -> dict[str, Any]:
    posts = [
        {
            "postId": t.id,
            "author": {"displayName": t.author_name, "emailAddress": t.author_email},
            "content": t.content,
            "createdTime": t.created_time,
            "modifiedTime": t.modified_time,
        }
    ]
    for r in t.replies:
        posts.append(
            drop_none(
                {
                    "postId": r.id,
                    "author": {"displayName": r.author_name, "emailAddress": r.author_email},
                    "content": r.content,
                    "createdTime": r.created_time,
                    "modifiedTime": r.modified_time,
                    "action": r.action,
                }
            )
        )
    return drop_none(
        {
            "commentId": t.id,
            "status": t.status,
            "resolved": t.status == "RESOLVED",
            "content": t.content,
            "author": {"displayName": t.author_name, "emailAddress": t.author_email},
            "createdTime": t.created_time,
            "modifiedTime": t.modified_time,
            "anchor": t.anchor,
            "quotedContent": t.quoted_content,
            "posts": posts,
        }
    )


def _state_view(w: WorkspaceState, rec: WorkspaceFile) -> dict[str, Any]:
    if rec.slides_state is not None:
        return rec.slides_state
    _, _, default = init_native_payload(w, file_id=rec.id, title=rec.title, mime_type=MIME_SLIDES)
    assert default is not None
    return default


# --- batchUpdate operation executors ---


def _op_slide(
    w: WorkspaceState, state: dict[str, Any], op: str, req: dict[str, Any]
) -> dict[str, Any] | None:
    slides = state.setdefault("slides", [])
    if op == "createSlide":
        existing = _all_ids(state)
        sid = _alloc_id(w, existing, req.get("objectId"), "slide")
        ins = _req_int(req.get("insertionIndex", len(slides)), 0, len(slides), "insertionIndex")
        lref = req.get("slideLayoutReference") or {}
        if "predefinedLayout" in lref and "layoutId" in lref:
            raise ToolError("slideLayoutReference cannot set both predefinedLayout and layoutId.")
        phs: list[tuple[str, int]] = []
        lid: str | None = None
        if "predefinedLayout" in lref:
            if lref["predefinedLayout"] not in _LAYOUT_PHS:
                raise ToolError(f"Unknown predefinedLayout: {lref['predefinedLayout']!r}")
            phs = list(_LAYOUT_PHS[lref["predefinedLayout"]])
        elif "layoutId" in lref:
            lid = _req_str(lref["layoutId"], "layoutId")
            match = next((x for x in state.get("layouts", []) if x.get("objectId") == lid), None)
            if match is None:
                raise ToolError(f"Layout not found: {lid}")
            phs = [
                (str(ph["type"]), int(ph.get("index", 0)))
                for el in match.get("pageElements", [])
                if isinstance((ph := el.get("shape", {}).get("placeholder")), dict)
                and ph.get("type")
            ]
        ph_map: dict[tuple[str, int], str] = {}
        for item in req.get("placeholderIdMappings") or []:
            ph = item.get("layoutPlaceholder") or {}
            key = (str(ph.get("type", "")), int(ph.get("index", 0)))
            if key not in phs:
                raise ToolError(f"placeholderIdMappings references unknown placeholder {key}")
            if key in ph_map:
                raise ToolError(f"Duplicate placeholderIdMappings entry for {key}")
            ph_oid = _req_str(item.get("objectId"), "placeholderIdMappings.objectId")
            ph_map[key] = _alloc_id(w, existing, ph_oid, "ph")
        elems = [
            _make_shape(ph_map.get((t, i)) or _alloc_id(w, existing, None, "ph"), ph=(t, i))
            for t, i in phs
        ]
        nid, sp_id = _alloc_id(w, existing, None, "notes"), _alloc_id(w, existing, None, "speaker")
        slide: dict[str, Any] = {
            "objectId": sid,
            "isSkipped": False,
            "pageElements": elems,
            "notesPage": {
                "objectId": nid,
                "speakerNotesObjectId": sp_id,
                "pageElements": [_make_shape(sp_id, ph=("BODY", 0))],
            },
        }
        if lid:
            slide["layoutObjectId"] = lid
        slides.insert(ins, slide)
        return {"createSlide": {"objectId": sid}}
    if op == "deleteObject":
        oid = _req_str(req.get("objectId"), "objectId")
        for i, s in enumerate(slides):
            if s.get("objectId") == oid:
                slides.pop(i)
                return {}
        hit = _find_elem(state, oid)
        if hit is None:
            raise ToolError(f"Object not found: {oid}")
        owner_sp = hit[0].get("speakerNotesObjectId") or hit[0].get("notesProperties", {}).get(
            "speakerNotesObjectId"
        )
        if owner_sp == oid:
            raise ToolError(f"Cannot delete speaker notes placeholder: {oid}")
        hit[1].pop(hit[2])
        return {}
    if op == "duplicateObject":
        oid = _req_str(req.get("objectId"), "objectId")
        existing = _all_ids(state)
        omap = {
            str(k): _alloc_id(w, existing, v, "dup")
            for k, v in (req.get("objectIds") or {}).items()
        }
        for i, s in enumerate(slides):
            if s.get("objectId") == oid:
                cloned = _remap_ids(copy.deepcopy(s), omap, existing, w)
                slides.insert(i + 1, cloned)
                return {"duplicateObject": {"objectId": cloned["objectId"]}}
        hit = _find_elem(state, oid)
        if hit is None:
            raise ToolError(f"Object not found: {oid}")
        cloned_el = _remap_ids(copy.deepcopy(hit[3]), omap, existing, w)
        hit[1].insert(hit[2] + 1, cloned_el)
        return {"duplicateObject": {"objectId": cloned_el["objectId"]}}
    if op == "updateSlidesPosition":
        sids = req.get("slideObjectIds")
        if not isinstance(sids, list) or not sids or len(set(sids)) != len(sids):
            raise ToolError("updateSlidesPosition requires unique non-empty slideObjectIds.")
        ins = _req_int(req.get("insertionIndex"), 0, len(slides), "insertionIndex")
        by_id = {s["objectId"]: s for s in slides}
        if any(sid not in by_id for sid in sids):
            raise ToolError("Unknown slideObjectId in updateSlidesPosition.")
        mset = set(sids)
        state["slides"] = (
            [s for s in slides[:ins] if s["objectId"] not in mset]
            + [by_id[sid] for sid in sids]
            + [s for s in slides[ins:] if s["objectId"] not in mset]
        )
        return {}
    if op == "updateSlideProperties":
        props = req.get("slideProperties")
        tokens = {t.strip() for t in _req_str(req.get("fields"), "fields").split(",") if t.strip()}
        valid_fields = {"*", "isSkipped", "layoutObjectId", "masterObjectId", "notesPage"}
        unknown = tokens - valid_fields
        if not tokens or unknown:
            raise ToolError(
                f"INVALID_ARGUMENT: Unknown updateSlideProperties fields: {', '.join(sorted(unknown))}."
            )
        hit = _find_page(state, _req_str(req.get("objectId"), "objectId"))
        if hit is None or hit[0] != "slide" or not isinstance(props, dict):
            raise ToolError("Invalid updateSlideProperties request.")
        if "*" in tokens or "isSkipped" in tokens:
            hit[1]["isSkipped"] = bool(props.get("isSkipped", False))
            if isinstance(hit[1].get("slideProperties"), dict):
                hit[1]["slideProperties"]["isSkipped"] = hit[1]["isSkipped"]
        return {}
    if op == "importSlides":
        src_file = require_file(
            w,
            _req_str(req.get("sourcePresentationId"), "sourcePresentationId"),
            expected_mime=MIME_SLIDES,
        )
        src_slides = _state_view(w, src_file).get("slides", [])
        src_by_id = {s["objectId"]: s for s in src_slides}
        ins = _req_int(req.get("importIndex", len(slides)), 0, len(slides), "importIndex")
        existing = _all_ids(state)
        specs = req.get("sourceSlides") or [
            {"sourceSlideObjectId": s["objectId"]} for s in src_slides
        ]
        imported: list[str] = []
        for off, spec in enumerate(specs):
            sid = spec.get("sourceSlideObjectId")
            if sid not in src_by_id:
                raise ToolError(f"Source slide not found: {sid}")
            omap = {
                str(k): _alloc_id(w, existing, v, "imp")
                for k, v in (spec.get("destinationObjectIds") or {}).items()
            }
            cloned = _remap_ids(copy.deepcopy(src_by_id[sid]), omap, existing, w)
            slides.insert(ins + off, cloned)
            imported.append(cloned["objectId"])
        return {"importSlides": {"slideObjectIds": imported}}
    return None


def _op_text(
    w: WorkspaceState, state: dict[str, Any], op: str, req: dict[str, Any]
) -> dict[str, Any] | None:
    if op == "replaceAllText":
        repl = _req_str(req.get("replaceText"), "replaceText", allow_empty=True)
        crit = req.get("containsText")
        if not isinstance(crit, dict):
            raise ToolError("replaceAllText requires containsText.")
        needle = _req_str(crit.get("text"), "containsText.text")
        flags = 0 if crit.get("matchCase") else re.IGNORECASE
        pfilter = set(req["pageObjectIds"]) if req.get("pageObjectIds") else None
        changed = 0
        for slide in state.get("slides", []):
            notes = _notes_of(slide)
            pages = (
                [slide, notes]
                if (pfilter is None or slide["objectId"] in pfilter)
                else ([notes] if notes["objectId"] in pfilter else [])
            )
            for page in pages:
                for el in _iter_elems(page.get("pageElements", [])):
                    targets = (
                        [el["shape"]["text"]]
                        if isinstance(el.get("shape"), dict) and "text" in el["shape"]
                        else []
                    )
                    if isinstance(el.get("table"), dict):
                        targets.extend(
                            c["text"]
                            for r in el["table"].get("tableRows", [])
                            for c in r.get("tableCells", [])
                            if "text" in c
                        )
                    for txt in targets:
                        runs, paras = _load_text(txt)
                        full = "".join(r[0] for r in runs)
                        hits = list(re.finditer(re.escape(needle), full, flags=flags))
                        if hits:
                            for m in reversed(hits):
                                full = _splice(runs, paras, full, m.start(), m.end(), repl)
                            txt.clear()
                            txt.update(_pack_text(runs, paras))
                            changed += len(hits)
        return {"replaceAllText": {"occurrencesChanged": changed}}

    if op not in {
        "insertText",
        "deleteText",
        "updateTextStyle",
        "updateParagraphStyle",
        "createParagraphBullets",
        "deleteParagraphBullets",
    }:
        return None
    owner = _text_owner(state, _req_str(req.get("objectId"), "objectId"), req.get("cellLocation"))
    runs, paras = _load_text(owner)
    full = "".join(r[0] for r in runs)
    if op == "insertText":
        text = _req_str(req.get("text"), "text", allow_empty=True)
        total = _u16_len(full)
        ins = _req_int(req.get("insertionIndex", 0), 0, total, "insertionIndex")
        py = _u16_to_py(full, min(ins, max(0, total - 1)))
        _splice(runs, paras, full, py, py, text)
    elif op == "deleteText":
        s, e = _text_range(full, req.get("textRange"), delete=True)
        if s < e:
            _splice(runs, paras, full, s, e, "")
    elif op == "updateTextStyle":
        if not isinstance(req.get("style"), dict):
            raise ToolError("updateTextStyle requires style.")
        s, e = _text_range(full, req.get("textRange"))
        rs = _split_runs(runs, s)
        re_i = _split_runs(runs, e)
        for run in runs[rs:re_i]:
            _apply_mask(run[1], req["style"], req.get("fields"))
    elif op == "updateParagraphStyle":
        if not isinstance(req.get("style"), dict):
            raise ToolError("updateParagraphStyle requires style.")
        s, e = _text_range(full, req.get("textRange"))
        for pi in _para_idxs(full, s, e):
            _apply_mask(paras[pi]["style"], req["style"], req.get("fields"))
    elif op == "createParagraphBullets":
        s, e = _text_range(full, req.get("textRange"))
        preset = str(req.get("bulletPreset") or "BULLET_DISC_CIRCLE_SQUARE")
        lid = w.id_mint.slides_object_id(w.id_mint.next_key("list"))
        for pi in _para_idxs(full, s, e):
            paras[pi]["bullet"] = {"listId": lid, "nestingLevel": 0, "bulletPreset": preset}
    else:
        s, e = _text_range(full, req.get("textRange"))
        for pi in _para_idxs(full, s, e):
            paras[pi]["bullet"] = None
    owner.clear()
    owner.update(_pack_text(runs, paras))
    return {}


def _op_elem(
    w: WorkspaceState, state: dict[str, Any], op: str, req: dict[str, Any]
) -> dict[str, Any] | None:
    if op in {"createShape", "createTable", "createImage", "createLine"}:
        ep = req.get("elementProperties")
        if not isinstance(ep, dict):
            raise ToolError("elementProperties is required.")
        page_hit = _find_page(state, _req_str(ep.get("pageObjectId"), "pageObjectId"))
        if page_hit is None:
            raise ToolError(f"Page not found: {ep.get('pageObjectId')}")
        oid = _alloc_id(w, _all_ids(state), req.get("objectId"), op[6:].lower())
        el: dict[str, Any] = {
            "objectId": oid,
            **{g: copy.deepcopy(ep[g]) for g in ("size", "transform") if g in ep},
        }
        if op == "createShape":
            el.update(_make_shape(oid, _req_str(req.get("shapeType"), "shapeType")))
        elif op == "createTable":
            r, c = (
                _req_int(req.get("rows"), 1, 100, "rows"),
                _req_int(req.get("columns"), 1, 100, "columns"),
            )
            el["table"] = {
                "rows": r,
                "columns": c,
                "tableRows": [
                    {"tableCells": [_empty_cell(ri, ci) for ci in range(c)]} for ri in range(r)
                ],
                "tableColumns": [{} for _ in range(c)],
            }
        elif op == "createImage":
            url = _req_str(req.get("url"), "url")
            el["image"] = {"contentUrl": url, "sourceUrl": url, "imageProperties": {}}
        else:
            cat = req.get("category")
            if cat not in _LINE_CATS:
                raise ToolError(f"createLine requires category in {sorted(_LINE_CATS)}.")
            el["line"] = {"lineCategory": cat, "lineProperties": {}}
        page_hit[1].setdefault("pageElements", []).append(el)
        return {op: {"objectId": oid}}

    if op in {
        "insertTableRows",
        "insertTableColumns",
        "deleteTableRow",
        "deleteTableColumn",
        "updateTableCellProperties",
    }:
        tid = _req_str(
            req.get("objectId" if op == "updateTableCellProperties" else "tableObjectId"),
            "tableObjectId",
        )
        hit = _find_elem(state, tid)
        if hit is None or not isinstance(hit[3].get("table"), dict):
            raise ToolError(f"Table not found: {tid}")
        table = hit[3]["table"]
        rows, cols = table.get("tableRows", []), table.get("columns", 0)
        if op == "updateTableCellProperties":
            if not isinstance(req.get("tableCellProperties"), dict):
                raise ToolError("updateTableCellProperties requires tableCellProperties.")
            tr = req.get("tableRange")
            if tr:
                loc = tr.get("location") or {}
                r0 = _req_int(loc.get("rowIndex"), 0, len(rows) - 1, "rowIndex")
                c0 = _req_int(loc.get("columnIndex"), 0, cols - 1, "columnIndex")
                r1 = r0 + _req_int(tr.get("rowSpan", 1), 1, len(rows) - r0, "rowSpan")
                c1 = c0 + _req_int(tr.get("columnSpan", 1), 1, cols - c0, "columnSpan")
            else:
                r0, c0, r1, c1 = 0, 0, len(rows), cols
            for ri in range(r0, r1):
                for ci in range(c0, c1):
                    _apply_mask(
                        rows[ri]["tableCells"][ci].setdefault("tableCellProperties", {}),
                        req["tableCellProperties"],
                        req.get("fields"),
                    )
            return {}
        loc = req.get("cellLocation") or {}
        r = _req_int(loc.get("rowIndex"), 0, len(rows) - 1, "rowIndex")
        c = _req_int(loc.get("columnIndex"), 0, cols - 1, "columnIndex")
        if op == "insertTableRows":
            if not isinstance(req.get("insertBelow"), bool):
                raise ToolError("insertTableRows requires boolean insertBelow.")
            num = _req_int(req.get("number"), 1, 20, "number")
            ins = r + 1 if req["insertBelow"] else r
            for off in range(num):
                rows.insert(
                    ins + off, {"tableCells": [_empty_cell(ins + off, ci) for ci in range(cols)]}
                )
        elif op == "insertTableColumns":
            if not isinstance(req.get("insertRight"), bool):
                raise ToolError("insertTableColumns requires boolean insertRight.")
            num = _req_int(req.get("number"), 1, 20, "number")
            ins = c + 1 if req["insertRight"] else c
            for ri, row in enumerate(rows):
                for off in range(num):
                    row["tableCells"].insert(ins + off, _empty_cell(ri, ins + off))
            tcols = table.setdefault("tableColumns", [{} for _ in range(cols)])
            for off in range(num):
                tcols.insert(ins + off, {})
        elif op == "deleteTableRow":
            if len(rows) <= 1:
                raise ToolError("Cannot delete the last remaining row.")
            rows.pop(r)
        else:
            if cols <= 1:
                raise ToolError("Cannot delete the last remaining column.")
            for row in rows:
                row["tableCells"].pop(c)
            if len(table.get("tableColumns", [])) > c:
                table["tableColumns"].pop(c)
        table["rows"], table["columns"] = (
            len(rows),
            len(rows[0].get("tableCells", [])) if rows else 0,
        )
        for ri, row in enumerate(rows):
            for ci, cell in enumerate(row.get("tableCells", [])):
                cell["location"] = {"rowIndex": ri, "columnIndex": ci}
        return {}

    if op == "updatePageElementTransform":
        hit = _find_elem(state, _req_str(req.get("objectId"), "objectId"))
        tr, mode = req.get("transform"), req.get("applyMode")
        if hit is None or not isinstance(tr, dict) or mode not in ("RELATIVE", "ABSOLUTE"):
            raise ToolError("Invalid updatePageElementTransform request.")
        if mode == "ABSOLUTE":
            hit[3]["transform"] = copy.deepcopy(tr)
            return {}
        cur = hit[3].get("transform") or {}
        ks = ("scaleX", "scaleY", "shearX", "shearY", "translateX", "translateY")
        a = {k: float(tr.get(k, 1.0 if k.startswith("scale") else 0.0)) for k in ks}
        b = {k: float(cur.get(k, 1.0 if k.startswith("scale") else 0.0)) for k in ks}
        hit[3]["transform"] = {
            "scaleX": a["scaleX"] * b["scaleX"] + a["shearX"] * b["shearY"],
            "shearX": a["scaleX"] * b["shearX"] + a["shearX"] * b["scaleY"],
            "translateX": a["scaleX"] * b["translateX"]
            + a["shearX"] * b["translateY"]
            + a["translateX"],
            "shearY": a["shearY"] * b["scaleX"] + a["scaleY"] * b["shearY"],
            "scaleY": a["shearY"] * b["shearX"] + a["scaleY"] * b["scaleY"],
            "translateY": a["shearY"] * b["translateX"]
            + a["scaleY"] * b["translateY"]
            + a["translateY"],
            "unit": tr.get("unit") or cur.get("unit") or "EMU",
        }
        return {}
    if op == "updateShapeProperties":
        hit = _find_elem(state, _req_str(req.get("objectId"), "objectId"))
        if (
            hit is None
            or not isinstance(hit[3].get("shape"), dict)
            or not isinstance(req.get("shapeProperties"), dict)
        ):
            raise ToolError("Invalid updateShapeProperties request.")
        _apply_mask(
            hit[3]["shape"].setdefault("shapeProperties", {}),
            req["shapeProperties"],
            req.get("fields"),
        )
        return {}
    if op == "updatePageProperties":
        hit = _find_page(state, _req_str(req.get("objectId"), "objectId"))
        if hit is None or not isinstance(req.get("pageProperties"), dict):
            raise ToolError("Invalid updatePageProperties request.")
        _apply_mask(
            hit[1].setdefault("pageProperties", {}), req["pageProperties"], req.get("fields")
        )
        return {}
    if op == "rerouteLine":
        hit = _find_elem(state, _req_str(req.get("objectId"), "objectId"))
        if hit is None or not isinstance(hit[3].get("line"), dict):
            raise ToolError(f"Line not found: {req.get('objectId')}")
        return {}
    if op == "groupObjects":
        cids = req.get("childrenObjectIds")
        if not isinstance(cids, list) or len(cids) < 2 or len(set(cids)) != len(cids):
            raise ToolError("groupObjects requires >=2 unique childrenObjectIds.")
        hits = [_find_elem(state, str(cid)) for cid in cids]
        if any(h is None or h[4] for h in hits) or any(h[0] is not hits[0][0] for h in hits):
            raise ToolError("groupObjects children must be ungrouped elements on the same page.")
        gid = _alloc_id(w, _all_ids(state), req.get("groupObjectId"), "grp")
        owner, id_set = hits[0][0], set(cids)
        elems = owner["pageElements"]
        children = [el for el in elems if el.get("objectId") in id_set]
        rem = [el for el in elems if el.get("objectId") not in id_set]
        rem.insert(
            min(min(h[2] for h in hits), len(rem)),
            {"objectId": gid, "elementGroup": {"children": children}},
        )
        owner["pageElements"] = rem
        return {"groupObjects": {"objectId": gid}}
    if op == "ungroupObjects":
        oids = req.get("objectIds")
        if not isinstance(oids, list) or not oids:
            raise ToolError("ungroupObjects requires non-empty objectIds.")
        for gid in oids:
            hit = _find_elem(state, str(gid))
            if hit is None or not isinstance(hit[3].get("elementGroup"), dict):
                raise ToolError(f"Group not found: {gid}")
            hit[1][hit[2] : hit[2] + 1] = hit[3]["elementGroup"].get("children", [])
        return {}
    return None


def _op_comment(
    w: WorkspaceState,
    state: dict[str, Any],
    comments: list[DriveCommentThread],
    op: str,
    req: dict[str, Any],
) -> dict[str, Any] | None:
    if op not in _COMMENT_OPS:
        return None
    me = w.self_person()
    if op == "insertComment":
        content = _req_str(req.get("content"), "content")
        has_sta, has_oid = "shapeTextAnchor" in req, "objectId" in req
        if has_sta == has_oid:
            raise ToolError("insertComment requires exactly one of shapeTextAnchor or objectId.")
        quoted: str | None = None
        if has_oid:
            anchor = _req_str(req.get("objectId"), "objectId")
            if _find_page(state, anchor) is None and _find_elem(state, anchor) is None:
                raise ToolError(f"Comment anchor object not found: {anchor}")
        else:
            sta = req["shapeTextAnchor"]
            if not isinstance(sta, dict):
                raise ToolError("shapeTextAnchor must be an object.")
            anchor = _req_str(sta.get("shapeId"), "shapeId")
            txt = _text_owner(state, anchor, None)
            if isinstance(sta.get("textRange"), dict):
                full = "".join(r[0] for r in _load_text(txt)[0])
                s, e = _text_range(
                    full, {**sta["textRange"], "type": sta["textRange"].get("type", "FIXED_RANGE")}
                )
                quoted = full[s:e]
        now, cid = w.tick_iso(), w.id_mint.drive_comment_id(w.id_mint.next_key("slide_comment"))
        comments.append(
            DriveCommentThread(
                id=cid,
                author_email=me.email,
                author_name=me.name,
                content=content,
                created_time=now,
                modified_time=now,
                status="OPEN",
                quoted_content=quoted,
                anchor=anchor,
            )
        )
        return {"insertComment": {"commentId": cid}}

    cid = _req_str(req.get("commentId"), "commentId")
    t_idx = next((i for i, t in enumerate(comments) if t.id == cid), None)
    if t_idx is None:
        raise ToolError(f"Comment not found: {cid}")
    thread = comments[t_idx]
    if op == "deleteComment":
        comments.pop(t_idx)
        return {}
    if op == "addCommentReply":
        post = req.get("post")
        if not isinstance(post, dict):
            raise ToolError("addCommentReply requires post object.")
        content = _req_str(post.get("content"), "post.content")
        now, pid = w.tick_iso(), w.id_mint.drive_reply_id(w.id_mint.next_key("slide_reply"))
        thread.replies.append(
            DriveCommentReply(
                id=pid,
                author_email=me.email,
                author_name=me.name,
                content=content,
                created_time=now,
                modified_time=now,
            )
        )
        thread.modified_time = now
        return {"addCommentReply": {"postId": pid}}
    pid = _req_str(req.get("postId"), "postId")
    if op == "updateCommentPost":
        content, now = _req_str(req.get("content"), "content"), w.tick_iso()
        if pid == thread.id:
            thread.content = content
            thread.modified_time = now
            return {}
        rep = next((r for r in thread.replies if r.id == pid), None)
        if rep is None:
            raise ToolError(f"Comment post not found: {pid}")
        rep.content = content
        rep.modified_time = thread.modified_time = now
        return {}
    r_idx = next((i for i, r in enumerate(thread.replies) if r.id == pid), None)
    if r_idx is None:
        raise ToolError(f"Comment reply not found: {pid}")
    thread.replies.pop(r_idx)
    return {}


def _check_write_role(w: WorkspaceState, rec: WorkspaceFile, ops: list[str]) -> None:
    me = w.self_person().email.lower()
    if rec.owner_email.lower() == me:
        return
    roles = {
        p.role.upper() for p in rec.permissions if p.email_address and p.email_address.lower() == me
    }
    if not roles or roles & {"OWNER", "WRITER", "ORGANIZER", "FILE_ORGANIZER"}:
        return
    if "COMMENTER" in roles and all(op in _COMMENT_OPS for op in ops):
        return
    raise ToolError(f"Permission denied: insufficient role to update presentation {rec.id}.")


# --- Official 4 MCP tool handlers ---


def read_presentation(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    rec = require_file(w, str(args["presentationId"]), expected_mime=MIME_SLIDES)
    state = _state_view(w, rec)
    rev_id = str(state.get("revisionId", ""))
    data: dict[str, Any] = {
        "presentationId": rec.id,
        "title": rec.title,
        "revisionId": rev_id,
        "pageSize": copy.deepcopy(state.get("pageSize", _DEFAULT_PAGE_SIZE)),
        "slides": [_ser_page("slide", s, rev_id) for s in state.get("slides", [])],
        "layouts": copy.deepcopy(state.get("layouts", [])),
        "masters": copy.deepcopy(state.get("masters", [])),
    }
    if args.get("commentsIncluded"):
        data["comments"] = [_ser_comment(c) for c in rec.comment_threads]
    data = _strip_nones(data)
    return {
        "content": _project(data, _parse_fields(args["fields"])) if args.get("fields") else data
    }


def read_slide_page(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    rec = require_file(w, str(args["presentationId"]), expected_mime=MIME_SLIDES)
    state = _state_view(w, rec)
    page_id = str(args["pageId"])
    found = _find_page(state, page_id)
    if found is None:
        raise ToolError(f"Page not found: {page_id}")
    kind, page = found
    data = _ser_page(kind, page, str(state.get("revisionId", "")))
    if args.get("commentsIncluded"):
        pids = _all_ids(page) | {page_id}
        data["comments"] = [_ser_comment(c) for c in rec.comment_threads if c.anchor in pids]
    return {
        "content": _project(data, _parse_fields(args["fields"])) if args.get("fields") else data
    }


def read_slide_page_thumbnail(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    rec = require_file(w, str(args["presentationId"]), expected_mime=MIME_SLIDES)
    state = _state_view(w, rec)
    page_id = str(args["pageId"])
    if _find_page(state, page_id) is None:
        raise ToolError(f"Page not found: {page_id}")
    tprops = args.get("thumbnailProperties") or {}
    mime_type = tprops.get("mimeType")
    if mime_type is not None and mime_type not in ("MIME_TYPE_UNSPECIFIED", "PNG"):
        raise ToolError(f"Invalid thumbnail mimeType: {mime_type!r}")
    size_key = str(tprops.get("thumbnailSize") or "LARGE")
    if size_key not in _THUMB_WIDTHS:
        raise ToolError(f"Invalid thumbnailSize: {size_key!r}")
    width_px = _THUMB_WIDTHS[size_key]
    psize = state.get("pageSize") or _DEFAULT_PAGE_SIZE
    pw = float(psize.get("width", _DEFAULT_PAGE_SIZE["width"]).get("magnitude", 9144000)) * (
        12700.0 if psize.get("width", {}).get("unit") == "PT" else 1.0
    )
    ph = float(psize.get("height", _DEFAULT_PAGE_SIZE["height"]).get("magnitude", 5143500)) * (
        12700.0 if psize.get("height", {}).get("unit") == "PT" else 1.0
    )
    height_px = max(1, math.floor(width_px * ((ph or 5143500.0) / (pw or 9144000.0)) + 0.5))
    url = w.id_mint.slide_thumbnail_url(rec.id, page_id, width_px, str(state.get("revisionId", "")))
    return {"contentUrl": url, "widthPx": width_px, "heightPx": height_px}


def update_presentation(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    rec = require_writable_file(w, str(args["presentationId"]), expected_mime=MIME_SLIDES)
    working = copy.deepcopy(_state_view(w, rec))
    req_rev = (args.get("writeControl") or {}).get("requiredRevisionId")
    if req_rev is not None and req_rev != working.get("revisionId"):
        raise ToolError(
            f"Revision mismatch: required {req_rev!r}, current {working.get('revisionId')!r}."
        )

    parsed: list[tuple[str, dict[str, Any]]] = []
    for idx, req in enumerate(args["requests"]):
        if not isinstance(req, dict) or len(req) != 1:
            raise ToolError(f"Request at index {idx} must be a single-key object.")
        op, body = next(iter(req.items()))
        if not isinstance(body, dict):
            raise ToolError(f"Request {op!r} at index {idx} must have an object body.")
        if op in _EXOTIC_OPS:
            raise ToolError(f"Unsupported Slides batchUpdate operation in offline mock: {op}")
        parsed.append((op, body))

    _check_write_role(w, rec, [op for op, _ in parsed])
    if not parsed:
        return {"replies": []}

    before_slides = copy.deepcopy(working)
    working_comments = copy.deepcopy(rec.comment_threads)
    before_comments = copy.deepcopy(working_comments)
    saved_clock, saved_counter = w.clock_seq, w.id_mint._runtime_counter
    replies: list[dict[str, Any]] = []
    try:
        for op, body in parsed:
            rep = _op_slide(w, working, op, body)
            if rep is None:
                rep = _op_text(w, working, op, body)
            if rep is None:
                rep = _op_elem(w, working, op, body)
            if rep is None:
                rep = _op_comment(w, working, working_comments, op, body)
            if rep is None:
                raise ToolError(f"Unknown Slides batchUpdate operation: {op}")
            replies.append(_strip_nones(rep))
    except Exception:
        w.clock_seq, w.id_mint._runtime_counter = saved_clock, saved_counter
        raise

    slides_changed = working != before_slides
    comments_changed = working_comments != before_comments
    if not slides_changed and not comments_changed:
        w.clock_seq, w.id_mint._runtime_counter = saved_clock, saved_counter
        return {"replies": replies}
    if not slides_changed:
        rec.comment_threads = working_comments
        now = w.tick_iso()
        rec.etag = w.id_mint.etag(f"{rec.id}:{now}:{w.clock_seq}")
        return {"replies": replies}

    new_rev = w.id_mint.drive_revision_id(w.id_mint.next_key("slides_rev"))
    working["revisionId"], working["title"] = new_rev, rec.title
    now, me = touch_file(w, rec), w.self_person()
    rec.slides_state = working
    rec.comment_threads = working_comments
    rec.revisions.append(
        DriveRevision(
            id=new_rev,
            modified_time=now,
            modifier_email=me.email,
            modifier_name=me.name,
            mime_type=rec.mime_type,
            slides_snapshot=copy.deepcopy(working),
        )
    )
    return {"replies": replies}


HANDLERS: dict[str, Handler] = {
    "read_presentation": read_presentation,
    "read_slide_page": read_slide_page,
    "read_slide_page_thumbnail": read_slide_page_thumbnail,
    "update_presentation": update_presentation,
}
