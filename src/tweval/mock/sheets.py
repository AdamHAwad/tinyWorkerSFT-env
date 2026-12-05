"""Mock MCP handlers for the official Google Sheets MCP server (9 tools)."""

from __future__ import annotations

import copy
import json
import math
import re
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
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
    MIME_SHEET,
    DriveCommentReply,
    DriveCommentThread,
    DriveRevision,
    WorkspaceFile,
    WorkspaceState,
    file_view_url,
)

_ERR_TYPES = {
    "#DIV/0!": "DIVIDE_BY_ZERO",
    "#VALUE!": "VALUE",
    "#REF!": "REF",
    "#NAME?": "NAME",
    "#N/A": "N_A",
    "#NUM!": "NUM",
    "#ERROR!": "ERROR",
}
_A1_CELL_RE = re.compile(r"^(\$?)([A-Za-z]+)(\$?)(\d+)$")
_A1_COL_RE = re.compile(r"^(\$?)([A-Za-z]+)$")
_A1_ROW_RE = re.compile(r"^(\$?)(\d+)$")
_R1C1_RE = re.compile(r"^[Rr](\d+)[Cc](\d+)$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:$|[T ])")
_TOK_RE = re.compile(
    r'\s+|(?P<STR>"(?:""|[^"])*")|(?P<QSHEET>\'(?:\'\'|[^\'])*\'!)'
    r"|(?P<ERR>#[A-Z0-9/]+[!?]?)|(?P<NUM>\d+(?:\.\d+)?|\.\d+)"
    r"|(?P<WORD>[A-Za-z_$][A-Za-z0-9_$.]*[!(]?)"
    r"|(?P<OP><=|>=|<>|[+\-*/^&=<>%])|(?P<PUNC>[:(),])"
)
_FORMULA_REF_RE = re.compile(
    r'"(?:""|[^"])*"|(?:(?:\'(?:\'\'|[^\'])*\'|[A-Za-z_][A-Za-z0-9_.]*)!)?'
    r"(?<![A-Za-z0-9_])(?:"
    r"\$?[A-Za-z]+\$?\d+:\$?[A-Za-z]+\$?\d+|\$?[A-Za-z]+\$?\d+:\$?[A-Za-z]+"
    r"|\$?[A-Za-z]+:\$?[A-Za-z]+|\$?\d+:\$?\d+|\$?[A-Za-z]+\$?\d+"
    r")(?![A-Za-z0-9_(])"
)
_PREC = {
    "=": 1,
    "<>": 1,
    "<": 1,
    "<=": 1,
    ">": 1,
    ">=": 1,
    "&": 2,
    "+": 3,
    "-": 3,
    "*": 4,
    "/": 4,
    "^": 5,
}
_CMP_OPS = {
    "=": lambda c: c == 0,
    "<>": lambda c: c != 0,
    "<": lambda c: c < 0,
    "<=": lambda c: c <= 0,
    ">": lambda c: c > 0,
    ">=": lambda c: c >= 0,
}


class _FErr(Exception):
    """Internal formula evaluation error that propagates cleanly until caught by IFERROR/eval."""

    def __init__(self, code: str) -> None:
        self.code = code


@dataclass(frozen=True)
class _Rng:
    sheet: dict[str, Any]
    r1: int
    c1: int
    r2: int
    c2: int
    b_rows: bool = True
    b_cols: bool = True
    single: bool = False


# --- Helpers: coordinates, formatting, field masks, and state ---


def _strip_none(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_none(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none(v) for v in obj if v is not None]
    return obj


def _col_idx(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _idx_col(idx: int) -> str:
    n, out = idx + 1, []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))


def _quote_sheet(title: str) -> str:
    mc = _A1_CELL_RE.match(title)
    bad = (
        not title
        or title[0].isdigit()
        or any(ch in title for ch in " !'\"-+,:;()[]{}=<>/*^&%$@#~`\\|?")
        or bool(mc and len(mc.group(2)) <= 3)
        or bool(_R1C1_RE.match(title))
    )
    return "'" + title.replace("'", "''") + "'" if bad else title


def _fmt_a1(title: str, r1: int, c1: int, r2: int, c2: int) -> str:
    s = f"{_idx_col(c1)}{r1 + 1}"
    if r2 <= r1 + 1 and c2 <= c1 + 1:
        return f"{_quote_sheet(title)}!{s}"
    return f"{_quote_sheet(title)}!{s}:{_idx_col(max(c1, c2 - 1))}{max(r1, r2 - 1) + 1}"


def _clean_num(val: float) -> int | float:
    if isinstance(val, bool) or not isinstance(val, float) or not math.isfinite(val):
        return val
    r = round(val, 10)
    return int(r) if r == int(r) and abs(r) < 1e15 else r


def _fmt_val(val: Any, fmt: dict[str, Any] | None = None) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, str):
        return val
    if isinstance(val, (int, float)):
        nf = (fmt or {}).get("numberFormat") or {}
        nt, pat = str(nf.get("type") or "").upper(), str(nf.get("pattern") or "")
        dec = sum(c in "0#" for c in pat.split(".", 1)[1]) if "." in pat else (0 if pat else 2)
        if nt == "CURRENCY" or any(s in pat for s in ("$", "£", "€")):
            # A lettered dollar sign in the pattern ("S$", "HK$") is kept as written.
            lettered = re.search(r"[A-Z]{1,3}\$", pat)
            sym = (
                lettered.group(0)
                if lettered
                else ("£" if "£" in pat else ("€" if "€" in pat else "$"))
            )
            return f"{'-' if val < 0 else ''}{sym}{abs(val):,.{dec}f}"
        if nt == "PERCENT" or "%" in pat:
            pd = sum(c in "0#" for c in pat.split(".", 1)[1]) if "." in pat else 0
            return f"{val * 100:.{pd}f}%"
        if nt == "NUMBER" and pat:
            return f"{val:{',' if ',' in pat else ''}.{dec}f}"
        v = _clean_num(val)
        return str(v) if isinstance(v, int) else f"{v:.10f}".rstrip("0").rstrip(".")
    return str(val)


def _formula_of(cell: dict[str, Any] | None) -> str | None:
    f = cell.get("formula") if cell else None
    return f if isinstance(f, str) and f.startswith("=") else None


def _static_val(cell: dict[str, Any] | None) -> Any:
    if not cell:
        return None
    if cell.get("value") is not None:
        return cell["value"]
    return None if _formula_of(cell) else cell.get("raw")


def _has_data(cell: dict[str, Any] | None) -> bool:
    return bool(cell) and (_formula_of(cell) is not None or _static_val(cell) not in (None, ""))


def _clear_cell(cells: dict[str, Any], key: str) -> None:
    cell = cells.get(key)
    if cell:
        cell.update(raw=None, formula=None, value=None, formatted="")
        if not (cell.get("format") or cell.get("note") or cell.get("dataValidation")):
            cells.pop(key, None)


def _write_cell(cells: dict[str, Any], key: str, raw: Any, *, parse_f: bool) -> None:
    if raw is None:
        return
    if raw == "":
        _clear_cell(cells, key)
        return
    cell = cells.setdefault(key, {"format": {}})
    fmt = cell.setdefault("format", {})
    if parse_f and isinstance(raw, str) and raw.startswith("="):
        cell.update(raw=raw, formula=raw, value=None, formatted="")
    else:
        val = _clean_num(raw) if isinstance(raw, float) else raw
        cell.update(raw=val, formula=None, value=val, formatted=_fmt_val(val, fmt))


def _ext_val(val: Any, *, is_f: bool = False) -> dict[str, Any] | None:
    if val in (None, ""):
        return None
    if is_f and isinstance(val, str):
        return {"formulaValue": val}
    if isinstance(val, str) and val in _ERR_TYPES:
        return {"errorValue": {"type": _ERR_TYPES[val], "message": val}}
    if isinstance(val, bool):
        return {"boolValue": val}
    return {"numberValue": val} if isinstance(val, (int, float)) else {"stringValue": str(val)}


def _parse_mask(mask: str | list[str]) -> list[str]:
    out: list[str] = []

    def _exp(expr: str, pre: str = "") -> None:
        buf, depth = [], 0
        for ch in expr + ",":
            if ch == "," and depth == 0:
                item, buf = "".join(buf).strip(), []
                if not item:
                    continue
                if "(" in item and item.endswith(")"):
                    hd, inner = item.split("(", 1)
                    _exp(inner[:-1], f"{pre}.{hd.strip()}" if pre else hd.strip())
                else:
                    out.append(f"{pre}.{item}" if pre else item)
            else:
                depth += (ch == "(") - (ch == ")")
                buf.append(ch)

    _exp(",".join(mask) if isinstance(mask, list) else mask)
    return out


def _project(obj: Any, paths: list[str]) -> Any:
    if not paths or "*" in paths or not isinstance(obj, (dict, list)):
        return obj
    if isinstance(obj, list):
        return [_project(item, paths) for item in obj]
    groups: dict[str, list[str]] = {}
    for p in paths:
        hd, _, tl = p.partition(".")
        groups.setdefault(hd, []).append(tl)
    return {
        h: obj[h] if ("" in ts or "*" in ts) else _project(obj[h], ts)
        for h, ts in groups.items()
        if h in obj
    }


def _apply_mask(target: dict[str, Any], source: dict[str, Any], mask: str) -> None:
    paths = _parse_mask(mask)
    if not paths:
        raise ToolError("Field mask `fields` must be non-empty.")
    if "*" in paths:
        target.update({k: copy.deepcopy(v) for k, v in source.items()})
        return
    for path in paths:
        parts, src, found = path.split("."), source, True
        for pt in parts:
            if isinstance(src, dict) and pt in src:
                src = src[pt]
            else:
                found = False
                break
        dst: Any = target
        for pt in parts[:-1]:
            if found:
                dst = dst.setdefault(pt, {})
            elif isinstance(dst, dict) and pt in dst:
                dst = dst[pt]
            else:
                dst = None
                break
        if isinstance(dst, dict):
            if found:
                dst[parts[-1]] = copy.deepcopy(src)
            else:
                dst.pop(parts[-1], None)


def _require_sheet(
    world: Any, sid: str, *, writable: bool = False
) -> tuple[WorkspaceState, WorkspaceFile, dict[str, Any]]:
    ws = require_world(world)
    rec = (require_writable_file if writable else require_file)(ws, sid, expected_mime=MIME_SHEET)
    if rec.sheet_state is None:
        _, state, _ = init_native_payload(ws, file_id=rec.id, title=rec.title, mime_type=MIME_SHEET)
        assert state is not None
        rec.sheet_state = state
    return ws, rec, rec.sheet_state


def _commit(ws: WorkspaceState, rec: WorkspaceFile) -> str:
    now, me = touch_file(ws, rec), ws.self_person()
    rev_id = ws.id_mint.drive_revision_id(ws.id_mint.next_key("rev"))
    rec.revisions.append(
        DriveRevision(
            id=rev_id,
            modified_time=now,
            modifier_email=me.email,
            modifier_name=me.name,
            mime_type=MIME_SHEET,
        )
    )
    if rec.sheet_state is not None:
        rec.sheet_state["revisionId"] = rev_id
    return rev_id


def _sheet_by_id(state: dict[str, Any], sid: Any) -> dict[str, Any]:
    if not isinstance(sid, int) or isinstance(sid, bool):
        raise ToolError(f"Invalid sheetId: {sid!r}")
    for sh in state.get("sheets", []):
        if sh["properties"]["sheetId"] == sid:
            return sh
    raise ToolError(f"No sheet with id {sid}.")


def _sheet_by_title(state: dict[str, Any], title: str) -> dict[str, Any] | None:
    needle = title.lower()
    return next(
        (s for s in state.get("sheets", []) if s["properties"]["title"].lower() == needle), None
    )


def _dims(sh: dict[str, Any]) -> tuple[int, int]:
    gp = sh["properties"].setdefault("gridProperties", {"rowCount": 1000, "columnCount": 26})
    return int(gp.get("rowCount", 1000)), int(gp.get("columnCount", 26))


def _ensure_grid(sh: dict[str, Any], rows: int, cols: int) -> None:
    gp = sh["properties"].setdefault("gridProperties", {"rowCount": 1000, "columnCount": 26})
    gp["rowCount"] = max(int(gp.get("rowCount", 1000)), rows)
    gp["columnCount"] = max(int(gp.get("columnCount", 26)), cols)


def _new_sid(ws: WorkspaceState, state: dict[str, Any], explicit: Any = None) -> int:
    used = {s["properties"]["sheetId"] for s in state.get("sheets", [])}
    if explicit is not None:
        if not isinstance(explicit, int) or isinstance(explicit, bool) or explicit in used:
            raise ToolError(f"Invalid or duplicate sheetId: {explicit!r}")
        return explicit
    while (sid := ws.id_mint.sheet_id(ws.id_mint.next_key("sheet"))) in used:
        pass
    return sid


def _place_sheet(state: dict[str, Any], sh: dict[str, Any], idx: Any = None) -> None:
    sheets = state["sheets"]
    if isinstance(idx, int) and 0 <= idx <= len(sheets):
        sheets.insert(idx, sh)
    else:
        sheets.append(sh)
    for i, s in enumerate(sheets):
        s["properties"]["index"] = i


def _dedup_copy(state: dict[str, Any], src_title: str) -> str:
    used = {s["properties"]["title"].lower() for s in state.get("sheets", [])}
    base = f"Copy of {src_title}"
    if base.lower() not in used:
        return base
    n = 1
    while f"{base} {n}".lower() in used:
        n += 1
    return f"{base} {n}"


def _max_pop(sh: dict[str, Any]) -> tuple[int, int]:
    mr = mc = 0
    for k, cell in sh.get("cells", {}).items():
        if _has_data(cell):
            rs, cs = k.split(",", 1)
            mr, mc = max(mr, int(rs) + 1), max(mc, int(cs) + 1)
    return mr, mc


# --- A1 & R1C1 Range Parser ---


def _split_sheet(text: str) -> tuple[str | None, str]:
    in_q, bang, i = False, -1, 0
    while i < len(text):
        if text[i] == "'":
            if in_q and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            in_q = not in_q
        elif text[i] == "!" and not in_q:
            bang = i
        i += 1
    if bang < 0:
        return None, text
    raw = text[:bang].strip()
    if raw[:1] == "'" == raw[-1:] and len(raw) >= 2:
        raw = raw[1:-1].replace("''", "'")
    return raw, text[bang + 1 :].strip()


def _parse_pt(tok: str, *, r1c1: bool = False) -> tuple[int | None, int | None] | None:
    t = tok.strip()
    if m := _R1C1_RE.match(t):
        r, c = int(m.group(1)), int(m.group(2))
        return (r - 1, c - 1) if r >= 1 and c >= 1 else None
    if r1c1:
        if m := re.match(r"^[Rr](\d+)$", t):
            return (int(m.group(1)) - 1, None) if int(m.group(1)) >= 1 else None
        if m := re.match(r"^[Cc](\d+)$", t):
            return (None, int(m.group(1)) - 1) if int(m.group(1)) >= 1 else None
    if m := _A1_CELL_RE.match(t):
        r = int(m.group(4))
        return (r - 1, _col_idx(m.group(2))) if r >= 1 else None
    if m := _A1_COL_RE.match(t):
        return None, _col_idx(m.group(2))
    if m := _A1_ROW_RE.match(t):
        return (int(m.group(2)) - 1, None) if int(m.group(2)) >= 1 else None
    return None


def _grid_bounds(state: dict[str, Any], gr: dict[str, Any]) -> _Rng:
    if not isinstance(gr, dict) or "sheetId" not in gr:
        raise ToolError("GridRange must contain `sheetId`.")
    sh = _sheet_by_id(state, gr["sheetId"])
    rc, cc = _dims(sh)
    r1, c1 = int(gr.get("startRowIndex", 0)), int(gr.get("startColumnIndex", 0))
    r2, c2 = int(gr.get("endRowIndex", rc)), int(gr.get("endColumnIndex", cc))
    if r1 < 0 or c1 < 0 or r2 < r1 or c2 < c1:
        raise ToolError(f"Invalid GridRange bounds: {gr}")
    br, bc = "endRowIndex" in gr, "endColumnIndex" in gr
    return _Rng(sh, r1, c1, r2, c2, br, bc, r2 == r1 + 1 and c2 == c1 + 1)


def _parse_range(range_str: str, state: dict[str, Any]) -> _Rng:
    text = (range_str or "").strip()
    if not text:
        raise ToolError("Unable to parse empty range.")
    sname, coord = _split_sheet(text)
    if sname is not None:
        sh = _sheet_by_title(state, sname)
        if sh is None or not coord:
            raise ToolError(f"Unable to parse range: {range_str}")
    else:
        uq = text[1:-1].replace("''", "'") if text[:1] == "'" == text[-1:] else text
        if (sh := _sheet_by_title(state, uq)) is not None:
            return _Rng(sh, 0, 0, *_dims(sh), False, False, False)
        for nr in state.get("namedRanges", []):
            if str(nr.get("name", "")).lower() == uq.lower():
                return _grid_bounds(state, nr["range"])
        sheets = state.get("sheets", [])
        if not sheets:
            raise ToolError("Spreadsheet has no sheets.")
        sh, coord = min(sheets, key=lambda s: s["properties"].get("index", 0)), text
    rc, cc = _dims(sh)
    parts = coord.split(":")
    if len(parts) > 2:
        raise ToolError(f"Unable to parse range: {range_str}")
    r1c1 = any(_R1C1_RE.match(p.strip()) for p in parts)
    p1 = _parse_pt(parts[0], r1c1=r1c1)
    if p1 is None:
        raise ToolError(f"Unable to parse range: {range_str}")
    if len(parts) == 1:
        r1, c1 = p1
        if r1 is None and c1 is not None:
            return _Rng(sh, 0, c1, rc, c1 + 1, False, True, False)
        if c1 is None and r1 is not None:
            return _Rng(sh, r1, 0, r1 + 1, cc, True, False, False)
        assert r1 is not None and c1 is not None
        return _Rng(sh, r1, c1, r1 + 1, c1 + 1, True, True, True)
    p2 = _parse_pt(parts[1], r1c1=r1c1)
    if p2 is None:
        raise ToolError(f"Unable to parse range: {range_str}")
    (ra, ca), (rb, cb) = p1, p2
    r1, r2 = (0 if ra is None else ra), (rc if rb is None else rb + 1)
    c1, c2 = (0 if ca is None else ca), (cc if cb is None else cb + 1)
    if ra is not None and rb is not None and ra > rb:
        r1, r2 = rb, ra + 1
    if ca is not None and cb is not None and ca > cb:
        c1, c2 = cb, ca + 1
    return _Rng(sh, r1, c1, r2, c2, rb is not None, cb is not None, False)


# --- Pure-Python Formula Engine ---


def _tokenize(expr: str) -> list[tuple[str, Any]]:
    toks: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(expr):
        m = _TOK_RE.match(expr, pos)
        if m is None:
            raise _FErr("#ERROR!")
        pos, kind = m.end(), m.lastgroup
        if kind is None:
            continue
        raw = m.group(kind)
        if kind == "STR":
            toks.append(("STR", raw[1:-1].replace('""', '"')))
        elif kind == "QSHEET":
            toks.append(("SHEET", raw[1:-2].replace("''", "'")))
        elif kind == "ERR":
            toks.append(("ERR", raw.upper()))
        elif kind == "NUM":
            toks.append(("NUM", float(raw)))
        elif kind == "WORD":
            if raw.endswith("!"):
                toks.append(("SHEET", raw[:-1]))
            elif raw.endswith("("):
                toks.extend([("FUNC", raw[:-1].upper()), ("(", "(")])
            elif raw.upper() in ("TRUE", "FALSE"):
                toks.append(("BOOL", raw.upper() == "TRUE"))
            else:
                toks.append(("REF", raw))
        else:
            toks.append((kind if kind == "OP" else raw, raw))
    return toks


class _Parser:
    def __init__(self, toks: list[tuple[str, Any]]) -> None:
        self.t, self.i = toks, 0

    def _pk(self) -> tuple[str, Any] | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def _pop(self, expect: str | None = None) -> tuple[str, Any]:
        if self.i >= len(self.t):
            raise _FErr("#ERROR!")
        tok = self.t[self.i]
        self.i += 1
        if expect is not None and tok[0] != expect:
            raise _FErr("#ERROR!")
        return tok

    def parse(self) -> tuple[Any, ...]:
        node = self._expr(1)
        if self.i != len(self.t):
            raise _FErr("#ERROR!")
        return node

    def _expr(self, mp: int) -> tuple[Any, ...]:
        left = self._unary()
        while (tk := self._pk()) and tk[0] == "OP" and _PREC.get(tk[1], 0) >= mp:
            op = self._pop()[1]
            left = ("bin", op, left, self._expr(_PREC[op] + 1))
        return left

    def _unary(self) -> tuple[Any, ...]:
        if (tk := self._pk()) and tk[0] == "OP" and tk[1] in ("+", "-"):
            return ("unary", self._pop()[1], self._unary())
        node = self._range()
        while (tk := self._pk()) and tk == ("OP", "%"):
            self._pop()
            node = ("pct", node)
        return node

    def _range(self) -> tuple[Any, ...]:
        left = self._primary()
        if (tk := self._pk()) and tk[0] == ":":
            self._pop()
            right = self._primary()
            if left[0] in ("ref", "num") and right[0] in ("ref", "num"):
                sn = left[1] if left[0] == "ref" else None
                a = left[2] if left[0] == "ref" else str(int(left[1]))
                b = right[2] if right[0] == "ref" else str(int(right[1]))
                return ("range", sn, a, b)
            return ("dyn_range", left, right)
        return left

    def _primary(self) -> tuple[Any, ...]:
        k, v = self._pop()
        if k in ("NUM", "STR", "BOOL", "ERR"):
            return (k.lower(), v)
        if k == "SHEET":
            nk, nv = self._pop()
            return ("ref", v, nv if nk == "REF" else str(int(nv)))
        if k == "REF":
            return ("ref", None, v)
        if k == "FUNC":
            self._pop("(")
            args: list[tuple[Any, ...]] = []
            if self._pk() and self._pk()[0] != ")":
                while True:
                    empty = self._pk() and self._pk()[0] in (",", ")")
                    args.append(("empty",) if empty else self._expr(1))
                    if self._pk() and self._pk()[0] == ",":
                        self._pop()
                    else:
                        break
            self._pop(")")
            return ("call", v, args)
        if k == "(":
            inner = self._expr(1)
            self._pop(")")
            return inner
        raise _FErr("#ERROR!")


def _to_num(v: Any) -> float:
    if v in (None, ""):
        return 0.0
    if isinstance(v, (bool, int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip().replace(",", "")
        try:
            return float(s[:-1]) / 100.0 if s.endswith("%") else float(s)
        except ValueError as exc:
            raise _FErr("#VALUE!") from exc
    raise _FErr("#VALUE!")


def _to_bool(v: Any) -> bool:
    if v in (None, ""):
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str) and v.strip().upper() in ("TRUE", "FALSE"):
        return v.strip().upper() == "TRUE"
    raise _FErr("#VALUE!")


def _cmp_vals(a: Any, b: Any) -> int:
    def _rk(x: Any, peer: Any) -> tuple[int, Any]:
        if x is None:
            x = False if isinstance(peer, bool) else (0.0 if isinstance(peer, (int, float)) else "")
        if isinstance(x, bool):
            return (2, int(x))
        return (0, float(x)) if isinstance(x, (int, float)) else (1, str(x).lower())

    ka, kb = _rk(a, b), _rk(b, a)
    return -1 if ka < kb else (1 if ka > kb else 0)


def _wild_match(text: str, pat: str) -> bool:
    parts, i = ["^"], 0
    while i < len(pat):
        ch = pat[i]
        if ch == "~" and i + 1 < len(pat):
            parts.append(re.escape(pat[i + 1]))
            i += 2
        else:
            parts.append(".*" if ch == "*" else ("." if ch == "?" else re.escape(ch)))
            i += 1
    parts.append("$")
    return re.match("".join(parts), text, flags=re.IGNORECASE | re.DOTALL) is not None


def _match_crit(val: Any, crit: Any) -> bool:
    if isinstance(val, str) and val in _ERR_TYPES:
        return isinstance(crit, str) and val.lower() == crit.lower()
    if not isinstance(crit, str):
        return _cmp_vals(val, crit) == 0
    for op in ("<>", "<=", ">=", "<", ">", "="):
        if crit.startswith(op):
            rhs = crit[len(op) :]
            if op in ("=", "<>") and rhs == "":
                return (val in (None, "")) == (op == "=")
            try:
                if val in (None, ""):
                    raise _FErr("#VALUE!")
                rn, vn = _to_num(rhs), _to_num(val)
                return _CMP_OPS[op](-1 if vn < rn else (1 if vn > rn else 0))
            except _FErr:
                pass
            if op in ("=", "<>") and not isinstance(val, (int, float, bool)):
                return _wild_match(_fmt_val(val), rhs) == (op == "=")
            if op in ("<", "<=", ">", ">=") and val not in (None, ""):
                return _CMP_OPS[op](_cmp_vals(val, rhs))
            return op == "<>" and val is not None
    if isinstance(val, str) or val is None:
        return _wild_match(_fmt_val(val), crit)
    try:
        cn = _to_num(crit)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return abs(float(val) - cn) < 1e-10
    except _FErr:
        pass
    return _fmt_val(val).lower() == crit.lower()


_SUPPORTED_FNS: frozenset[str] = frozenset(
    {
        "ABS",
        "AND",
        "AVERAGE",
        "AVERAGEIF",
        "AVERAGEIFS",
        "COLUMN",
        "CONCAT",
        "CONCATENATE",
        "COUNT",
        "COUNTA",
        "COUNTIF",
        "COUNTIFS",
        "IF",
        "IFERROR",
        "IFNA",
        "IFS",
        "INDEX",
        "INT",
        "ISBLANK",
        "ISERROR",
        "ISNUMBER",
        "ISTEXT",
        "LEFT",
        "LEN",
        "LOWER",
        "MATCH",
        "MAX",
        "MEDIAN",
        "MID",
        "MIN",
        "MOD",
        "NOT",
        "OR",
        "PRODUCT",
        "RIGHT",
        "ROUND",
        "ROUNDDOWN",
        "ROUNDUP",
        "ROW",
        "SUBSTITUTE",
        "SUBTOTAL",
        "SUM",
        "SUMIF",
        "SUMIFS",
        "SUMPRODUCT",
        "TODAY",
        "TRIM",
        "UPPER",
        "VALUE",
        "VLOOKUP",
        "XLOOKUP",
    }
)


def _validate_dyn_ranges(node: tuple[Any, ...]) -> None:
    if not isinstance(node, tuple) or not node:
        return
    if node[0] == "dyn_range":
        for end in (node[1], node[2]):
            if end[0] == "ref":
                continue
            if end[0] == "call" and end[1] == "INDEX":
                continue
            raise ToolError(
                "Unsupported dynamic range endpoint in formula; use A1 ranges or INDEX(...) endpoints."
            )
    for item in node[1:]:
        if isinstance(item, tuple):
            _validate_dyn_ranges(item)
        elif isinstance(item, list):
            for sub in item:
                if isinstance(sub, tuple):
                    _validate_dyn_ranges(sub)


def _validate_formula_fns(raw: Any) -> None:
    """Reject unsupported Sheets functions loudly on write instead of silently storing #NAME?."""
    if not isinstance(raw, str) or not raw.startswith("="):
        return
    try:
        toks = _tokenize(raw[1:])
    except _FErr:
        return
    for kind, val in toks:
        if kind == "FUNC" and val not in _SUPPORTED_FNS:
            raise ToolError(
                f"Unsupported formula function: {val}. Supported functions include "
                "SUM, SUBTOTAL, SUMPRODUCT, AVERAGE, COUNT, SUMIF, SUMIFS, IF, VLOOKUP, "
                "XLOOKUP, INDEX, MATCH, ROUND, ROW, and COLUMN."
            )
    try:
        ast_node = _Parser(toks).parse()
    except _FErr:
        return
    _validate_dyn_ranges(ast_node)


class _Eval:
    def __init__(self, state: dict[str, Any], *, now_iso: str | None = None) -> None:
        self.state = state
        self.now_iso = now_iso or "2025-06-02T09:00:00Z"
        self.memo: dict[tuple[int, int, int], Any] = {}
        self.active: set[tuple[int, int, int]] = set()
        self.cur_pos: tuple[int, int] = (0, 0)

    def cell_safe(self, sh: dict[str, Any], r: int, c: int) -> Any:
        try:
            return self.cell(sh, r, c)
        except _FErr as err:
            return err.code

    def cell(self, sh: dict[str, Any], r: int, c: int) -> Any:
        key = (sh["properties"]["sheetId"], r, c)
        if key in self.memo:
            res = self.memo[key]
            if isinstance(res, _FErr):
                raise res
            return res
        if key in self.active:
            raise _FErr("#REF!")
        raw_cell = sh.get("cells", {}).get(f"{r},{c}")
        f = _formula_of(raw_cell)
        if not f:
            sv = _static_val(raw_cell)
            if isinstance(sv, str) and sv in _ERR_TYPES:
                raise _FErr(sv)
            return sv
        self.active.add(key)
        prev_pos = self.cur_pos
        self.cur_pos = (r, c)
        try:
            val = self._ev(_Parser(_tokenize(f[1:])).parse(), sh)
            if isinstance(val, _Rng):
                val = self.cell(val.sheet, val.r1, val.c1)
            if isinstance(val, float):
                val = _clean_num(val)
            self.memo[key] = val
            return val
        except _FErr as err:
            self.memo[key] = err
            raise
        except (ValueError, TypeError, IndexError, KeyError, OverflowError):
            err = _FErr("#ERROR!")
            self.memo[key] = err
            raise err from None
        finally:
            self.cur_pos = prev_pos
            self.active.discard(key)

    def _sc(self, node: tuple[Any, ...], sh: dict[str, Any]) -> Any:
        v = self._ev(node, sh)
        return self.cell(v.sheet, v.r1, v.c1) if isinstance(v, _Rng) else v

    def _cells(self, rv: _Rng, *, safe: bool = False) -> list[Any]:
        fn = self.cell_safe if safe else self.cell
        return [fn(rv.sheet, r, c) for r in range(rv.r1, rv.r2) for c in range(rv.c1, rv.c2)]

    def _mat(self, rv: _Rng) -> list[list[Any]]:
        return [
            [self.cell(rv.sheet, r, c) for c in range(rv.c1, rv.c2)] for r in range(rv.r1, rv.r2)
        ]

    def _ref_endpoint(
        self, node: tuple[Any, ...], sh: dict[str, Any]
    ) -> tuple[dict[str, Any], int | None, int | None]:
        tag = node[0]
        if tag == "ref":
            tsh = sh if node[1] is None else _sheet_by_title(self.state, node[1])
            pt = _parse_pt(node[2])
            if tsh is None or pt is None:
                raise _FErr("#REF!")
            return tsh, pt[0], pt[1]
        if tag == "call" and node[1] == "INDEX":
            args = node[2]
            if len(args) < 2:
                raise _FErr("#N/A")
            rv = self._ev(args[0], sh)
            if not isinstance(rv, _Rng):
                raise _FErr("#REF!")
            ri = int(_to_num(self._sc(args[1], sh)))
            nr, nc = rv.r2 - rv.r1, rv.c2 - rv.c1
            if len(args) >= 3:
                ci = int(_to_num(self._sc(args[2], sh)))
            elif nr == 1:
                ri, ci = 1, ri
            else:
                ci = 1
            if not (1 <= ri <= nr and 1 <= ci <= nc):
                raise _FErr("#REF!")
            return rv.sheet, rv.r1 + ri - 1, rv.c1 + ci - 1
        raise _FErr("#REF!")

    def _ev(self, node: tuple[Any, ...], sh: dict[str, Any]) -> Any:
        tag = node[0]
        if tag in ("num", "str", "bool"):
            return node[1]
        if tag == "err":
            raise _FErr(node[1])
        if tag == "empty":
            return None
        if tag == "ref":
            sn, tok = node[1], node[2]
            if sn is None:
                for nr in self.state.get("namedRanges", []):
                    if str(nr.get("name", "")).lower() == tok.lower():
                        gr = nr["range"]
                        try:
                            tsh = _sheet_by_id(self.state, gr["sheetId"])
                        except ToolError as exc:
                            raise _FErr("#REF!") from exc
                        mr, mc = _max_pop(tsh)
                        r1, c1 = gr.get("startRowIndex", 0), gr.get("startColumnIndex", 0)
                        r2 = gr.get("endRowIndex", max(r1 + 1, mr))
                        c2 = gr.get("endColumnIndex", max(c1 + 1, mc))
                        if r2 == r1 + 1 and c2 == c1 + 1:
                            return self.cell(tsh, r1, c1)
                        return _Rng(tsh, r1, c1, r2, c2)
            tsh = sh if sn is None else _sheet_by_title(self.state, sn)
            if tsh is None:
                raise _FErr("#REF!")
            pt = _parse_pt(tok)
            if pt is None or pt[0] is None or pt[1] is None:
                raise _FErr("#NAME?")
            return self.cell(tsh, pt[0], pt[1])
        if tag == "range":
            tsh = sh if node[1] is None else _sheet_by_title(self.state, node[1])
            p1, p2 = _parse_pt(node[2]), _parse_pt(node[3])
            if tsh is None or p1 is None or p2 is None:
                raise _FErr("#REF!")
            mr, mc = _max_pop(tsh)
            (ra, ca), (rb, cb) = p1, p2
            r1, r2 = (0 if ra is None else ra), (max((ra or 0) + 1, mr) if rb is None else rb + 1)
            c1, c2 = (0 if ca is None else ca), (max((ca or 0) + 1, mc) if cb is None else cb + 1)
            if ra is not None and rb is not None and ra > rb:
                r1, r2 = rb, ra + 1
            if ca is not None and cb is not None and ca > cb:
                c1, c2 = cb, ca + 1
            return _Rng(tsh, r1, c1, r2, c2)
        if tag == "dyn_range":
            tsh1, ra, ca = self._ref_endpoint(node[1], sh)
            tsh2, rb, cb = self._ref_endpoint(node[2], sh)
            if tsh1 is not tsh2:
                raise _FErr("#REF!")
            mr, mc = _max_pop(tsh1)
            r1 = 0 if ra is None else ra
            r2 = max((ra or 0) + 1, mr) if rb is None else rb + 1
            c1 = 0 if ca is None else ca
            c2 = max((ca or 0) + 1, mc) if cb is None else cb + 1
            if ra is not None and rb is not None and ra > rb:
                r1, r2 = rb, ra + 1
            if ca is not None and cb is not None and ca > cb:
                c1, c2 = cb, ca + 1
            return _Rng(tsh1, r1, c1, r2, c2)
        if tag == "unary":
            n = _to_num(self._sc(node[2], sh))
            return -n if node[1] == "-" else n
        if tag == "pct":
            return _to_num(self._sc(node[1], sh)) / 100.0
        if tag == "bin":
            return self._bin(node[1], node[2], node[3], sh)
        if tag == "call":
            return self._fn(node[1], node[2], sh)
        raise _FErr("#ERROR!")

    def _bin(self, op: str, ln: tuple[Any, ...], rn: tuple[Any, ...], sh: dict[str, Any]) -> Any:
        lv, rv = self._sc(ln, sh), self._sc(rn, sh)
        if op == "&":
            return _fmt_val(lv) + _fmt_val(rv)
        if op in _CMP_OPS:
            return _CMP_OPS[op](_cmp_vals(lv, rv))
        if op in ("+", "-") and isinstance(lv, str) and _ISO_DATE_RE.match(lv):
            if op == "-" and isinstance(rv, str) and _ISO_DATE_RE.match(rv):
                return (date.fromisoformat(lv[:10]) - date.fromisoformat(rv[:10])).days
            days = int(_to_num(rv))
            return (
                date.fromisoformat(lv[:10]) + timedelta(days=days if op == "+" else -days)
            ).isoformat()
        a, b = _to_num(lv), _to_num(rv)
        if op == "/":
            if b == 0:
                raise _FErr("#DIV/0!")
            return a / b
        if op == "^":
            try:
                return a**b
            except (ValueError, OverflowError, ZeroDivisionError) as exc:
                raise _FErr("#NUM!") from exc
        return {"+": a + b, "-": a - b, "*": a * b}[op]

    def _args(self, args: list[tuple[Any, ...]], sh: dict[str, Any], *, num: bool) -> list[Any]:
        out: list[Any] = []
        for arg in args:
            v = self._ev(arg, sh)
            from_rng = isinstance(v, _Rng)
            for item in self._cells(v) if from_rng else [v]:
                if not num:
                    out.append(item)
                elif from_rng:
                    if isinstance(item, (int, float)) and not isinstance(item, bool):
                        out.append(float(item))
                elif item not in (None, ""):
                    out.append(_to_num(item))
        return out

    def _cond_agg(self, name: str, args: list[tuple[Any, ...]], sh: dict[str, Any]) -> Any:
        if name in ("SUMIF", "COUNTIF", "AVERAGEIF"):
            if len(args) < 2:
                raise _FErr("#N/A")
            snode = args[2] if len(args) >= 3 and name != "COUNTIF" else args[0]
            pairs = [(args[0], args[1])]
        else:
            is_sum = name in ("SUMIFS", "AVERAGEIFS")
            if (is_sum and (len(args) < 3 or (len(args) - 1) % 2)) or (
                not is_sum and (len(args) < 2 or len(args) % 2)
            ):
                raise _FErr("#N/A")
            snode, raw = (args[0], args[1:]) if is_sum else (None, args)
            pairs = [(raw[i], raw[i + 1]) for i in range(0, len(raw), 2)]
        cols = []
        for rn, cn in pairs:
            rv = self._ev(rn, sh)
            cols.append(
                (self._cells(rv, safe=True) if isinstance(rv, _Rng) else [rv], self._sc(cn, sh))
            )
        svals = None
        if snode is not None and name not in ("COUNTIF", "COUNTIFS"):
            sv = self._ev(snode, sh)
            svals = self._cells(sv, safe=True) if isinstance(sv, _Rng) else [sv]
        n = len(svals) if svals is not None else len(cols[0][0])
        if name in ("SUMIFS", "COUNTIFS", "AVERAGEIFS") and any(len(c) != n for c, _ in cols):
            raise _FErr("#VALUE!")
        nums, cnt = [], 0
        for i in range(min(n, *(len(c) for c, _ in cols))):
            if all(_match_crit(c[i], cr) for c, cr in cols):
                cnt += 1
                if svals is not None and i < len(svals):
                    si = svals[i]
                    if isinstance(si, (int, float)) and not isinstance(si, bool):
                        nums.append(float(si))
        if name in ("COUNTIF", "COUNTIFS"):
            return cnt
        if name in ("AVERAGEIF", "AVERAGEIFS"):
            if not nums:
                raise _FErr("#DIV/0!")
            return sum(nums) / len(nums)
        return sum(nums)

    def _fn(self, name: str, args: list[tuple[Any, ...]], sh: dict[str, Any]) -> Any:
        if name == "IF":
            if len(args) < 2:
                raise _FErr("#N/A")
            if _to_bool(self._sc(args[0], sh)):
                return self._sc(args[1], sh)
            return self._sc(args[2], sh) if len(args) >= 3 else False
        if name == "IFERROR":
            if not args:
                raise _FErr("#N/A")
            try:
                return self._sc(args[0], sh)
            except _FErr:
                return self._sc(args[1], sh) if len(args) >= 2 else ""
        if name == "IFNA":
            if len(args) < 2:
                raise _FErr("#N/A")
            try:
                return self._sc(args[0], sh)
            except _FErr as err:
                if err.code == "#N/A":
                    return self._sc(args[1], sh)
                raise
        if name == "IFS":
            if len(args) < 2 or len(args) % 2:
                raise _FErr("#N/A")
            for i in range(0, len(args), 2):
                if _to_bool(self._sc(args[i], sh)):
                    return self._sc(args[i + 1], sh)
            raise _FErr("#N/A")
        if name in ("ISBLANK", "ISNUMBER", "ISTEXT", "ISERROR"):
            if len(args) != 1:
                raise _FErr("#N/A")
            if name == "ISERROR":
                try:
                    v = self._sc(args[0], sh)
                except _FErr:
                    return True
                return isinstance(v, str) and v in _ERR_TYPES
            v = self._sc(args[0], sh)
            if name == "ISBLANK":
                return v is None or v == ""
            if name == "ISNUMBER":
                return isinstance(v, (int, float)) and not isinstance(v, bool)
            return isinstance(v, str) and v not in _ERR_TYPES
        if name in ("ROW", "COLUMN"):
            if not args:
                return self.cur_pos[0] + 1 if name == "ROW" else self.cur_pos[1] + 1
            nd = args[0]
            if nd[0] == "ref":
                pt = _parse_pt(nd[2])
                if pt is None:
                    raise _FErr("#REF!")
                idx = pt[0] if name == "ROW" else pt[1]
                return (idx if idx is not None else 0) + 1
            if nd[0] == "range":
                rv = self._ev(nd, sh)
                if not isinstance(rv, _Rng):
                    raise _FErr("#REF!")
                return (rv.r1 if name == "ROW" else rv.c1) + 1
            raise _FErr("#VALUE!")
        if name == "SUBTOTAL":
            if len(args) < 2:
                raise _FErr("#N/A")
            code = int(_to_num(self._sc(args[0], sh)))
            base = code - 100 if 101 <= code <= 111 else code
            if not (1 <= base <= 11):
                raise _FErr("#VALUE!")
            if base == 3:
                return sum(v not in (None, "") for v in self._args(args[1:], sh, num=False))
            nums = self._args(args[1:], sh, num=True)
            if base == 1:
                if not nums:
                    raise _FErr("#DIV/0!")
                return sum(nums) / len(nums)
            if base == 2:
                return len(nums)
            if base == 4:
                return max(nums, default=0)
            if base == 5:
                return min(nums, default=0)
            if base == 6:
                return math.prod(nums) if nums else 0
            if base == 9:
                return sum(nums)
            if base in (7, 10):
                if len(nums) < 2:
                    raise _FErr("#DIV/0!")
                return statistics.stdev(nums) if base == 7 else statistics.variance(nums)
            if not nums:
                raise _FErr("#DIV/0!")
            return statistics.pstdev(nums) if base == 8 else statistics.pvariance(nums)
        if name == "SUMPRODUCT":
            if not args:
                raise _FErr("#N/A")
            mats: list[list[list[Any]]] = []
            for a in args:
                v = self._ev(a, sh)
                mats.append(self._mat(v) if isinstance(v, _Rng) else [[v]])
            nr, nc = len(mats[0]), len(mats[0][0]) if mats[0] else 0
            if any(len(m) != nr or (len(m[0]) if m else 0) != nc for m in mats):
                raise _FErr("#VALUE!")
            total = 0.0
            for ri in range(nr):
                for ci in range(nc):
                    prod = 1.0
                    for m in mats:
                        item = m[ri][ci]
                        if isinstance(item, bool):
                            prod *= 1.0 if item else 0.0
                        elif isinstance(item, (int, float)):
                            prod *= float(item)
                        else:
                            prod *= 0.0
                    total += prod
            return total
        if name in ("SUM", "AVERAGE", "COUNT", "MIN", "MAX", "PRODUCT", "MEDIAN"):
            nums = self._args(args, sh, num=True)
            if name == "AVERAGE":
                if not nums:
                    raise _FErr("#DIV/0!")
                return sum(nums) / len(nums)
            if name == "MEDIAN":
                if not nums:
                    raise _FErr("#NUM!")
                return statistics.median(nums)
            ops = {
                "SUM": sum(nums),
                "COUNT": len(nums),
                "MIN": min(nums, default=0),
                "MAX": max(nums, default=0),
                "PRODUCT": math.prod(nums) if nums else 0,
            }
            return ops[name]
        if name == "COUNTA":
            return sum(v not in (None, "") for v in self._args(args, sh, num=False))
        if name in ("SUMIF", "SUMIFS", "COUNTIF", "COUNTIFS", "AVERAGEIF", "AVERAGEIFS"):
            return self._cond_agg(name, args, sh)
        if name in ("AND", "OR"):
            bs = []
            for v in self._args(args, sh, num=False):
                if v not in (None, ""):
                    try:
                        bs.append(_to_bool(v))
                    except _FErr:
                        pass
            if not bs:
                raise _FErr("#VALUE!")
            return all(bs) if name == "AND" else any(bs)
        if name == "NOT":
            return not _to_bool(self._sc(args[0], sh))
        if name in ("ROUND", "ROUNDUP", "ROUNDDOWN"):
            x, d = (
                _to_num(self._sc(args[0], sh)),
                (_to_num(self._sc(args[1], sh)) if len(args) >= 2 else 0.0),
            )
            fac = 10.0 ** int(d)
            sc = x * fac
            if name == "ROUNDUP":
                return (math.ceil(sc) if sc >= 0 else math.floor(sc)) / fac
            if name == "ROUNDDOWN":
                return (math.floor(sc) if sc >= 0 else math.ceil(sc)) / fac
            return (math.floor(sc + 0.5) if sc >= 0 else math.ceil(sc - 0.5)) / fac
        if name == "INT":
            return math.floor(_to_num(self._sc(args[0], sh)))
        if name == "MOD":
            if len(args) < 2:
                raise _FErr("#N/A")
            a, b = _to_num(self._sc(args[0], sh)), _to_num(self._sc(args[1], sh))
            if b == 0:
                raise _FErr("#DIV/0!")
            return a % b
        if name == "ABS":
            return abs(_to_num(self._sc(args[0], sh)))
        if name == "VALUE":
            return _to_num(self._sc(args[0], sh))
        if name == "XLOOKUP":
            if len(args) < 3:
                raise _FErr("#N/A")
            key = self._sc(args[0], sh)
            lv, rv = self._ev(args[1], sh), self._ev(args[2], sh)
            if not isinstance(lv, _Rng) or not isinstance(rv, _Rng):
                raise _FErr("#VALUE!")
            l_items = self._cells(lv, safe=True)
            r_items = self._cells(rv, safe=True)
            for idx_x, item in enumerate(l_items):
                if _match_crit(item, key):
                    return r_items[idx_x] if idx_x < len(r_items) else None
            if len(args) >= 4:
                return self._sc(args[3], sh)
            raise _FErr("#N/A")
        if name == "VLOOKUP":
            if len(args) < 3:
                raise _FErr("#N/A")
            key, tbl = self._sc(args[0], sh), self._ev(args[1], sh)
            ci = int(_to_num(self._sc(args[2], sh)))
            approx = _to_bool(self._sc(args[3], sh)) if len(args) >= 4 else True
            if not isinstance(tbl, _Rng) or ci < 1:
                raise _FErr("#VALUE!")
            mat = self._mat(tbl)
            if not mat or ci > len(mat[0]):
                raise _FErr("#REF!")
            if not approx:
                for row in mat:
                    if _match_crit(row[0], key):
                        return row[ci - 1]
                raise _FErr("#N/A")
            found, best = False, None
            for row in mat:
                if row[0] is not None and _cmp_vals(row[0], key) <= 0:
                    found, best = True, row[ci - 1]
            if not found:
                raise _FErr("#N/A")
            return best
        if name == "INDEX":
            rv, ri = self._ev(args[0], sh), int(_to_num(self._sc(args[1], sh)))
            mat = self._mat(rv) if isinstance(rv, _Rng) else [[rv]]
            if len(args) >= 3:
                ci = int(_to_num(self._sc(args[2], sh)))
            elif len(mat) == 1:
                ri, ci = 1, ri
            else:
                ci = 1
            if not (1 <= ri <= len(mat) and 1 <= ci <= len(mat[0])):
                raise _FErr("#REF!")
            return mat[ri - 1][ci - 1]
        if name == "MATCH":
            key, rv = self._sc(args[0], sh), self._ev(args[1], sh)
            m = int(_to_num(self._sc(args[2], sh))) if len(args) >= 3 else 1
            if not isinstance(rv, _Rng):
                raise _FErr("#N/A")
            mat = self._mat(rv)
            if len(mat) > 1 and len(mat[0]) > 1:
                raise _FErr("#N/A")
            items = mat[0] if len(mat) == 1 else [r[0] for r in mat]
            if m == 0:
                for i, x in enumerate(items, 1):
                    if _match_crit(x, key):
                        return i
                raise _FErr("#N/A")
            best_i = 0
            for i, x in enumerate(items, 1):
                if x is not None and (
                    (m > 0 and _cmp_vals(x, key) <= 0) or (m < 0 and _cmp_vals(x, key) >= 0)
                ):
                    best_i = i
            if not best_i:
                raise _FErr("#N/A")
            return best_i
        if name in ("CONCAT", "CONCATENATE"):
            return "".join(_fmt_val(v) for v in self._args(args, sh, num=False))
        if name in ("LEN", "TRIM", "UPPER", "LOWER"):
            s = _fmt_val(self._sc(args[0], sh))
            return {
                "LEN": len(s),
                "TRIM": " ".join(s.strip().split()),
                "UPPER": s.upper(),
                "LOWER": s.lower(),
            }[name]
        if name in ("LEFT", "RIGHT"):
            s = _fmt_val(self._sc(args[0], sh))
            k = max(0, int(_to_num(self._sc(args[1], sh))) if len(args) >= 2 else 1)
            return s[:k] if name == "LEFT" else (s[-k:] if k else "")
        if name == "MID":
            if len(args) < 3:
                raise _FErr("#N/A")
            s = _fmt_val(self._sc(args[0], sh))
            start_pos = int(_to_num(self._sc(args[1], sh)))
            length = int(_to_num(self._sc(args[2], sh)))
            if start_pos < 1 or length < 0:
                raise _FErr("#VALUE!")
            return s[start_pos - 1 : start_pos - 1 + length]
        if name == "SUBSTITUTE":
            if len(args) < 3:
                raise _FErr("#N/A")
            s = _fmt_val(self._sc(args[0], sh))
            old = _fmt_val(self._sc(args[1], sh))
            new = _fmt_val(self._sc(args[2], sh))
            if not old:
                return s
            if len(args) >= 4:
                occ = int(_to_num(self._sc(args[3], sh)))
                if occ < 1:
                    raise _FErr("#VALUE!")
                parts = s.split(old)
                if occ >= len(parts):
                    return s
                return old.join(parts[:occ]) + new + old.join(parts[occ:])
            return s.replace(old, new)
        if name == "TODAY":
            return self.now_iso[:10]
        raise _FErr("#NAME?")


def _recalc(state: dict[str, Any], *, now_iso: str | None = None) -> None:
    ev = _Eval(state, now_iso=now_iso)
    for sh in state.get("sheets", []):
        for k, cell in sh.get("cells", {}).items():
            if _formula_of(cell):
                rs, cs = k.split(",", 1)
                val = ev.cell_safe(sh, int(rs), int(cs))
                cell["value"] = val
                cell["formatted"] = _fmt_val(val, cell.get("format"))


def _resolve_cell(
    sheet_state: dict[str, Any], sheet_title: str, a1: str
) -> tuple[dict[str, Any], int, int]:
    sh = _sheet_by_title(sheet_state, sheet_title)
    if sh is None:
        raise ToolError(f"Unknown sheet title: {sheet_title}")
    pt = _parse_pt(a1.split("!", 1)[-1])
    if pt is None or pt[0] is None or pt[1] is None:
        raise ToolError(f"Invalid cell reference: {a1}")
    return sh, pt[0], pt[1]


def evaluate_cell(
    sheet_state: dict[str, Any], sheet_title: str, a1: str, *, now_iso: str | None = None
) -> Any:
    """Evaluate one cell on `sheet_state` without mutating it (used by eval verifiers)."""
    sh, r, c = _resolve_cell(sheet_state, sheet_title, a1)
    return _Eval(sheet_state, now_iso=now_iso).cell_safe(sh, r, c)


def set_cell_raw(sheet_state: dict[str, Any], sheet_title: str, a1: str, value: Any) -> None:
    """Set a raw cell value on `sheet_state` and recalculate formulas."""
    sh, r, c = _resolve_cell(sheet_state, sheet_title, a1)
    cells, key = sh.setdefault("cells", {}), f"{r},{c}"
    if value in (None, ""):
        _clear_cell(cells, key)
    else:
        _write_cell(cells, key, value, parse_f=False)
    _recalc(sheet_state)


# --- Formula & Dimension Shifting ---


def _shift_formula(
    formula: str, *, on_target: bool, target_title: str, dim: str, start: int, delta: int
) -> str:
    is_row = dim == "ROWS"

    def _p(tok: str) -> tuple[bool, int | None, bool, int | None]:
        if m := _A1_CELL_RE.match(tok):
            return bool(m.group(1)), _col_idx(m.group(2)), bool(m.group(3)), int(m.group(4)) - 1
        if m := _A1_COL_RE.match(tok):
            return bool(m.group(1)), _col_idx(m.group(2)), False, None
        if m := _A1_ROW_RE.match(tok):
            return False, None, bool(m.group(1)), int(m.group(2)) - 1
        return False, None, False, None

    def _f(ca: bool, c: int | None, ra: bool, r: int | None) -> str:
        cs = (f"${_idx_col(c)}" if ca else _idx_col(c)) if c is not None else ""
        rs = (f"${r + 1}" if ra else f"{r + 1}") if r is not None else ""
        return cs + rs

    def _s1(idx: int | None, anch: bool, clamp_end: bool) -> int | None:
        if idx is None or anch:
            return idx
        if delta > 0:
            return idx + delta if idx >= start else idx
        end = start - delta
        if start <= idx < end:
            return start - 1 if clamp_end else start
        return idx + delta if idx >= end else idx

    def _repl(match: re.Match[str]) -> str:
        txt = match.group(0)
        if txt.startswith('"'):
            return txt
        sn, body = _split_sheet(txt)
        pre = txt[: len(txt) - len(body)] if sn is not None else ""
        if (sn is not None and sn.lower() != target_title.lower()) or (
            sn is None and not on_target
        ):
            return txt
        if ":" in body:
            a, b = body.split(":", 1)
            ca1, c1, ra1, r1 = _p(a)
            ca2, c2, ra2, r2 = _p(b)
            (ab1, i1), (ab2, i2) = ((ra1, r1), (ra2, r2)) if is_row else ((ca1, c1), (ca2, c2))
            if (
                delta < 0
                and i1 is not None
                and i2 is not None
                and not ab1
                and not ab2
                and i1 >= start
                and i2 < start - delta
            ):
                return "#REF!"
            ni1, ni2 = _s1(i1, ab1, False), _s1(i2, ab2, True)
            if ni1 is not None and ni2 is not None and ni2 < ni1:
                return "#REF!"
            r1, r2, c1, c2 = (ni1, ni2, c1, c2) if is_row else (r1, r2, ni1, ni2)
            return f"{pre}{_f(ca1, c1, ra1, r1)}:{_f(ca2, c2, ra2, r2)}"
        ca, c, ra, r = _p(body)
        anch, idx = (ra, r) if is_row else (ca, c)
        if anch or idx is None:
            return txt
        if delta < 0 and start <= idx < start - delta:
            return "#REF!"
        nidx = idx + delta if idx >= (start if delta > 0 else start - delta) else idx
        r, c = (nidx, c) if is_row else (r, nidx)
        return f"{pre}{_f(ca, c, ra, r)}"

    return "=" + _FORMULA_REF_RE.sub(_repl, formula[1:])


def _shift_gr(gr: dict[str, Any], sid: int, dim: str, start: int, delta: int) -> bool:
    if gr.get("sheetId") != sid:
        return True
    sk, ek = (
        ("startRowIndex", "endRowIndex")
        if dim == "ROWS"
        else ("startColumnIndex", "endColumnIndex")
    )
    sv, ev = gr.get(sk), gr.get(ek)
    if delta > 0:
        if sv is not None and sv >= start:
            gr[sk] = sv + delta
        if ev is not None and ev > start:
            gr[ek] = ev + delta
        return True
    end = start - delta
    if sv is not None and ev is not None and sv >= start and ev <= end:
        return False
    if sv is not None:
        gr[sk] = start if start <= sv < end else (sv + delta if sv >= end else sv)
    if ev is not None:
        gr[ek] = start if start < ev <= end else (ev + delta if ev > end else ev)
    return gr.get(sk) is None or gr.get(ek) is None or gr[ek] > gr[sk]


def _parse_anchor(anchor: str | None) -> dict[str, int] | None:
    if not anchor:
        return None
    try:
        d = json.loads(anchor)
        if isinstance(d, dict) and {"sheetId", "rowIndex", "columnIndex"} <= set(d):
            return {k: int(d[k]) for k in ("sheetId", "rowIndex", "columnIndex")}
    except (ValueError, TypeError):
        return None
    return None


def _shift_dim(
    state: dict[str, Any],
    threads: list[DriveCommentThread],
    *,
    sid: int,
    dim: str,
    start: int,
    end: int,
    is_insert: bool,
    inherit_before: bool = False,
) -> None:
    if dim not in ("ROWS", "COLUMNS"):
        raise ToolError(f"Invalid dimension: {dim!r}.")
    sh = _sheet_by_id(state, sid)
    rc, cc = _dims(sh)
    is_row = dim == "ROWS"
    cur = rc if is_row else cc
    if start < 0 or end <= start:
        raise ToolError(f"Invalid dimension range [{start}, {end}).")
    if is_insert:
        if inherit_before and start == 0:
            raise ToolError("inheritFromBefore cannot be true when startIndex is 0.")
        if start > cur:
            raise ToolError(f"startIndex {start} exceeds current count {cur}.")
        delta = end - start
    else:
        if end > cur or end - start >= cur:
            raise ToolError(f"Invalid deleteDimension bounds [{start}, {end}) for count {cur}.")
        delta = -(end - start)
    sh["properties"]["gridProperties"]["rowCount" if is_row else "columnCount"] = cur + delta
    cut = start if is_insert else end

    new_cells: dict[str, Any] = {}
    for k, cell in sh.get("cells", {}).items():
        rs, cs = k.split(",", 1)
        r, c = int(rs), int(cs)
        ax = r if is_row else c
        if not is_insert and start <= ax < end:
            continue
        if ax >= cut:
            r, c = (r + delta, c) if is_row else (r, c + delta)
        new_cells[f"{r},{c}"] = cell
    if is_insert:
        src_ax = start - 1 if inherit_before else start + delta
        for k, cell in list(new_cells.items()):
            rs, cs = k.split(",", 1)
            r, c = int(rs), int(cs)
            if (r if is_row else c) == src_ax and cell.get("format"):
                for off in range(delta):
                    nr, nc = (start + off, c) if is_row else (r, start + off)
                    fmt = copy.deepcopy(cell["format"])
                    new_cells.setdefault(
                        f"{nr},{nc}",
                        {
                            "raw": None,
                            "formula": None,
                            "value": None,
                            "formatted": "",
                            "format": fmt,
                        },
                    )
    sh["cells"] = new_cells

    mk = "rowMetadata" if is_row else "columnMetadata"
    if mk in sh:
        sh[mk] = {
            str(int(k) + delta if int(k) >= cut else int(k)): v
            for k, v in sh[mk].items()
            if is_insert or not (start <= int(k) < end)
        }
    sh["merges"] = [m for m in sh.get("merges", []) if _shift_gr(m, sid, dim, start, delta)]
    for lk in ("bandedRanges", "protectedRanges"):
        sh[lk] = [
            x
            for x in sh.get(lk, [])
            if "range" not in x or _shift_gr(x["range"], sid, dim, start, delta)
        ]
    if sh.get("basicFilter") and not _shift_gr(
        sh["basicFilter"].get("range", {}), sid, dim, start, delta
    ):
        sh["basicFilter"] = None
    for rule in sh.get("conditionalFormatRules", []):
        rule["ranges"] = [
            rg for rg in rule.get("ranges", []) if _shift_gr(rg, sid, dim, start, delta)
        ]
    state["namedRanges"] = [
        nr
        for nr in state.get("namedRanges", [])
        if _shift_gr(nr.get("range", {}), sid, dim, start, delta)
    ]
    for th in threads:
        coord = _parse_anchor(th.anchor)
        if coord and coord["sheetId"] == sid:
            ck = "rowIndex" if is_row else "columnIndex"
            if coord[ck] >= cut:
                coord[ck] += delta
                th.anchor = json.dumps(coord, separators=(",", ":"))
    title = sh["properties"]["title"]
    for other in state.get("sheets", []):
        on_t = other["properties"]["sheetId"] == sid
        for cell in other.get("cells", {}).values():
            if f := _formula_of(cell):
                cell["formula"] = cell["raw"] = _shift_formula(
                    f, on_target=on_t, target_title=title, dim=dim, start=start, delta=delta
                )


# --- 9 Official Tool Handlers ---


def get_values(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, _, state = _require_sheet(world, args["spreadsheetId"])
    pr = _parse_range(args["range"], state)
    ev, (mr, mc) = _Eval(state, now_iso=ws.now_iso()), _max_pop(pr.sheet)
    rows: list[list[Any]] = []
    for r in range(pr.r1, min(pr.r2, mr)):
        row: list[Any] = []
        for c in range(pr.c1, min(pr.c2, mc)):
            cell = pr.sheet.get("cells", {}).get(f"{r},{c}")
            if not _has_data(cell):
                row.append("")
            elif _formula_of(cell):
                row.append(
                    _fmt_val(ev.cell_safe(pr.sheet, r, c), cell.get("format") if cell else None)
                )
            else:
                assert cell is not None
                row.append(cell["formatted"] or _fmt_val(_static_val(cell), cell.get("format")))
        while row and row[-1] == "":
            row.pop()
        rows.append(row)
    while rows and not rows[-1]:
        rows.pop()
    out: dict[str, Any] = {
        "range": _fmt_a1(pr.sheet["properties"]["title"], pr.r1, pr.c1, pr.r2, pr.c2)
    }
    if rows:
        out["values"] = rows
    return out


def _grid_data(sh: dict[str, Any], ev: _Eval, r1: int, c1: int, r2: int, c2: int) -> dict[str, Any]:
    cells, mr, mc = sh.get("cells", {}), r1, c1
    for k, cell in cells.items():
        if _has_data(cell) or cell.get("format") or cell.get("note"):
            rs, cs = k.split(",", 1)
            r, c = int(rs), int(cs)
            if r1 <= r < r2 and c1 <= c < c2:
                mr, mc = max(mr, r + 1), max(mc, c + 1)
    row_data: list[dict[str, Any]] = []
    for r in range(r1, mr):
        vals: list[dict[str, Any]] = []
        for c in range(c1, mc):
            cell = cells.get(f"{r},{c}")
            if not cell or not (_has_data(cell) or cell.get("format") or cell.get("note")):
                vals.append({})
                continue
            if f := _formula_of(cell):
                eff = ev.cell_safe(sh, r, c)
                uev, ev_o, fv = (
                    _ext_val(f, is_f=True),
                    _ext_val(eff),
                    _fmt_val(eff, cell.get("format")),
                )
            else:
                sv = _static_val(cell)
                uev = ev_o = _ext_val(sv)
                fv = cell.get("formatted") or _fmt_val(sv, cell.get("format"))
            vals.append(
                drop_none(
                    {
                        "userEnteredValue": uev,
                        "effectiveValue": ev_o,
                        "formattedValue": fv or None,
                        "userEnteredFormat": copy.deepcopy(cell["format"])
                        if cell.get("format")
                        else None,
                        "note": cell.get("note"),
                    }
                )
            )
        while vals and not vals[-1]:
            vals.pop()
        row_data.append({"values": vals} if vals else {})
    while row_data and not row_data[-1]:
        row_data.pop()
    return drop_none({"startRow": r1, "startColumn": c1, "rowData": row_data or None})


def _comment_out(th: DriveCommentThread) -> dict[str, Any]:
    return drop_none(
        {
            "commentId": th.id,
            "content": th.content,
            "authorEmail": th.author_email,
            "authorName": th.author_name,
            "createdTime": th.created_time,
            "modifiedTime": th.modified_time,
            "status": th.status,
            "resolved": th.status == "RESOLVED",
            "assigneeEmailAddress": th.assignee_email,
            "coordinate": _parse_anchor(th.anchor),
            "replies": [
                drop_none(
                    {
                        "postId": rp.id,
                        "content": rp.content,
                        "authorEmail": rp.author_email,
                        "authorName": rp.author_name,
                        "createdTime": rp.created_time,
                        "modifiedTime": rp.modified_time,
                        "commentAction": rp.action,
                    }
                )
                for rp in th.replies
            ],
        }
    )


def get_spreadsheet(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"])
    pr_list = [_parse_range(r, state) for r in (args.get("ranges") or [])]
    fpaths = _parse_mask(args["fields"]) if args.get("fields") else []
    wants_grid = bool(args.get("includeGridData")) or any("data" in p.split(".") for p in fpaths)
    ev = _Eval(state, now_iso=ws.now_iso()) if wants_grid else None
    by_sid: dict[int, list[_Rng]] = {}
    for pr in pr_list:
        by_sid.setdefault(pr.sheet["properties"]["sheetId"], []).append(pr)

    sheets_out = []
    for sh in sorted(state.get("sheets", []), key=lambda s: s["properties"].get("index", 0)):
        sid = sh["properties"]["sheetId"]
        cfr = sh.get("conditionalFormatRules") or sh.get("conditionalFormats")
        item = drop_none(
            {
                "properties": _strip_none({"sheetType": "GRID", **copy.deepcopy(sh["properties"])}),
                "merges": copy.deepcopy(sh["merges"]) if sh.get("merges") else None,
                "conditionalFormats": copy.deepcopy(cfr) if cfr else None,
                "bandedRanges": copy.deepcopy(sh["bandedRanges"])
                if sh.get("bandedRanges")
                else None,
                "basicFilter": copy.deepcopy(sh["basicFilter"]) if sh.get("basicFilter") else None,
                "protectedRanges": copy.deepcopy(sh["protectedRanges"])
                if sh.get("protectedRanges")
                else None,
            }
        )
        if wants_grid and ev is not None:
            if pr_list:
                if sid in by_sid:
                    item["data"] = [_grid_data(sh, ev, p.r1, p.c1, p.r2, p.c2) for p in by_sid[sid]]
            else:
                item["data"] = [_grid_data(sh, ev, 0, 0, *_dims(sh))]
        sheets_out.append(item)

    props = state.get("properties", {})
    content = _strip_none(
        drop_none(
            {
                "spreadsheetId": rec.id,
                "properties": {
                    "title": rec.title,
                    "locale": props.get("locale", ws.account.locale.replace("-", "_")),
                    "autoRecalc": props.get("autoRecalc", "ON_CHANGE"),
                    "timeZone": props.get("timeZone", ws.account.timezone),
                },
                "sheets": sheets_out,
                "spreadsheetUrl": file_view_url(rec.id, MIME_SHEET),
                "namedRanges": copy.deepcopy(state["namedRanges"])
                if state.get("namedRanges")
                else None,
                "comments": [_comment_out(th) for th in rec.comment_threads]
                if args.get("commentsIncluded")
                else None,
            }
        )
    )
    return {"content": _project(content, fpaths) if fpaths else content}


def _write_2d(
    ws: WorkspaceState,
    rec: WorkspaceFile,
    state: dict[str, Any],
    rng: str,
    mat: list[list[Any]],
    *,
    parse_f: bool,
) -> dict[str, Any]:
    pr = _parse_range(rng, state)
    nr, nc = len(mat), max((len(r) for r in mat), default=0)
    if pr.b_rows and nr > pr.r2 - pr.r1:
        raise ToolError(f"Range [{rng}] overflowed at row {pr.r1 + nr}.")
    if pr.b_cols and nc > pr.c2 - pr.c1:
        raise ToolError(f"Range [{rng}] overflowed at column {_idx_col(pr.c1 + nc - 1)}.")
    if parse_f:
        for row in mat:
            for val in row:
                _validate_formula_fns(val)
    before_state = copy.deepcopy(state)
    _ensure_grid(pr.sheet, pr.r1 + nr, pr.c1 + nc)
    cells, updated = pr.sheet.setdefault("cells", {}), 0
    for dr, row in enumerate(mat):
        for dc, val in enumerate(row):
            if val is not None:
                _write_cell(cells, f"{pr.r1 + dr},{pr.c1 + dc}", val, parse_f=parse_f)
                updated += 1
    _recalc(state, now_iso=ws.now_iso())
    if state != before_state:
        _commit(ws, rec)
    ur = _fmt_a1(
        pr.sheet["properties"]["title"], pr.r1, pr.c1, pr.r1 + max(nr, 1), pr.c1 + max(nc, 1)
    )
    return {
        "content": {
            "spreadsheetId": rec.id,
            "updatedRange": ur,
            "updatedRows": nr,
            "updatedColumns": nc,
            "updatedCells": updated,
            "status": "OK",
        }
    }


def update_values(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"], writable=True)
    return _write_2d(ws, rec, state, args["range"], args["values"], parse_f=False)


def update_formulas(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"], writable=True)
    return _write_2d(ws, rec, state, args["range"], args["formulas"], parse_f=True)


def append_values(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"], writable=True)
    pr = _parse_range(args["range"], state)
    values, sh = args["values"], pr.sheet
    cells, title = sh.setdefault("cells", {}), sh["properties"]["title"]
    tbl: tuple[int, int, int, int] | None = None
    if pr.single:
        r0, c0 = pr.r1, pr.c1
        if _has_data(cells.get(f"{r0},{c0}")):
            cs = c0
            while cs > 0 and _has_data(cells.get(f"{r0},{cs - 1}")):
                cs -= 1
            ce = c0 + 1
            while _has_data(cells.get(f"{r0},{ce}")):
                ce += 1
            re_ = r0 + 1
            while any(_has_data(cells.get(f"{re_},{c}")) for c in range(cs, ce)):
                re_ += 1
            tbl, wr, wc = (r0, cs, re_, ce), re_, cs
        else:
            wr, wc = r0, c0
    else:
        pop = [
            (r, c)
            for k, cell in cells.items()
            if _has_data(cell)
            for r, c in [tuple(int(x) for x in k.split(",", 1))]
            if pr.r1 <= r < pr.r2 and pr.c1 <= c < pr.c2
        ]
        if pop:
            r0 = min(r for r, _ in pop)
            c0 = min(c for _, c in pop)
            re_ = max(r for r, _ in pop) + 1
            ce = max(c for _, c in pop) + 1
            while any(_has_data(cells.get(f"{re_},{c}")) for c in range(c0, ce)):
                re_ += 1
            tbl = (r0, c0, re_, ce)
            wr, wc = re_, c0
        else:
            wr, wc = pr.r1, pr.c1
    nr, nc = len(values), max((len(r) for r in values), default=0)
    _ensure_grid(sh, wr + nr, wc + nc)
    updated = 0
    for dr, row in enumerate(values):
        for dc, val in enumerate(row):
            if val is not None:
                _write_cell(cells, f"{wr + dr},{wc + dc}", val, parse_f=False)
                updated += 1
    _recalc(state, now_iso=ws.now_iso())
    _commit(ws, rec)
    ur = _fmt_a1(title, wr, wc, wr + max(nr, 1), wc + max(nc, 1))
    content = drop_none(
        {
            "spreadsheetId": rec.id,
            "tableRange": _fmt_a1(title, *tbl) if tbl is not None else None,
            "updates": {
                "spreadsheetId": rec.id,
                "updatedRange": ur,
                "updatedRows": nr,
                "updatedColumns": nc,
                "updatedCells": updated,
            },
            "status": "OK",
        }
    )
    return {"content": content}


def batch_clear_values(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"], writable=True)
    parsed = [_parse_range(r, state) for r in args["ranges"]]
    before_state = copy.deepcopy(state)
    cleared = []
    for pr in parsed:
        cells = pr.sheet.get("cells", {})
        for k in list(cells):
            rs, cs = k.split(",", 1)
            if pr.r1 <= int(rs) < pr.r2 and pr.c1 <= int(cs) < pr.c2:
                _clear_cell(cells, k)
        cleared.append(_fmt_a1(pr.sheet["properties"]["title"], pr.r1, pr.c1, pr.r2, pr.c2))
    _recalc(state, now_iso=ws.now_iso())
    if state != before_state:
        _commit(ws, rec)
    return {"content": {"spreadsheetId": rec.id, "clearedRanges": cleared, "status": "OK"}}


def insert_dimension(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"], writable=True)
    _shift_dim(
        state,
        rec.comment_threads,
        sid=args["sheetId"],
        dim=args["dimension"],
        start=args["startIndex"],
        end=args["endIndex"],
        is_insert=True,
        inherit_before=bool(args.get("inheritFromBefore", False)),
    )
    _recalc(state, now_iso=ws.now_iso())
    _commit(ws, rec)
    return {"content": {"spreadsheetId": rec.id, "replies": [{}], "status": "OK"}}


def _rewrite_sids(sh: dict[str, Any], nid: int) -> None:
    for m in sh.get("merges", []):
        m["sheetId"] = nid
    for key in ("bandedRanges", "protectedRanges"):
        for item in sh.get(key, []):
            if "range" in item:
                item["range"]["sheetId"] = nid
    if sh.get("basicFilter") and "range" in sh["basicFilter"]:
        sh["basicFilter"]["range"]["sheetId"] = nid
    for rule in sh.get("conditionalFormatRules", []):
        for rg in rule.get("ranges", []):
            rg["sheetId"] = nid


def copy_sheet_to_another_spreadsheet(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, _, src_state = _require_sheet(world, args["spreadsheetId"])
    _, dst_rec, dst_state = _require_sheet(world, args["destinationSpreadsheetId"], writable=True)
    src = _sheet_by_id(src_state, args["sheetId"])
    dup = copy.deepcopy(src)
    nid = _new_sid(ws, dst_state)
    dup["properties"].update(sheetId=nid, title=_dedup_copy(dst_state, src["properties"]["title"]))
    _rewrite_sids(dup, nid)
    _place_sheet(dst_state, dup)
    _recalc(dst_state, now_iso=ws.now_iso())
    _commit(ws, dst_rec)
    props = _strip_none({"sheetType": "GRID", **copy.deepcopy(dup["properties"])})
    return {"content": {**props, "status": "OK"}}


# --- update_spreadsheet (atomic copy-on-write batchUpdate) ---


def _apply_cell_data(cells: dict[str, Any], key: str, data: dict[str, Any], mask: str) -> None:
    paths = _parse_mask(mask)
    if not paths:
        raise ToolError("Field mask `fields` must be non-empty.")
    wild = "*" in paths
    blank = {"raw": None, "formula": None, "value": None, "formatted": "", "format": {}}
    cell = cells.setdefault(key, dict(blank))
    if wild or any(p == "userEnteredValue" or p.startswith("userEnteredValue.") for p in paths):
        ev = data.get("userEnteredValue")
        if ev is not None:
            if "formulaValue" in ev:
                f = str(ev["formulaValue"])
                full_f = f if f.startswith("=") else "=" + f
                _validate_formula_fns(full_f)
                _write_cell(cells, key, full_f, parse_f=True)
            elif "numberValue" in ev:
                _write_cell(cells, key, ev["numberValue"], parse_f=False)
            elif "boolValue" in ev:
                _write_cell(cells, key, bool(ev["boolValue"]), parse_f=False)
            elif "stringValue" in ev:
                _write_cell(cells, key, str(ev["stringValue"]), parse_f=False)
            else:
                _clear_cell(cells, key)
            cell = cells.setdefault(key, dict(blank))
        else:
            _clear_cell(cells, key)
            cell = cells.get(key)
    if cell is None:
        return
    fmt_p = [p[18:] for p in paths if p.startswith("userEnteredFormat.")]
    if wild or "userEnteredFormat" in paths:
        if "userEnteredFormat" in data:
            cell["format"] = copy.deepcopy(data["userEnteredFormat"])
        else:
            cell["format"] = {}
    elif fmt_p:
        _apply_mask(
            cell.setdefault("format", {}), data.get("userEnteredFormat") or {}, ",".join(fmt_p)
        )
    if wild or "note" in paths:
        if data.get("note"):
            cell["note"] = str(data["note"])
        else:
            cell.pop("note", None)
    if not _formula_of(cell) and _static_val(cell) is not None:
        cell["formatted"] = _fmt_val(_static_val(cell), cell.get("format"))
    if not _has_data(cell) and not (
        cell.get("format") or cell.get("note") or cell.get("dataValidation")
    ):
        cells.pop(key, None)


def _op_sort(state: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    pr = _grid_bounds(state, body.get("range", {}))
    specs = body.get("sortSpecs") or []
    if not specs:
        raise ToolError("sortRange requires non-empty `sortSpecs`.")
    cells, (_, cc) = pr.sheet.setdefault("cells", {}), _dims(pr.sheet)
    rows = [
        {c: cells.pop(f"{r},{c}") for c in range(pr.c1, pr.c2) if f"{r},{c}" in cells}
        for r in range(pr.r1, pr.r2)
    ]
    non_empty = [rm for rm in rows if any(_has_data(v) for v in rm.values())]
    empty = [rm for rm in rows if not any(_has_data(v) for v in rm.values())]
    for spec in reversed(specs):
        dim = int(spec.get("dimensionIndex", pr.c1))
        if not (0 <= dim < cc):
            raise ToolError(f"Invalid sortSpec dimensionIndex: {dim}")
        desc = str(spec.get("sortOrder", "ASCENDING")).upper() == "DESCENDING"

        def _val(rm: dict[int, dict[str, Any]], d: int = dim) -> Any:
            return rm[d].get("value") if d in rm and _has_data(rm[d]) else None

        def _key(rm: dict[int, dict[str, Any]], fn: Any = _val) -> tuple[int, float, str]:
            v = fn(rm)
            if isinstance(v, bool):
                return (2, float(v), "")
            return (0, float(v), "") if isinstance(v, (int, float)) else (1, 0.0, str(v).lower())

        pop = [rm for rm in non_empty if _val(rm) is not None]
        pop.sort(key=_key, reverse=desc)
        non_empty = pop + [rm for rm in non_empty if _val(rm) is None]
    for i, rm in enumerate(non_empty + empty):
        for c, cell in rm.items():
            cells[f"{pr.r1 + i},{c}"] = cell
    return {}


def _op_find_replace(state: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    if "find" not in body or "replacement" not in body:
        raise ToolError("findReplace requires `find` and `replacement`.")
    if sum(k in body for k in ("range", "sheetId", "allSheets")) != 1:
        raise ToolError("findReplace requires exactly one of `range`, `sheetId`, or `allSheets`.")
    if "range" in body:
        pr = _grid_bounds(state, body["range"])
        targets = [(pr.sheet, pr.r1, pr.c1, pr.r2, pr.c2)]
    elif "sheetId" in body:
        sh = _sheet_by_id(state, body["sheetId"])
        targets = [(sh, 0, 0, *_dims(sh))]
    else:
        if not body.get("allSheets"):
            raise ToolError("findReplace `allSheets` must be true.")
        targets = [(sh, 0, 0, *_dims(sh)) for sh in state["sheets"]]
    pat = str(body["find"]) if body.get("searchByRegex") else re.escape(str(body["find"]))
    if body.get("matchEntireCell"):
        pat = rf"\A(?:{pat})\Z"
    try:
        rx = re.compile(pat, 0 if body.get("matchCase") else re.IGNORECASE)
    except re.error as exc:
        raise ToolError(f"Invalid findReplace regex: {exc}") from exc
    repl, inc_f = str(body["replacement"]), bool(body.get("includeFormulas"))
    vc = fc = occ = 0
    rset: set[tuple[int, int]] = set()
    sset: set[int] = set()
    for sh, r1, c1, r2, c2 in targets:
        sid = sh["properties"]["sheetId"]
        for k, cell in list(sh.get("cells", {}).items()):
            rs, cs = k.split(",", 1)
            r, c = int(rs), int(cs)
            if not (r1 <= r < r2 and c1 <= c < c2):
                continue
            if f := _formula_of(cell):
                if inc_f:
                    nf, n = rx.subn(repl, f)
                    if n:
                        cell["formula"] = cell["raw"] = nf
                        fc, occ = fc + 1, occ + n
                        rset.add((sid, r))
                        sset.add(sid)
            elif _has_data(cell):
                nt, n = rx.subn(repl, cell.get("formatted") or _fmt_val(_static_val(cell)))
                if n:
                    _write_cell(sh["cells"], k, nt, parse_f=False)
                    vc, occ = vc + 1, occ + n
                    rset.add((sid, r))
                    sset.add(sid)
    return {
        "findReplace": {
            "valuesChanged": vc,
            "formulasChanged": fc,
            "rowsChanged": len(rset),
            "sheetsChanged": len(sset),
            "occurrencesChanged": occ,
        }
    }


def _op_comment(
    ws: WorkspaceState,
    state: dict[str, Any],
    threads: list[DriveCommentThread],
    op: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    me, ts = ws.self_person(), ws.tick_iso()
    if op == "insertComment":
        coord = body.get("coordinate")
        if not isinstance(coord, dict) or not {"sheetId", "rowIndex", "columnIndex"} <= set(coord):
            raise ToolError("insertComment requires `coordinate` (sheetId, rowIndex, columnIndex).")
        _sheet_by_id(state, coord["sheetId"])
        if int(coord["rowIndex"]) < 0 or int(coord["columnIndex"]) < 0 or not body.get("content"):
            raise ToolError("insertComment requires non-negative coordinate and non-empty content.")
        cid = ws.id_mint.drive_comment_id(ws.id_mint.next_key("comment"))
        anc = json.dumps(
            {k: int(coord[k]) for k in ("sheetId", "rowIndex", "columnIndex")},
            separators=(",", ":"),
        )
        threads.append(
            DriveCommentThread(
                id=cid,
                author_email=me.email,
                author_name=me.name,
                content=str(body["content"]),
                created_time=ts,
                modified_time=ts,
                status="OPEN",
                anchor=anc,
                assignee_email=body.get("assigneeEmailAddress"),
            )
        )
        return {"insertComment": {"commentId": cid, "postId": cid}}
    th = next((t for t in threads if t.id == str(body.get("commentId", ""))), None)
    if th is None:
        raise ToolError(f"Comment thread not found: {body.get('commentId')}")
    if op == "addCommentReply":
        post = body.get("post")
        if not isinstance(post, dict):
            raise ToolError("addCommentReply requires `post`.")
        act, txt = post.get("commentAction"), str(post.get("content") or "")
        if act not in (None, "RESOLVE", "REOPEN") or (not txt and act is None):
            raise ToolError("Invalid addCommentReply post.")
        if act in ("RESOLVE", "REOPEN"):
            th.status = "RESOLVED" if act == "RESOLVE" else "OPEN"
        if "assigneeEmail" in post:
            th.assignee_email = post["assigneeEmail"]
        pid = ws.id_mint.drive_reply_id(ws.id_mint.next_key("reply"))
        th.replies.append(
            DriveCommentReply(
                id=pid,
                author_email=me.email,
                author_name=me.name,
                content=txt,
                created_time=ts,
                modified_time=ts,
                action=act,
            )
        )
        th.modified_time = ts
        return {"addCommentReply": {"commentId": th.id, "postId": pid}}
    if op == "updateCommentPost":
        pid, txt = str(body.get("postId", "")), str(body.get("content", ""))
        if not txt:
            raise ToolError("updateCommentPost requires non-empty `content`.")
        if pid == th.id:
            th.content, th.modified_time = txt, ts
            return {}
        rp = next((r for r in th.replies if r.id == pid), None)
        if rp is None:
            raise ToolError(f"Comment post not found: {pid}")
        rp.content, rp.modified_time, th.modified_time = txt, ts, ts
        return {}
    if op == "deleteComment":
        threads.remove(th)
        return {}
    rp = next((r for r in th.replies if r.id == str(body.get("postId", ""))), None)
    if rp is None:
        raise ToolError(f"Comment reply not found: {body.get('postId')}")
    th.replies.remove(rp)
    th.modified_time = ts
    return {}


def _exec_op(
    ws: WorkspaceState,
    state: dict[str, Any],
    title_box: list[str],
    threads: list[DriveCommentThread],
    op: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ToolError(f"Payload for {op} must be an object.")
    if op == "updateSpreadsheetProperties":
        if "properties" not in body or not body.get("fields"):
            raise ToolError("updateSpreadsheetProperties requires `properties` and `fields`.")
        props = state.setdefault("properties", {})
        _apply_mask(props, body["properties"], body["fields"])
        if props.get("title"):
            title_box[0] = str(props["title"])
        return {}
    if op == "addSheet":
        if set(body) - {"properties"}:
            raise ToolError("addSheet only accepts an optional `properties` object.")
        props = copy.deepcopy(body.get("properties") or {})
        sid = _new_sid(ws, state, props.get("sheetId"))
        used_t = {s["properties"]["title"].lower() for s in state["sheets"]}
        title = props.get("title")
        if title is None:
            n = len(state["sheets"]) + 1
            while f"sheet{n}" in used_t:
                n += 1
            title = f"Sheet{n}"
        elif str(title).lower() in used_t:
            raise ToolError(f"Duplicate sheet title: {title!r}")
        gp = {"rowCount": 1000, "columnCount": 26, **(props.get("gridProperties") or {})}
        sh: dict[str, Any] = {
            "properties": {
                **props,
                "sheetId": sid,
                "title": str(title),
                "sheetType": "GRID",
                "gridProperties": gp,
            },
            "cells": {},
            "merges": [],
            "bandedRanges": [],
            "basicFilter": None,
            "conditionalFormatRules": [],
            "protectedRanges": [],
        }
        _place_sheet(state, sh, props.get("index"))
        return {"addSheet": {"properties": _strip_none(copy.deepcopy(sh["properties"]))}}
    if op == "deleteSheet":
        sh = _sheet_by_id(state, body.get("sheetId"))
        if len(state["sheets"]) <= 1:
            raise ToolError("Cannot delete the only sheet in a spreadsheet.")
        state["sheets"].remove(sh)
        for i, s in enumerate(state["sheets"]):
            s["properties"]["index"] = i
        return {}
    if op == "duplicateSheet":
        src = _sheet_by_id(state, body.get("sourceSheetId"))
        dup = copy.deepcopy(src)
        nid = _new_sid(ws, state, body.get("newSheetId"))
        if "newSheetName" in body:
            nt = str(body["newSheetName"])
            if _sheet_by_title(state, nt) is not None:
                raise ToolError(f"Duplicate sheet title: {nt!r}")
        else:
            nt = _dedup_copy(state, src["properties"]["title"])
        dup["properties"].update(sheetId=nid, title=nt)
        _rewrite_sids(dup, nid)
        _place_sheet(state, dup, body.get("insertSheetIndex"))
        return {
            "duplicateSheet": {
                "properties": _strip_none({"sheetType": "GRID", **copy.deepcopy(dup["properties"])})
            }
        }
    if op == "updateSheetProperties":
        props, fields = body.get("properties"), body.get("fields")
        if not isinstance(props, dict) or "sheetId" not in props or not fields:
            raise ToolError("updateSheetProperties requires `properties.sheetId` and `fields`.")
        sh = _sheet_by_id(state, props["sheetId"])
        paths = _parse_mask(fields)
        if ("title" in paths or "*" in paths) and "title" in props:
            other = _sheet_by_title(state, str(props["title"]))
            if other is not None and other is not sh:
                raise ToolError(f"Duplicate sheet title: {props['title']!r}")
        _apply_mask(sh["properties"], props, fields)
        if ("index" in paths or "*" in paths) and "index" in props:
            state["sheets"].remove(sh)
            _place_sheet(state, sh, max(0, min(int(props["index"]), len(state["sheets"]))))
        return {}
    if op in ("updateCells", "appendCells"):
        if not body.get("fields"):
            raise ToolError(f"{op} requires `fields`.")
        if op == "appendCells":
            if "rows" not in body:
                raise ToolError("appendCells requires `rows` and `fields`.")
            sh = _sheet_by_id(state, body.get("sheetId"))
            r0, c0, rl, cl = _max_pop(sh)[0], 0, None, None
        elif ("start" in body) == ("range" in body):
            raise ToolError("updateCells requires exactly one of `start` or `range`.")
        elif "start" in body:
            if "rows" not in body:
                raise ToolError("updateCells with `start` requires `rows` and `fields`.")
            st = body["start"]
            sh = _sheet_by_id(state, st["sheetId"])
            r0, c0, rl, cl = int(st.get("rowIndex", 0)), int(st.get("columnIndex", 0)), None, None
        else:
            pr = _grid_bounds(state, body["range"])
            sh, r0, c0 = pr.sheet, pr.r1, pr.c1
            rl, cl = (pr.r2 if pr.b_rows else None), (pr.c2 if pr.b_cols else None)
            if "rows" not in body:
                cells = sh.setdefault("cells", {})
                r2, c2 = pr.r2, pr.c2
                if (r2 - pr.r1) * (c2 - pr.c1) > 2000:
                    mr, mc = _max_pop(pr.sheet)
                    r2 = r2 if pr.b_rows else min(r2, max(pr.r1 + 1, mr + 1))
                    c2 = c2 if pr.b_cols else min(c2, max(pr.c1 + 1, mc + 1))
                for r in range(pr.r1, r2):
                    for c in range(pr.c1, c2):
                        _apply_cell_data(cells, f"{r},{c}", {}, body["fields"])
                return {}
        cells = sh.setdefault("cells", {})
        for dr, row in enumerate(body["rows"]):
            if rl is not None and r0 + dr >= rl:
                break
            for dc, cd in enumerate(row.get("values") or []):
                if cl is not None and c0 + dc >= cl:
                    break
                _ensure_grid(sh, r0 + dr + 1, c0 + dc + 1)
                _apply_cell_data(cells, f"{r0 + dr},{c0 + dc}", cd, body["fields"])
        return {}
    if op == "repeatCell":
        if "range" not in body or "cell" not in body or not body.get("fields"):
            raise ToolError("repeatCell requires `range`, `cell`, and `fields`.")
        pr = _grid_bounds(state, body["range"])
        r2, c2 = pr.r2, pr.c2
        if (r2 - pr.r1) * (c2 - pr.c1) > 2000:
            mr, mc = _max_pop(pr.sheet)
            r2 = r2 if pr.b_rows else min(r2, max(pr.r1 + 1, mr + 20))
            c2 = c2 if pr.b_cols else min(c2, max(pr.c1 + 1, mc + 10))
        cells = pr.sheet.setdefault("cells", {})
        for r in range(pr.r1, r2):
            for c in range(pr.c1, c2):
                _apply_cell_data(cells, f"{r},{c}", body["cell"], body["fields"])
        return {}
    if op in ("insertDimension", "deleteDimension"):
        dr = body.get("range")
        if not isinstance(dr, dict):
            raise ToolError(f"{op} requires `range`.")
        _shift_dim(
            state,
            threads,
            sid=dr["sheetId"],
            dim=dr["dimension"],
            start=dr["startIndex"],
            end=dr["endIndex"],
            is_insert=(op == "insertDimension"),
            inherit_before=bool(body.get("inheritFromBefore", False)),
        )
        return {}
    if op == "appendDimension":
        if body.get("dimension") not in ("ROWS", "COLUMNS") or int(body.get("length", 0)) <= 0:
            raise ToolError("appendDimension requires valid `dimension` and positive `length`.")
        sh = _sheet_by_id(state, body.get("sheetId"))
        k = "rowCount" if body["dimension"] == "ROWS" else "columnCount"
        gp = sh["properties"].setdefault("gridProperties", {"rowCount": 1000, "columnCount": 26})
        gp[k] = int(gp.get(k, 1000 if k == "rowCount" else 26)) + int(body["length"])
        return {}
    if op in ("updateDimensionProperties", "autoResizeDimensions"):
        dr = body.get("range" if op == "updateDimensionProperties" else "dimensions")
        if not isinstance(dr, dict) or dr.get("dimension") not in ("ROWS", "COLUMNS"):
            raise ToolError(f"{op} requires a valid DimensionRange.")
        sh = _sheet_by_id(state, dr["sheetId"])
        si, ei = int(dr.get("startIndex", 0)), int(dr["endIndex"])
        if si < 0 or ei <= si:
            raise ToolError(f"Invalid dimension range [{si}, {ei}).")
        is_row = dr["dimension"] == "ROWS"
        meta = sh.setdefault("rowMetadata" if is_row else "columnMetadata", {})
        if op == "updateDimensionProperties":
            if not body.get("fields") or "properties" not in body:
                raise ToolError("updateDimensionProperties requires `properties` and `fields`.")
            for idx in range(si, ei):
                _apply_mask(meta.setdefault(str(idx), {}), body["properties"], body["fields"])
        else:
            for idx in range(si, ei):
                lens = [
                    len(c.get("formatted") or _fmt_val(_static_val(c)))
                    for k, c in sh.get("cells", {}).items()
                    if int(k.split(",")[0 if is_row else 1]) == idx and _has_data(c)
                ]
                meta.setdefault(str(idx), {})["pixelSize"] = (
                    21 if is_row else max(100, min(400, max(lens, default=0) * 8 + 16))
                )
        return {}
    if op in ("mergeCells", "unmergeCells"):
        pr = _grid_bounds(state, body.get("range", {}))
        sid = pr.sheet["properties"]["sheetId"]
        merges = [
            m
            for m in pr.sheet.get("merges", [])
            if m.get("endRowIndex", 0) <= pr.r1
            or m.get("startRowIndex", 0) >= pr.r2
            or m.get("endColumnIndex", 0) <= pr.c1
            or m.get("startColumnIndex", 0) >= pr.c2
        ]
        if op == "mergeCells":
            mt = str(body.get("mergeType", "MERGE_ALL"))
            if mt not in ("MERGE_ALL", "MERGE_COLUMNS", "MERGE_ROWS"):
                raise ToolError(f"Invalid mergeType: {mt!r}")
            rects = (
                [(pr.r1, pr.r2, pr.c1, pr.c2)]
                if mt == "MERGE_ALL"
                else (
                    [(r, r + 1, pr.c1, pr.c2) for r in range(pr.r1, pr.r2)]
                    if mt == "MERGE_ROWS"
                    else [(pr.r1, pr.r2, c, c + 1) for c in range(pr.c1, pr.c2)]
                )
            )
            merges.extend(
                {
                    "sheetId": sid,
                    "startRowIndex": a,
                    "endRowIndex": b,
                    "startColumnIndex": c,
                    "endColumnIndex": d,
                }
                for a, b, c, d in rects
            )
        pr.sheet["merges"] = merges
        return {}
    if op == "updateBorders":
        pr = _grid_bounds(state, body.get("range", {}))
        cells = pr.sheet.setdefault("cells", {})
        for r in range(pr.r1, pr.r2):
            for c in range(pr.c1, pr.c2):
                cell = cells.setdefault(
                    f"{r},{c}",
                    {"raw": None, "formula": None, "value": None, "formatted": "", "format": {}},
                )
                b = cell.setdefault("format", {}).setdefault("borders", {})
                edges = (
                    ("top", r == pr.r1, "innerHorizontal"),
                    ("bottom", r == pr.r2 - 1, "innerHorizontal"),
                    ("left", c == pr.c1, "innerVertical"),
                    ("right", c == pr.c2 - 1, "innerVertical"),
                )
                for side, edge, inner in edges:
                    if edge and side in body:
                        b[side] = copy.deepcopy(body[side])
                    elif not edge and inner in body:
                        b[side] = copy.deepcopy(body[inner])
        return {}
    if op == "sortRange":
        return _op_sort(state, body)
    if op == "findReplace":
        return _op_find_replace(state, body)
    if op == "addNamedRange":
        nr = copy.deepcopy(body.get("namedRange") or {})
        if not nr.get("name") or "range" not in nr:
            raise ToolError("addNamedRange requires `namedRange.name` and `namedRange.range`.")
        _grid_bounds(state, nr["range"])
        nrs = state.setdefault("namedRanges", [])
        if any(x.get("name", "").lower() == str(nr["name"]).lower() for x in nrs):
            raise ToolError(f"Duplicate named range: {nr['name']!r}")
        nr.setdefault("namedRangeId", ws.id_mint.named_range_id(ws.id_mint.next_key("nr")))
        nrs.append(nr)
        return {"addNamedRange": {"namedRange": copy.deepcopy(nr)}}
    if op in ("updateNamedRange", "deleteNamedRange"):
        nrs = state.get("namedRanges", [])
        nrid = (
            (body.get("namedRange") or {}).get("namedRangeId")
            if op == "updateNamedRange"
            else body.get("namedRangeId")
        )
        tgt = next((x for x in nrs if x.get("namedRangeId") == nrid), None)
        if tgt is None:
            raise ToolError(f"Named range not found: {nrid}")
        if op == "deleteNamedRange":
            nrs.remove(tgt)
        else:
            if not body.get("fields"):
                raise ToolError("updateNamedRange requires `fields`.")
            _apply_mask(tgt, body["namedRange"], body["fields"])
        return {}
    if op == "setBasicFilter":
        filt = copy.deepcopy(body.get("filter") or {})
        _grid_bounds(state, filt.get("range", {})).sheet["basicFilter"] = filt
        return {}
    if op == "clearBasicFilter":
        _sheet_by_id(state, body.get("sheetId"))["basicFilter"] = None
        return {}
    if op == "addConditionalFormatRule":
        rule = copy.deepcopy(body.get("rule") or {})
        rgs = rule.get("ranges") or []
        if not rgs:
            raise ToolError("addConditionalFormatRule requires at least one range.")
        sh = _grid_bounds(state, rgs[0]).sheet
        if any(_grid_bounds(state, rg).sheet is not sh for rg in rgs[1:]):
            raise ToolError("Conditional format ranges must belong to the same sheet.")
        rules, idx = sh.setdefault("conditionalFormatRules", []), body.get("index")
        rules.insert(idx, rule) if isinstance(idx, int) and 0 <= idx <= len(
            rules
        ) else rules.append(rule)
        return {}
    if op == "deleteConditionalFormatRule":
        rules = _sheet_by_id(state, body.get("sheetId")).setdefault("conditionalFormatRules", [])
        idx = body.get("index")
        if not isinstance(idx, int) or not (0 <= idx < len(rules)):
            raise ToolError(f"Rule index out of bounds: {idx}")
        return {"deleteConditionalFormatRule": {"rule": rules.pop(idx)}}
    if op in ("addBanding", "addProtectedRange"):
        is_b = op == "addBanding"
        pk, lk, ik = (
            ("bandedRange", "bandedRanges", "bandedRangeId")
            if is_b
            else ("protectedRange", "protectedRanges", "protectedRangeId")
        )
        item = copy.deepcopy(body.get(pk) or {})
        sh = _grid_bounds(state, item.get("range", {})).sheet
        item.setdefault(ik, ws.id_mint.sheet_id(ws.id_mint.next_key("band" if is_b else "prot")))
        sh.setdefault(lk, []).append(item)
        return {op: {pk: copy.deepcopy(item)}}
    if op in ("deleteBanding", "deleteProtectedRange"):
        lk, ik = (
            ("bandedRanges", "bandedRangeId")
            if op == "deleteBanding"
            else ("protectedRanges", "protectedRangeId")
        )
        tid = body.get(ik)
        for sh in state["sheets"]:
            for item in list(sh.get(lk, [])):
                if item.get(ik) == tid:
                    sh[lk].remove(item)
                    return {}
        raise ToolError(f"{ik} not found: {tid}")
    if op in (
        "insertComment",
        "addCommentReply",
        "updateCommentPost",
        "deleteComment",
        "deleteCommentReply",
    ):
        return _op_comment(ws, state, threads, op, body)
    raise ToolError(f"Unsupported update_spreadsheet request: {op}")


def update_spreadsheet(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    ws, rec, state = _require_sheet(world, args["spreadsheetId"], writable=True)
    req_rev = (args.get("writeControl") or {}).get("requiredRevisionId")
    cur_rev = rec.revisions[-1].id if rec.revisions else str(state.get("revisionId") or rec.etag)
    if req_rev is not None and req_rev != cur_rev:
        raise ToolError(f"writeControl.requiredRevisionId {req_rev!r} mismatch.")
    cand_state = copy.deepcopy(state)
    cand_title = [rec.title]
    cand_threads = copy.deepcopy(rec.comment_threads)
    replies: list[dict[str, Any]] = []
    for req in args["requests"]:
        if not isinstance(req, dict) or len(req) != 1:
            raise ToolError("Each request must contain exactly one operation key.")
        op, body = next(iter(req.items()))
        replies.append(_exec_op(ws, cand_state, cand_title, cand_threads, op, body))
    _recalc(cand_state, now_iso=ws.now_iso())
    sheet_changed = cand_state != state or cand_title[0] != rec.title
    comments_changed = cand_threads != rec.comment_threads
    if not sheet_changed and not comments_changed:
        return {
            "content": _strip_none(
                {
                    "spreadsheetId": rec.id,
                    "replies": replies,
                    "writeControl": {"requiredRevisionId": cur_rev},
                    "status": "OK",
                }
            )
        }
    if not sheet_changed:
        rec.comment_threads = cand_threads
        now = ws.tick_iso()
        rec.etag = ws.id_mint.etag(f"{rec.id}:{now}:{ws.clock_seq}")
        return {
            "content": _strip_none(
                {
                    "spreadsheetId": rec.id,
                    "replies": replies,
                    "writeControl": {"requiredRevisionId": cur_rev},
                    "status": "OK",
                }
            )
        }
    rec.sheet_state, rec.title, rec.comment_threads = cand_state, cand_title[0], cand_threads
    new_rev = _commit(ws, rec)
    return {
        "content": _strip_none(
            {
                "spreadsheetId": rec.id,
                "replies": replies,
                "writeControl": {"requiredRevisionId": new_rev},
                "status": "OK",
            }
        )
    }


HANDLERS: dict[str, Handler] = {
    "get_values": get_values,
    "get_spreadsheet": get_spreadsheet,
    "update_spreadsheet": update_spreadsheet,
    "update_values": update_values,
    "update_formulas": update_formulas,
    "insert_dimension": insert_dimension,
    "copy_sheet_to_another_spreadsheet": copy_sheet_to_another_spreadsheet,
    "batch_clear_values": batch_clear_values,
    "append_values": append_values,
}
