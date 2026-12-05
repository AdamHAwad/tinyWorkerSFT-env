"""Declarative YAML world compiler and `tw world check` linter."""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable
from dataclasses import fields
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from tweval import state as st
from tweval.ids import IdMint

T = TypeVar("T")
WORLDS_DIR = Path(__file__).resolve().parents[2] / "worlds"

_WHOLE_REF = re.compile(r"^@([a-z][a-z0-9_]*):([^\s]+)$")
_INLINE_REF = re.compile(r"(?<![A-Za-z0-9._%+-])@([a-z][a-z0-9_]*):([A-Za-z0-9_./-]+)")
_TPL = re.compile(r"\{\{([^}]+)\}\}")
_A1 = re.compile(r"^([A-Za-z]+)(\d+)$")
_RC = re.compile(r"^(\d+),(\d+)$")
_SYNTH_ID = re.compile(
    r"^(?:file|doc|sheet|slide|folder|drive|msg|message|thread|draft|drf|evt|event|cal|"
    r"calendar|task|list|tasklist|space|room|user|person|rev|perm|cmt|comment|reply|flt|"
    r"filter|att|tab|elem|obj|item|id)[_-]"
    r"(?:\d+|[a-z]+[_-]\d+|[a-z0-9_]*?(?:primary|default|main|test|sample|dummy))$",
    re.IGNORECASE,
)
_SEQ_INT = re.compile(r"^\d{1,6}$")
_ALLOWED = frozenset(k for k, _ in st.DEFAULT_GMAIL_SYSTEM_LABELS) | {"~default", "anyoneWithLink"}
_REF_ID_KEYS = frozenset(
    {"id", "parent", "parents", "thread", "calendar", "task_list", "space", "shared_drive"}
)
PERSONA_META_KEYS = (
    "persona",
    "name",
    "email",
    "timezone",
    "now_iso",
    "world_seed",
    "account_type",
    "domain",
    "locale",
    "role",
    "organization",
    "city",
    "country",
    "currency",
)


class WorldCompileError(ValueError):
    """Raised when a declarative YAML world fails to parse, mint, or resolve."""


def discover_worlds(worlds_root: Path | None = None) -> list[Path]:
    """Return sorted persona directories containing `persona.yaml`."""
    root = Path(worlds_root) if worlds_root is not None else WORLDS_DIR
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "persona.yaml").is_file())


def load_persona_meta(world_dir: Path | str) -> dict[str, Any]:
    """Read `persona.yaml` as the single source of truth for persona identity metadata."""
    wdir = Path(world_dir)
    raw = _load_yaml(wdir / "persona.yaml", required=True)
    meta = {k: raw[k] for k in PERSONA_META_KEYS if raw.get(k) is not None}
    meta.setdefault("persona", wdir.name)
    meta.setdefault("account_type", "workspace")
    meta.setdefault("locale", "en-US")
    return meta


def load_persona_world(persona: str, worlds_root: Path | None = None) -> st.WorkspaceState:
    """Compile and return the `WorkspaceState` for a named persona directory."""
    wdir = (Path(worlds_root) if worlds_root is not None else WORLDS_DIR) / persona
    if not wdir.is_dir():
        raise WorldCompileError(f"Unknown persona world {persona!r}: not found at {wdir}")
    return compile_world(wdir)


def _load_yaml(path: Path, *, required: bool = False) -> dict[str, Any]:
    if not path.is_file():
        if required:
            raise WorldCompileError(f"Missing required world file: {path}")
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise WorldCompileError(f"Invalid YAML in {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise WorldCompileError(f"Expected YAML mapping at top level of {path}")
    return data


def _load_dir(path: Path) -> list[tuple[str, dict[str, Any]]]:
    if not path.is_dir():
        return []
    ps = sorted(p for p in path.iterdir() if p.is_file() and p.suffix in (".yaml", ".yml"))
    return [(p.stem, _load_yaml(p, required=True)) for p in ps]


def _lst(v: Any) -> list[str]:
    return [] if v is None else ([v] if isinstance(v, str) else [str(x) for x in v])


def _blob(d: dict[str, Any]) -> bytes | None:
    if d.get("content_b64") is not None:
        return base64.b64decode(str(d["content_b64"]))
    return str(d["content"]).encode("utf-8") if d.get("content") is not None else None


def _coord(key: str) -> str:
    s = key.strip()
    if m := _RC.fullmatch(s):
        return f"{int(m.group(1))},{int(m.group(2))}"
    if m := _A1.fullmatch(s):
        col = 0
        for ch in m.group(1).upper():
            col = col * 26 + (ord(ch) - 64)
        if (row := int(m.group(2)) - 1) >= 0:
            return f"{row},{col - 1}"
    raise WorldCompileError(f"Invalid sheet cell coordinate: {key!r}")


def _dc(
    cls: type[T],
    raw: dict[str, Any],
    *,
    aliases: dict[str, str] | None = None,
    defs: dict[str, Any] | None = None,
    **over: Any,
) -> T:
    valid = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    src = {aliases.get(k, k): v for k, v in raw.items()} if aliases else raw
    kw = {k: v for k, v in (defs or {}).items() if k in valid and v is not None}
    kw.update({k: v for k, v in src.items() if k in valid and v is not None})
    kw.update({k: v for k, v in over.items() if k in valid})
    return cls(**kw)


def _norm_email(addr: str) -> str:
    return (parseaddr(addr)[1] or addr).strip().lower()


class _Resolver:
    def __init__(self, mint: IdMint) -> None:
        self.mint, self.symbols = mint, st.SymbolTable()
        self.mimes: dict[str, str] = {}
        self.decks: dict[str, str] = {}
        self.emails: dict[str, str] = {}
        self.names: dict[str, str] = {}

    def reg(self, kind: str, ref: str, oid: str) -> str:
        try:
            return self.symbols.register(f"{kind}:{ref}", oid)
        except ValueError as exc:
            raise WorldCompileError(str(exc)) from exc

    def reg_file(self, ref: str, fid: str, mime: str, alias: str | None = None) -> str:
        self.reg("file", ref, fid)
        if alias:
            self.reg(alias, ref, fid)
        self.mimes[fid] = mime
        return fid

    def sym(self, key: str) -> str:
        if key.startswith("email:"):
            pref = key.removeprefix("email:").removeprefix("person:")
            if pref in self.emails:
                return self.emails[pref]
            raise WorldCompileError(f"Unresolved person email reference: @{key}")
        try:
            return self.symbols.resolve(key)
        except KeyError as exc:
            raise WorldCompileError(f"Unresolved symbolic reference: @{key}") from exc

    def _tpl(self, expr: str) -> str:
        parts = expr.strip().split(":", 2)
        op = parts[0]
        if op == "id" and len(parts) == 3:
            return self.sym(f"{parts[1]}:{parts[2]}")
        if op == "url" and len(parts) == 3:
            fid = self.sym(f"{parts[1]}:{parts[2]}")
            return st.file_view_url(fid, self.mimes.get(fid, "application/octet-stream"))
        if op == "slide_url":
            sk = parts[2] if len(parts) == 3 and parts[1] == "slide" else ":".join(parts[1:])
            sid = self.sym(f"slide:{sk}")
            if deck := self.decks.get(sid):
                return f"https://docs.google.com/presentation/d/{deck}/edit#slide=id.{sid}"
        if op in ("email", "name"):
            pf = parts[2] if len(parts) == 3 and parts[1] == "person" else ":".join(parts[1:])
            tbl = self.emails if op == "email" else self.names
            if pf in tbl:
                return tbl[pf]
        raise WorldCompileError(f"Unresolved template interpolation: {{{{{expr}}}}}")

    def resolve(self, val: Any) -> Any:
        if isinstance(val, str):
            if m := _WHOLE_REF.fullmatch(val):
                return self.sym(f"{m.group(1)}:{m.group(2)}")
            if "{{" in val or "}}" in val:
                out = _TPL.sub(lambda m: self._tpl(m.group(1)), val)
                if "{{" in out or "}}" in out:
                    raise WorldCompileError(f"Malformed template braces in {val!r}")
                return out
            return val
        if isinstance(val, list):
            return [self.resolve(v) for v in val]
        return {k: self.resolve(v) for k, v in val.items()} if isinstance(val, dict) else val


# --- Native Docs / Sheets / Slides Builders ---


def _doc_para(item: str | dict[str, Any], cur: int) -> tuple[dict[str, Any], int]:
    d = {"text": item} if isinstance(item, str) else item
    st_name = f"HEADING_{d['heading']}" if "heading" in d else d.get("style", "NORMAL_TEXT")
    runs = d.get("runs") or [{"text": d.get("text", ""), "text_style": d.get("text_style")}]
    start, elems = cur, []
    for i, r in enumerate(runs):
        txt = str(r.get("text", ""))
        if i == len(runs) - 1 and not txt.endswith("\n"):
            txt += "\n"
        end = cur + len(txt.encode("utf-16-le")) // 2
        ts = dict(r.get("text_style") or {})
        for k in ("bold", "italic", "underline"):
            if k in r:
                ts[k] = r[k]
        if r.get("link"):
            ts["link"] = {"url": str(r["link"])}
        tr: dict[str, Any] = {"content": txt}
        if ts:
            tr["textStyle"] = ts
        elems.append({"startIndex": cur, "endIndex": end, "textRun": tr})
        cur = end
    para: dict[str, Any] = {"elements": elems, "paragraphStyle": {"namedStyleType": st_name}}
    if b := d.get("bullet"):
        bd = b if isinstance(b, dict) else {}
        lid, lvl = str(bd.get("list_id", "kix.list0")), int(bd.get("nesting_level", 0))
        para["bullet"] = {"listId": lid, "nestingLevel": lvl}
    return {"startIndex": start, "endIndex": cur, "paragraph": para}, cur


def _build_doc(ref: str, spec: dict[str, Any], res: _Resolver) -> dict[str, Any]:
    rev = str(spec.get("revision_id") or res.mint.drive_revision_id(f"doc:{ref}"))
    tabs = []
    for idx, tab in enumerate(spec.get("tabs") or [{**spec, "ref": "main", "title": "Tab 1"}]):
        tref, cur, lists = str(tab.get("ref") or f"tab_{idx}"), 1, {}
        body: list[dict[str, Any]] = [
            {"startIndex": 0, "endIndex": 1, "sectionBreak": {"sectionStyle": {}}}
        ]
        for blk in tab.get("body") or tab.get("paragraphs") or tab.get("blocks") or []:
            if isinstance(blk, dict) and "table" in blk:
                t0, rows, trows = cur, blk["table"], []
                cur += 1
                for row in rows:
                    r0, cells = cur, []
                    cur += 1
                    for cell in row:
                        c0 = cur
                        cp, cur = _doc_para(str(cell), cur + 1)
                        cs = {"columnSpan": 1, "rowSpan": 1}
                        cells.append(
                            {
                                "startIndex": c0,
                                "endIndex": cur,
                                "content": [cp],
                                "tableCellStyle": cs,
                            }
                        )
                    trows.append({"startIndex": r0, "endIndex": cur, "tableCells": cells})
                cols = max((len(r) for r in rows), default=0)
                tbl = {"rows": len(rows), "columns": cols, "tableRows": trows}
                body.append({"startIndex": t0, "endIndex": cur, "table": tbl})
            else:
                el, cur = _doc_para(blk, cur)
                if b := el["paragraph"].get("bullet"):
                    lists.setdefault(
                        b["listId"],
                        {"listProperties": {"nestingLevels": [{"glyphType": "BULLET"}]}},
                    )
                body.append(el)
        if len(body) == 1 or "paragraph" not in body[-1]:
            tail, cur = _doc_para("", cur)
            body.append(tail)
        segs: dict[str, dict[str, Any]] = {"headers": {}, "footers": {}, "footnotes": {}}
        for kind, idk, pfx in (
            ("headers", "headerId", "hdr"),
            ("footers", "footerId", "ftr"),
            ("footnotes", "footnoteId", "ftn"),
        ):
            for sk, sv in (tab.get(kind) or {}).items():
                sid, sc, content = res.mint.docs_object_id(f"{pfx}:{ref}:{tref}:{sk}"), 0, []
                for blk in sv if isinstance(sv, list) else [sv]:
                    el, sc = _doc_para(blk, sc)
                    content.append(el)
                segs[kind][sid] = {idk: sid, "content": content}
        named: dict[str, Any] = {}
        for i, nr in enumerate(tab.get("named_ranges") or []):
            nm, nid = (
                str(nr["name"]),
                res.mint.docs_object_id(f"nr:{ref}:{tref}:{nr.get('ref', i)}"),
            )
            rng = {"startIndex": int(nr["start_index"]), "endIndex": int(nr["end_index"])}
            entry = {"namedRangeId": nid, "name": nm, "ranges": [rng]}
            named.setdefault(nm, {"name": nm, "namedRanges": []})["namedRanges"].append(entry)
        tabs.append(
            {
                "tabId": res.sym(f"doc_tab:{ref}/{tref}"),
                "title": str(tab.get("title", f"Tab {idx + 1}")),
                "index": idx,
                "body": body,
                **segs,
                "lists": lists,
                "namedRanges": named,
                "documentStyle": dict(tab.get("document_style") or {}),
            }
        )
    return {"title": str(spec["title"]), "revisionId": rev, "tabs": tabs}


def _cell(spec: Any) -> dict[str, Any]:
    d = spec if isinstance(spec, dict) else {"raw": spec}
    fml = d.get("formula")
    raw = d.get("raw", fml if fml is not None else d.get("value"))
    if fml is None and isinstance(raw, str) and raw.startswith("="):
        fml = raw
    val = d.get("value", None if fml is not None else raw)
    fmt = d.get("formatted")
    if fmt is None:
        fmt = (
            ""
            if val is None
            else ("TRUE" if val is True else "FALSE" if val is False else str(val))
        )
    out: dict[str, Any] = {
        "raw": raw,
        "formula": fml,
        "value": val,
        "formatted": str(fmt),
        "format": dict(d.get("format") or {}),
    }
    if d.get("note") is not None:
        out["note"] = str(d["note"])
    return out


def _build_sheet(
    ref: str, spec: dict[str, Any], acct: st.AccountProfile, res: _Resolver
) -> dict[str, Any]:
    out, tmap = [], {}
    for idx, tab in enumerate(
        spec.get("tabs") or spec.get("sheets") or [{"ref": "sheet1", "title": "Sheet1"}]
    ):
        tref = str(tab.get("ref") or f"tab_{idx}")
        sid, title = (
            int(res.sym(f"sheet_tab:{ref}/{tref}")),
            str(tab.get("title", f"Sheet{idx + 1}")),
        )
        tmap[title] = sid
        cells, mr, mc = {}, 0, 0
        for r, row in enumerate(tab.get("rows") or []):
            for c, val in enumerate(row):
                if val is not None:
                    cells[f"{r},{c}"], mr, mc = _cell(val), max(mr, r), max(mc, c)
        for ck, val in (tab.get("cells") or {}).items():
            if val is not None:
                rc = _coord(str(ck))
                r, c = (int(p) for p in rc.split(","))
                cells[rc], mr, mc = _cell(val), max(mr, r), max(mc, c)
        gp: dict[str, Any] = {
            "rowCount": max(int(tab.get("row_count", 1000)), mr + 1),
            "columnCount": max(int(tab.get("column_count", 26)), mc + 1),
        }
        if tab.get("frozen_row_count"):
            gp["frozenRowCount"] = int(tab["frozen_row_count"])
        props = {
            "sheetId": sid,
            "title": title,
            "index": idx,
            "sheetType": "GRID",
            "gridProperties": gp,
        }
        out.append(
            {
                "properties": props,
                "cells": cells,
                "merges": list(tab.get("merges") or []),
                "bandedRanges": list(tab.get("banded_ranges") or []),
                "basicFilter": tab.get("basic_filter"),
                "conditionalFormatRules": list(tab.get("conditional_format_rules") or []),
                "protectedRanges": list(tab.get("protected_ranges") or []),
            }
        )
    named = []
    for i, nr in enumerate(spec.get("named_ranges") or []):
        rng = dict(nr.get("range") or {})
        if rng.get("sheet_title") in tmap:
            rng["sheetId"] = tmap[rng.pop("sheet_title")]
        nid = res.mint.named_range_id(f"{ref}:{nr.get('ref', i)}")
        named.append({"namedRangeId": nid, "name": str(nr["name"]), "range": rng})
    s_props = {
        "title": str(spec["title"]),
        "locale": acct.locale.replace("-", "_"),
        "timeZone": acct.timezone,
    }
    return {"properties": s_props, "sheets": out, "namedRanges": named}


def _shape(oid: str, text: str, stype: str = "TEXT_BOX", ph: str | None = None) -> dict[str, Any]:
    txt = text if text.endswith("\n") else (text + "\n" if text else "\n")
    sh: dict[str, Any] = {
        "shapeType": stype,
        "text": {"textElements": [{"textRun": {"content": txt}}]},
    }
    if ph:
        sh["placeholder"] = {"type": ph}
    return {"objectId": oid, "shape": sh}


def _build_slides(ref: str, spec: dict[str, Any], res: _Resolver) -> dict[str, Any]:
    rev = str(spec.get("revision_id") or res.mint.drive_revision_id(f"slides:{ref}"))
    ps, slides = spec.get("page_size") or {}, []
    for idx, sl in enumerate(spec.get("slides") or [{"ref": "slide_1"}]):
        sref = str(sl.get("ref") or f"slide_{idx + 1}")
        sid, spid = res.sym(f"slide:{ref}/{sref}"), res.sym(f"speaker_notes:{ref}/{sref}")
        elems: list[dict[str, Any]] = []
        for slot, ph in (("title", "TITLE"), ("subtitle", "SUBTITLE"), ("body", "BODY")):
            if sl.get(slot) is not None:
                raw = "\n".join(map(str, sl[slot])) if isinstance(sl[slot], list) else str(sl[slot])
                elems.append(
                    _shape(res.mint.slides_object_id(f"el:{ref}:{sref}:{slot}"), raw, ph=ph)
                )
        for ei, el in enumerate(sl.get("elements") or []):
            eid = (
                res.sym(f"slide_element:{el['ref']}")
                if el.get("ref")
                else res.mint.slides_object_id(f"el:{ref}:{sref}:c{ei}")
            )
            if "table" in el:
                rows = el["table"]
                trows = [
                    {
                        "tableCells": [
                            {"text": {"textElements": [{"textRun": {"content": f"{c}\n"}}]}}
                            for c in r
                        ]
                    }
                    for r in rows
                ]
                cols = max((len(r) for r in rows), default=0)
                elems.append(
                    {
                        "objectId": eid,
                        "table": {"rows": len(rows), "columns": cols, "tableRows": trows},
                    }
                )
            elif "image_url" in el:
                elems.append({"objectId": eid, "image": {"contentUrl": str(el["image_url"])}})
            else:
                elems.append(
                    _shape(eid, str(el.get("text", "")), str(el.get("shape_type", "TEXT_BOX")))
                )
        notes = str((sl.get("speaker_notes") if "speaker_notes" in sl else sl.get("notes")) or "")
        nid = res.mint.slides_object_id(f"notes:{ref}:{sref}")
        npage = {
            "objectId": nid,
            "speakerNotesObjectId": spid,
            "pageElements": [_shape(spid, notes)],
        }
        slides.append(
            {
                "objectId": sid,
                "isSkipped": bool(sl.get("is_skipped", False)),
                "pageElements": elems,
                "notesPage": npage,
            }
        )
    size = {
        "width": {"magnitude": int(ps.get("width", 9144000)), "unit": "EMU"},
        "height": {"magnitude": int(ps.get("height", 5143500)), "unit": "EMU"},
    }
    return {
        "title": str(spec["title"]),
        "revisionId": rev,
        "pageSize": size,
        "slides": slides,
        "layouts": list(spec.get("layouts") or []),
        "masters": list(spec.get("masters") or []),
    }


# --- Two-Pass World Compiler ---


def _iter_people(raw: dict[str, Any]) -> list[dict[str, Any]]:
    groups = (
        ("people", {}),
        ("directory", {"directory_source": "DOMAIN_PROFILE"}),
        ("domain_contacts", {"directory_source": "DOMAIN_CONTACT"}),
        ("contacts", {"in_personal_contacts": True}),
        ("chat_apps", {"user_type": "BOT"}),
        ("external", {}),
    )
    return [{**defs, **item} for key, defs in groups for item in (raw.get(key) or [])]


def _person_info(world: st.WorkspaceState, token: str) -> tuple[str, str, str, str]:
    p = world.people.get(token.lower()) or next(
        (x for x in world.people.values() if x.chat_user_id == token), None
    )
    if p is not None:
        return p.chat_user_id, p.email, p.name, p.user_type
    return (
        world.id_mint.chat_user_id(token.lower()),
        (token if "@" in token else ""),
        token,
        "HUMAN",
    )


def _pname(world: st.WorkspaceState, email: str) -> str:
    p = world.people.get(email.lower())
    return p.name if p else email


def _mint_pass(world: st.WorkspaceState, res: _Resolver, sec: dict[str, Any]) -> None:
    m, acct = res.mint, world.account
    res.reg("person", "self", world.people[acct.email.lower()].chat_user_id)
    res.emails["self"], res.names["self"] = acct.email, acct.name
    res.reg_file("root", world.drive.root_folder_id, st.MIME_FOLDER, alias="folder")
    res.reg("calendar", "primary", acct.email)
    res.reg("task_list", "default", "~default")

    for p in _iter_people(sec["people"]):
        if ref := str(p.get("ref") or "").strip():
            em = str(p.get("email") or "").strip()
            if res.symbols.get(f"person:{ref}") is None:
                uid = str(p.get("chat_user_id") or m.chat_user_id((em or ref).lower()))
                res.reg("person", ref, uid)
            res.emails[ref], res.names[ref] = em, str(p.get("name", ""))

    def _sub(fref: str, item: dict[str, Any]) -> None:
        for k, yk, fn in (
            ("revision", "revisions", m.drive_revision_id),
            ("comment", "comments", m.drive_comment_id),
        ):
            for i, s in enumerate(item.get(yk) or []):
                sr = str(s.get("ref") or f"{fref}_{k}_{i}")
                oid = res.reg(k, f"{fref}/{sr}", str(s.get("id") or fn(f"{fref}:{sr}")))
                if s.get("ref"):
                    res.reg(k, sr, oid)

    drv, gm = sec["drive"], sec["gmail"]
    flat = (
        ("shared_drive", drv.get("shared_drives") or [], m.drive_shared_drive_id),
        (
            "label",
            list(gm.get("labels") or []) + list(gm.get("user_labels") or []),
            m.gmail_label_id,
        ),
        ("draft", gm.get("drafts") or [], m.gmail_draft_id),
        ("filter", gm.get("filters") or [], m.gmail_filter_id),
        ("event", sec["calendar"].get("events") or [], m.calendar_event_id),
        ("task", sec["tasks"].get("tasks") or [], m.task_id),
    )
    for k, items, fn in flat:
        for it in items:
            r = str(it["ref"])
            res.reg(k, r, str(it.get("id") or fn(r)))

    for fl in drv.get("folders") or []:
        r = str(fl["ref"])
        res.reg_file(r, str(fl.get("id") or m.drive_folder_id(r)), st.MIME_FOLDER, alias="folder")
        _sub(r, fl)
    for bl in list(drv.get("files") or []) + list(drv.get("blobs") or []):
        r = str(bl["ref"])
        res.reg_file(
            r,
            str(bl.get("id") or m.drive_file_id(r)),
            str(bl.get("mime_type", "application/octet-stream")),
        )
        _sub(r, bl)
    for kind, mime, entries in (
        ("doc", st.MIME_DOC, sec["docs"]),
        ("sheet", st.MIME_SHEET, sec["sheets"]),
        ("slides", st.MIME_SLIDES, sec["slides"]),
    ):
        for stem, spec in entries:
            r = str(spec.get("ref") or stem)
            fid = res.reg_file(r, str(spec.get("id") or m.drive_file_id(r)), mime, alias=kind)
            _sub(r, spec)
            if kind == "doc":
                for i, t in enumerate(spec.get("tabs") or [{"ref": "main"}]):
                    tr = str(t.get("ref") or f"tab_{i}")
                    res.reg(
                        "doc_tab", f"{r}/{tr}", str(t.get("tabId") or m.docs_tab_id(f"{r}:{tr}"))
                    )
            elif kind == "sheet":
                for i, t in enumerate(
                    spec.get("tabs") or spec.get("sheets") or [{"ref": "sheet1"}]
                ):
                    tr = str(t.get("ref") or f"tab_{i}")
                    sid = str(t["sheetId"]) if "sheetId" in t else str(m.sheet_id(f"{r}:{tr}"))
                    res.reg("sheet_tab", f"{r}/{tr}", sid)
            else:
                for i, sl in enumerate(spec.get("slides") or [{"ref": "slide_1"}]):
                    sr = str(sl.get("ref") or f"slide_{i + 1}")
                    sid = res.reg(
                        "slide",
                        f"{r}/{sr}",
                        str(sl.get("objectId") or m.slides_object_id(f"{r}:{sr}")),
                    )
                    if sl.get("ref"):
                        res.reg("slide", sr, sid)
                    res.decks[sid] = fid
                    res.reg("speaker_notes", f"{r}/{sr}", m.slides_object_id(f"speaker:{r}:{sr}"))
                    for el in sl.get("elements") or []:
                        if el.get("ref"):
                            eid = str(
                                el.get("objectId") or m.slides_object_id(f"el:{r}:{sr}:{el['ref']}")
                            )
                            res.reg("slide_element", str(el["ref"]), eid)

    for thr in gm.get("threads") or []:
        tr = str(thr["ref"])
        res.reg("thread", tr, str(thr.get("id") or m.gmail_thread_id(tr)))
        for i, msg in enumerate(thr.get("messages") or []):
            mr = str(msg.get("ref") or f"{tr}_m{i}")
            mid = res.reg("message", mr, str(msg.get("id") or m.gmail_message_id(mr)))
            res.reg("msg", mr, mid)
    for msg in gm.get("messages") or []:
        mr = str(msg["ref"])
        mid = res.reg("message", mr, str(msg.get("id") or m.gmail_message_id(mr)))
        res.reg("msg", mr, mid)
        if not msg.get("thread_id") and not msg.get("thread"):
            res.reg("thread", mr, m.gmail_thread_id(f"thr:{mr}"))

    for cal in sec["calendar"].get("calendars") or []:
        cr = str(cal["ref"])
        if cr == "primary":
            cid = str(cal.get("email") or acct.email)
        elif cal.get("is_directory_only") and cal.get("email"):
            cid = str(cal["email"])
        else:
            cid = str(cal.get("id") or m.calendar_id(cr))
        if cr == "primary" and cid != acct.email:
            res.symbols.mapping["calendar:primary"] = cid
        elif res.symbols.get(f"calendar:{cr}") is None:
            res.reg("calendar", cr, cid)
    for tl in sec["tasks"].get("task_lists") or []:
        tr = str(tl["ref"])
        tid = (
            "~default"
            if (tl.get("is_default") or tr == "default")
            else str(tl.get("id") or m.task_list_id(tr))
        )
        if res.symbols.get(f"task_list:{tr}") is None:
            res.reg("task_list", tr, tid)

    ch = sec["chat"]
    spaces = list(ch.get("spaces") or []) + [
        {"space_type": "DIRECT_MESSAGE", **d} for d in (ch.get("dms") or [])
    ]
    for sp in spaces:
        sr = str(sp["ref"])
        sid = str(
            sp.get("id")
            or sp.get("name")
            or m.chat_space_id(sr, space_type=str(sp.get("space_type", "SPACE")))
        )
        res.reg("space", sr, sid)
        for ti, thr in enumerate(sp.get("threads") or []):
            tr = str(thr.get("ref") or f"{sr}_thr_{ti}")
            tid = res.reg(
                "chat_thread", f"{sr}/{tr}", str(thr.get("name") or m.chat_thread_id(sid, tr))
            )
            if thr.get("ref"):
                res.reg("chat_thread", tr, tid)
            for mi, msg in enumerate(thr.get("messages") or []):
                mr = str(msg.get("ref") or f"{tr}_m{mi}")
                res.reg("chat_message", mr, str(msg.get("name") or m.chat_message_id(sid, mr)))
        for mi, msg in enumerate(sp.get("messages") or []):
            mr = str(msg.get("ref") or f"{sr}_m{mi}")
            res.reg("chat_message", mr, str(msg.get("name") or m.chat_message_id(sid, mr)))
    for msg in ch.get("messages") or []:
        mr, stok = str(msg["ref"]), str(msg.get("space") or msg.get("space_id") or "")
        sid = res.resolve(stok) if stok.startswith("@") else stok
        res.reg("chat_message", mr, str(msg.get("name") or m.chat_message_id(sid, mr)))


def _build_drive(world: st.WorkspaceState, res: _Resolver, sec: dict[str, Any]) -> None:
    acct, mint, root_id = world.account, world.id_mint, world.drive.root_folder_id
    for s in sec["drive"].get("shared_drives") or []:
        sd_id = res.sym(f"shared_drive:{s['ref']}")
        extras = {
            k: v
            for k, v in s.items()
            if k
            in ("restrictions", "capabilities", "creator", "create_time", "createTime", "hidden")
        }
        world.drive.shared_drives[sd_id] = (
            {"name": str(s["name"]), **extras} if extras else str(s["name"])
        )

    def add(ref: str, mime: str, spec: dict[str, Any], **payloads: Any) -> None:
        fid = res.sym(f"file:{ref}")
        owner = str(spec.get("owner") or spec.get("owner_email") or acct.email)
        mod = str(spec.get("last_modifying_user_email") or owner)
        cr = str(spec.get("created_time") or acct.now_iso)
        mt = str(spec.get("modified_time") or cr)
        sd = spec.get("shared_drive") or spec.get("shared_drive_id")
        if "parents" in spec or "parent_ids" in spec:
            parents = _lst(spec["parents"] if "parents" in spec else spec["parent_ids"])
        elif spec.get("parent"):
            parents = [str(spec["parent"])]
        else:
            parents = [str(sd)] if sd else [root_id]
        perms = []
        for i, pm in enumerate(spec.get("permissions") or []):
            pt, pe = str(pm.get("type", "user")), pm.get("email_address") or pm.get("email")
            pid = str(
                pm.get("id")
                or (
                    "anyoneWithLink"
                    if pt == "anyone"
                    else mint.drive_permission_id(f"{ref}:{pm.get('ref', i)}")
                )
            )
            pdefs = {
                "role": "reader",
                "type": pt,
                "display_name": _pname(world, str(pe)) if pe else None,
            }
            perms.append(
                _dc(st.DrivePermission, pm, aliases={"email": "email_address"}, defs=pdefs, id=pid)
            )
        if not sd and not any(p.role == "owner" for p in perms):
            op = st.DrivePermission(
                id=mint.drive_permission_id(f"{ref}:owner"),
                role="owner",
                type="user",
                email_address=owner,
                display_name=_pname(world, owner),
            )
            perms.insert(0, op)
        elif sd and not perms:
            perms.append(
                st.DrivePermission(
                    id=mint.drive_permission_id(f"{ref}:organizer"),
                    role="organizer",
                    type="user",
                    email_address=owner,
                    display_name=_pname(world, owner),
                )
            )
        revs = []
        for i, rv in enumerate(spec.get("revisions") or []):
            rb, rm = _blob(rv), str(rv.get("modifier_email") or mod)
            rid = res.sym(f"revision:{ref}/{rv.get('ref') or f'{ref}_revision_{i}'}")
            rdefs = {
                "modified_time": mt,
                "modifier_email": rm,
                "modifier_name": _pname(world, rm),
                "mime_type": mime,
                "file_size": len(rb) if rb is not None else 0,
            }
            revs.append(_dc(st.DriveRevision, rv, defs=rdefs, id=rid, blob_bytes=rb))
        if not revs and mime in (st.MIME_DOC, st.MIME_SHEET, st.MIME_SLIDES):
            irid = (payloads.get("doc_state") or payloads.get("slides_state") or {}).get(
                "revisionId"
            ) or mint.drive_revision_id(f"init:{ref}")
            revs.append(
                st.DriveRevision(
                    id=str(irid),
                    modified_time=mt,
                    modifier_email=mod,
                    modifier_name=_pname(world, mod),
                    mime_type=mime,
                )
            )
        cmts = []
        for i, cm in enumerate(spec.get("comments") or []):
            cref, ce, cc = (
                str(cm.get("ref") or f"{ref}_comment_{i}"),
                str(cm.get("author_email") or owner),
                str(cm.get("created_time") or cr),
            )
            reps = []
            for ri, rp in enumerate(cm.get("replies") or []):
                re_e, rc = (
                    str(rp.get("author_email") or acct.email),
                    str(rp.get("created_time") or cc),
                )
                rpid = str(rp.get("id") or mint.drive_reply_id(f"{ref}:{cref}:{rp.get('ref', ri)}"))
                rdefs = {
                    "author_email": re_e,
                    "author_name": _pname(world, re_e),
                    "created_time": rc,
                    "modified_time": rc,
                }
                reps.append(_dc(st.DriveCommentReply, rp, defs=rdefs, id=rpid))
            cdefs = {
                "author_email": ce,
                "author_name": _pname(world, ce),
                "created_time": cc,
                "modified_time": cc,
            }
            cmts.append(
                _dc(
                    st.DriveCommentThread,
                    cm,
                    defs=cdefs,
                    id=res.sym(f"comment:{ref}/{cref}"),
                    replies=reps,
                )
            )
        fdefs = {
            "owner_email": owner,
            "created_time": cr,
            "modified_time": mt,
            "last_modifying_user_email": mod,
            "last_modifying_user_name": _pname(world, mod),
        }
        world.drive.files[fid] = _dc(
            st.WorkspaceFile,
            spec,
            aliases={"owner": "owner_email", "shared_drive": "shared_drive_id"},
            defs=fdefs,
            id=fid,
            mime_type=mime,
            etag=mint.etag(f"{fid}:{mt}"),
            parent_ids=parents,
            permissions=perms,
            revisions=revs,
            comment_threads=cmts,
            **payloads,
        )

    for fl in sec["drive"].get("folders") or []:
        add(str(fl["ref"]), st.MIME_FOLDER, fl)
    for bl in list(sec["drive"].get("files") or []) + list(sec["drive"].get("blobs") or []):
        add(
            str(bl["ref"]),
            str(bl.get("mime_type", "application/octet-stream")),
            bl,
            blob_bytes=_blob(bl),
        )
    for stem, spec in sec["docs"]:
        r = str(spec.get("ref") or stem)
        add(r, st.MIME_DOC, spec, doc_state=_build_doc(r, spec, res))
    for stem, spec in sec["sheets"]:
        r = str(spec.get("ref") or stem)
        add(r, st.MIME_SHEET, spec, sheet_state=_build_sheet(r, spec, acct, res))
    for stem, spec in sec["slides"]:
        r = str(spec.get("ref") or stem)
        add(r, st.MIME_SLIDES, spec, slides_state=_build_slides(r, spec, res))


def _build_gmail(world: st.WorkspaceState, res: _Resolver, gm: dict[str, Any]) -> None:
    acct, mint = world.account, world.id_mint
    world.gmail.vacation = dict(gm.get("vacation") or {})
    for lbl in list(gm.get("labels") or []) + list(gm.get("user_labels") or []):
        lid = res.sym(f"label:{lbl['ref']}")
        world.gmail.labels[lid] = _dc(st.GmailLabel, lbl, id=lid, type="USER")

    def mk(mref: str, mid: str, tid: str, msg: dict[str, Any], subj: str = "") -> st.GmailMessage:
        body, dstr = (
            str(msg.get("body_text") or msg.get("body") or ""),
            str(msg.get("date") or acct.now_iso),
        )
        if "internal_date_ms" in msg:
            ms = int(msg["internal_date_ms"])
        else:
            try:
                dt = datetime.fromisoformat(dstr.strip())
            except ValueError as exc:
                raise WorldCompileError(f"Invalid Gmail date {dstr!r}: {exc}") from exc
            if dt.tzinfo is None:
                try:
                    dt = dt.replace(tzinfo=ZoneInfo(acct.timezone))
                except (ZoneInfoNotFoundError, KeyError, ValueError):
                    dt = dt.replace(tzinfo=ZoneInfo("UTC"))
            ms = int(dt.timestamp() * 1000)
        atts = []
        for ai, a in enumerate(msg.get("attachments") or []):
            rb = _blob(a)
            aid = str(a.get("id") or mint.gmail_attachment_id(f"{mref}:{a.get('ref', ai)}"))
            b64 = base64.b64encode(rb).decode("ascii") if rb is not None else ""
            adefs = {
                "mime_type": "application/octet-stream",
                "size": len(rb) if rb is not None else 0,
            }
            atts.append(_dc(st.GmailAttachment, a, defs=adefs, attachment_id=aid, data_b64=b64))
        defs = {
            "sender": acct.email,
            "subject": subj,
            "date": dstr,
            "snippet": " ".join(body.split())[:160],
            "message_id_header": f"<{mid}@mail.gmail.com>",
        }
        lids = _lst(msg.get("labels") if "labels" in msg else msg.get("label_ids"))
        return _dc(
            st.GmailMessage,
            msg,
            aliases={"from": "sender", "body": "body_text"},
            defs=defs,
            id=mid,
            thread_id=tid,
            to=_lst(msg.get("to")),
            cc=_lst(msg.get("cc")),
            bcc=_lst(msg.get("bcc")),
            internal_date_ms=ms,
            body_text=body,
            label_ids=lids,
            attachments=atts,
            references=_lst(msg.get("references")),
        )

    for thr in gm.get("threads") or []:
        tr, tid, tsubj = (
            str(thr["ref"]),
            res.sym(f"thread:{thr['ref']}"),
            str(thr.get("subject", "")),
        )
        world.gmail.threads[tid] = []
        for i, msg in enumerate(thr.get("messages") or []):
            mr = str(msg.get("ref") or f"{tr}_m{i}")
            mid = res.sym(f"message:{mr}")
            world.gmail.messages[mid] = mk(mr, mid, tid, msg, tsubj)
            world.gmail.threads[tid].append(mid)
    for msg in gm.get("messages") or []:
        mr, mid = str(msg["ref"]), res.sym(f"message:{msg['ref']}")
        tid = str(msg.get("thread_id") or msg.get("thread") or res.sym(f"thread:{mr}"))
        world.gmail.messages[mid] = mk(mr, mid, tid, msg)
        world.gmail.threads.setdefault(tid, []).append(mid)
    for drf in gm.get("drafts") or []:
        dr, did = str(drf["ref"]), res.sym(f"draft:{drf['ref']}")
        dtid = str(drf.get("thread_id") or drf.get("thread") or mint.gmail_thread_id(f"draft:{dr}"))
        dm = mk(f"draft:{dr}", mint.gmail_message_id(f"draft:{dr}"), dtid, drf)
        if "DRAFT" not in dm.label_ids:
            dm.label_ids.append("DRAFT")
        world.gmail.drafts[did] = st.GmailDraft(id=did, message=dm)
    for f in gm.get("filters") or []:
        fid = res.sym(f"filter:{f['ref']}")
        world.gmail.filters[fid] = st.GmailFilter(
            id=fid, criteria=dict(f.get("criteria") or {}), action=dict(f.get("action") or {})
        )


def _build_cal_tasks_chat(world: st.WorkspaceState, res: _Resolver, sec: dict[str, Any]) -> None:
    acct, mint = world.account, world.id_mint
    for cal in sec["calendar"].get("calendars") or []:
        cr = str(cal["ref"])
        cid = res.sym(f"calendar:{cr}")
        if cr == "primary" and cid != acct.email:
            world.calendar.calendars.pop(acct.email, None)
        role = "freeBusyReader" if cal.get("is_directory_only") else "owner"
        defs = {
            "summary": acct.name,
            "time_zone": acct.timezone,
            "access_role": role,
            "is_primary": cr == "primary" or cid == acct.email,
        }
        world.calendar.calendars[cid] = _dc(st.CalendarItem, cal, defs=defs, id=cid)
    for ev in sec["calendar"].get("events") or []:
        eid, org = res.sym(f"event:{ev['ref']}"), str(ev.get("organizer_email") or acct.email)
        defs = {
            "calendar_id": acct.email,
            "time_zone": acct.timezone,
            "organizer_email": org,
            "organizer_name": _pname(world, org),
            "creator_email": org,
            "created": acct.now_iso,
            "updated": acct.now_iso,
            "html_link": f"https://www.google.com/calendar/event?eid={eid}",
        }
        world.calendar.events[eid] = _dc(
            st.CalendarEvent,
            ev,
            aliases={"calendar": "calendar_id"},
            defs=defs,
            id=eid,
            recurrence=_lst(ev.get("recurrence")),
        )
    for ckey, blocks in (sec["people"].get("colleague_busy") or {}).items():
        ce = res.emails.get(str(ckey), str(ckey))
        world.calendar.calendars.setdefault(
            ce,
            st.CalendarItem(
                id=ce,
                summary=_pname(world, ce),
                time_zone=acct.timezone,
                access_role="freeBusyReader",
                is_directory_only=True,
            ),
        )
        for bi, blk in enumerate(blocks or []):
            eid = mint.calendar_event_id(f"busy:{ce}:{bi}")
            world.calendar.events[eid] = st.CalendarEvent(
                id=eid,
                calendar_id=ce,
                summary=str(blk.get("summary", "Busy")),
                start=str(blk["start"]),
                end=str(blk["end"]),
                organizer_email=ce,
                time_zone=acct.timezone,
                created=acct.now_iso,
                updated=acct.now_iso,
            )

    for tl in sec["tasks"].get("task_lists") or []:
        tlid = res.sym(f"task_list:{tl['ref']}")
        world.tasks.task_lists[tlid] = _dc(
            st.TaskListRecord,
            tl,
            defs={"updated": acct.now_iso, "is_default": tlid == "~default"},
            id=tlid,
        )
    for i, tk in enumerate(sec["tasks"].get("tasks") or []):
        tkid = res.sym(f"task:{tk['ref']}")
        defs = {
            "task_list_id": "~default",
            "position": f"{i:020d}",
            "time_zone": acct.timezone,
            "updated": tk.get("completed_at") or acct.now_iso,
        }
        world.tasks.tasks[tkid] = _dc(
            st.TaskRecord,
            tk,
            aliases={"task_list": "task_list_id", "parent": "parent_task_id"},
            defs=defs,
            id=tkid,
        )

    def add_cmsg(sid: str, tname: str, mref: str, msg: dict[str, Any]) -> st.ChatMessage:
        mname = res.sym(f"chat_message:{mref}")
        sk = str(
            msg.get("sender_email") or msg.get("sender") or msg.get("sender_user_id") or acct.email
        )
        suid, sem, sname, stype = _person_info(world, sk)
        rxs = []
        for ri, rx in enumerate(msg.get("reactions") or []):
            rk = str(rx.get("email") or rx.get("user_email") or rx.get("user_id") or acct.email)
            ruid, rem, rdisp, _ = _person_info(world, rk)
            rname = str(rx.get("name") or mint.chat_reaction_id(mname, str(rx.get("ref", ri))))
            rxs.append(
                _dc(
                    st.ChatReaction,
                    rx,
                    aliases={"emoji": "emoji_unicode", "user_email": "email"},
                    defs={"user_id": ruid, "display_name": rdisp, "email": rem},
                    name=rname,
                )
            )
        atts = [
            _dc(
                st.ChatAttachment,
                a,
                defs={"content_type": "application/octet-stream"},
                name=str(a.get("name") or mint.chat_attachment_id(mname, str(a.get("ref", ai)))),
            )
            for ai, a in enumerate(msg.get("attachments") or [])
        ]
        mdefs = {
            "sender_user_id": suid,
            "sender_email": sem,
            "sender_name": sname,
            "sender_type": stype,
            "text": "",
            "create_time": acct.now_iso,
        }
        rec = _dc(
            st.ChatMessage,
            msg,
            defs=mdefs,
            name=mname,
            space_id=sid,
            thread_name=tname,
            reactions=rxs,
            attachments=atts,
        )
        world.chat.messages[mname] = rec
        return rec

    ch = sec["chat"]
    spaces = list(ch.get("spaces") or []) + [
        {"space_type": "DIRECT_MESSAGE", **d} for d in (ch.get("dms") or [])
    ]
    for sp in spaces:
        sr, sid = str(sp["ref"]), res.sym(f"space:{sp['ref']}")
        mems = []
        for mem in list(sp.get("memberships") or []) + list(sp.get("members") or []):
            md = {"person": mem} if isinstance(mem, str) else dict(mem)
            mk = str(md.get("email") or md.get("user_id") or md.get("person") or acct.email)
            uid, em, disp, utype = _person_info(world, mk)
            uid = str(md.get("user_id") or uid)
            mdefs = {
                "user_id": uid,
                "email": em,
                "display_name": disp,
                "user_type": utype,
                "create_time": str(sp.get("create_time") or acct.now_iso),
            }
            mems.append(
                _dc(
                    st.ChatMembership,
                    md,
                    defs=mdefs,
                    name=str(md.get("name") or mint.chat_membership_id(sid, uid)),
                )
            )
        t_notifs, latest = (
            dict(sp.get("thread_notification_settings") or {}),
            str(sp.get("last_active_time") or sp.get("create_time") or acct.now_iso),
        )
        for ti, thr in enumerate(sp.get("threads") or []):
            tr = str(thr.get("ref") or f"{sr}_thr_{ti}")
            tname = res.sym(f"chat_thread:{sr}/{tr}")
            if thr.get("notification_setting"):
                t_notifs[tname] = str(thr["notification_setting"])
            for mi, msg in enumerate(thr.get("messages") or []):
                latest = max(
                    latest,
                    add_cmsg(sid, tname, str(msg.get("ref") or f"{tr}_m{mi}"), msg).create_time,
                )
        for mi, msg in enumerate(sp.get("messages") or []):
            mr = str(msg.get("ref") or f"{sr}_m{mi}")
            latest = max(
                latest,
                add_cmsg(
                    sid, str(msg.get("thread_name") or mint.chat_thread_id(sid, mr)), mr, msg
                ).create_time,
            )
        world.chat.spaces[sid] = _dc(
            st.ChatSpace,
            sp,
            defs={"create_time": acct.now_iso},
            name=sid,
            last_active_time=latest,
            memberships=mems,
            group_memberships=list(sp.get("group_memberships") or []),
            thread_notification_settings=t_notifs,
        )
    for msg in ch.get("messages") or []:
        mr, sid = str(msg["ref"]), str(msg.get("space_id") or msg.get("space") or "")
        add_cmsg(sid, str(msg.get("thread_name") or mint.chat_thread_id(sid, mr)), mr, msg)


def compile_world(world_dir: Path | str) -> st.WorkspaceState:
    """Compile a declarative YAML world directory into a unified `WorkspaceState`."""
    wdir = Path(world_dir)
    p_raw = _load_yaml(wdir / "persona.yaml", required=True)
    for req in ("name", "email", "timezone", "now_iso", "world_seed"):
        if not p_raw.get(req):
            raise WorldCompileError(f"persona.yaml missing required field: {req}")
    atype = str(p_raw.get("account_type", "workspace"))
    if atype not in ("workspace", "personal"):
        raise WorldCompileError(f"Invalid account_type in persona.yaml: {atype!r}")
    email = str(p_raw["email"]).strip()
    dom = p_raw.get("domain") or (
        email.split("@", 1)[1] if atype == "workspace" and "@" in email else None
    )
    world = st.WorkspaceState.empty(
        persona=str(p_raw.get("persona") or wdir.name),
        name=str(p_raw["name"]),
        email=email,
        timezone=str(p_raw["timezone"]),
        now_iso=str(p_raw["now_iso"]),
        world_seed=str(p_raw["world_seed"]),
        account_type=atype,  # type: ignore[arg-type]
        domain=str(dom) if dom else None,
    )
    world.account.locale = str(p_raw.get("locale", "en-US"))
    if p_raw.get("role"):
        world.people[email.lower()].role = str(p_raw["role"])

    raw_sec: dict[str, Any] = {
        k: _load_yaml(wdir / f"{k}.yaml")
        for k in ("people", "drive", "gmail", "calendar", "tasks", "chat")
    }
    raw_sec.update({k: _load_dir(wdir / k) for k in ("docs", "sheets", "slides")})
    res = _Resolver(world.id_mint)
    _mint_pass(world, res, raw_sec)
    world.symbols = res.symbols
    sec: dict[str, Any] = {
        k: (
            [(s, res.resolve(d)) for s, d in v]
            if k in ("docs", "sheets", "slides")
            else res.resolve(v)
        )
        for k, v in raw_sec.items()
    }
    for p in _iter_people(sec["people"]):
        pe, pr = str(p.get("email") or "").strip(), str(p.get("ref") or "").strip()
        key = (pe or pr or str(p.get("name"))).lower()
        uid = (
            res.sym(f"person:{pr}")
            if pr
            else str(p.get("chat_user_id") or world.id_mint.chat_user_id(key))
        )
        if key in world.people:
            ex = world.people[key]
            for a in ("name", "is_self", "directory_source", "department", "role", "phone"):
                if p.get(a) is not None:
                    setattr(ex, a, bool(p[a]) if a == "is_self" else str(p[a]))
            ex.in_personal_contacts = ex.in_personal_contacts or bool(p.get("in_personal_contacts"))
        else:
            world.people[key] = _dc(st.PersonRecord, p, email=pe, chat_user_id=uid)

    _build_drive(world, res, sec)
    _build_gmail(world, res, sec["gmail"])
    _build_cal_tasks_chat(world, res, sec)
    return world


# --- Linter (`tw world check`) ---


def _is_synth(value: str) -> bool:
    val = value.strip()
    if not val or val in _ALLOWED:
        return False
    if val.startswith("Label_") and not re.fullmatch(r"Label_\d{9}", val):
        return True
    return bool(_SYNTH_ID.fullmatch(val) or _SEQ_INT.fullmatch(val))


def _scan_raw_ids(node: Any, src: str, problems: list[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _scan_raw_ids(item, src, problems)
    elif isinstance(node, dict):
        for key, val in node.items():
            k = str(key)
            if k in _REF_ID_KEYS or k.endswith(("_id", "_ids", "Id", "Ids")):
                for item in val if isinstance(val, list) else [val]:
                    if (
                        isinstance(item, int)
                        and not isinstance(item, bool)
                        and k == "sheetId"
                        and item < 10_000_000
                    ):
                        problems.append(f"synthetic sheetId {item} in {src}")
                    elif (
                        isinstance(item, str)
                        and not (item.startswith("@") or "{{" in item or "@" in item)
                        and _is_synth(item)
                    ):
                        problems.append(f"synthetic ID {item!r} on {k!r} in {src}")
            _scan_raw_ids(val, src, problems)


def _iter_ids(world: st.WorkspaceState) -> Iterable[tuple[str, str]]:
    yield from (("shared_drive", x) for x in world.drive.shared_drives)
    for fid, f in world.drive.files.items():
        yield ("drive.file", fid)
        yield from (("drive.permission", p.id) for p in f.permissions)
        yield from (("drive.revision", r.id) for r in f.revisions)
        for c in f.comment_threads:
            yield ("drive.comment", c.id)
            yield from (("drive.reply", r.id) for r in c.replies)
        yield from (
            ("docs.tab", str(t.get("tabId", ""))) for t in (f.doc_state or {}).get("tabs") or []
        )
        yield from (
            ("slides.page", str(s.get("objectId", "")))
            for s in (f.slides_state or {}).get("slides") or []
        )
    for k, ids in (
        ("gmail.message", world.gmail.messages),
        ("gmail.thread", world.gmail.threads),
        ("gmail.draft", world.gmail.drafts),
        ("gmail.filter", world.gmail.filters),
        ("calendar.event", world.calendar.events),
        ("tasks.task", world.tasks.tasks),
        ("chat.space", world.chat.spaces),
        ("chat.message", world.chat.messages),
    ):
        yield from ((k, oid) for oid in ids)
    yield from (
        ("gmail.label", lid) for lid, lbl in world.gmail.labels.items() if lbl.type == "USER"
    )
    yield from (
        ("calendar", cid)
        for cid, c in world.calendar.calendars.items()
        if not c.is_primary and not c.is_directory_only
    )
    yield from (("tasks.list", tid) for tid in world.tasks.task_lists if tid != "~default")
    yield from (("people.chat_user_id", p.chat_user_id) for p in world.people.values())


def lint_world(world_dir: Path | str, *, task_prompts: list[str] | None = None) -> list[str]:
    """Validate a YAML world directory and return a list of problems (empty means valid)."""
    wdir, problems = Path(world_dir), []

    def need(cond: bool, msg: str) -> None:
        if not cond:
            problems.append(msg)

    for ypath in sorted(p for p in wdir.rglob("*.y*ml") if p.suffix in (".yaml", ".yml")):
        try:
            _scan_raw_ids(
                yaml.safe_load(ypath.read_text(encoding="utf-8")),
                str(ypath.relative_to(wdir)),
                problems,
            )
        except yaml.YAMLError:
            continue
    try:
        meta = load_persona_meta(wdir)
        world = compile_world(wdir)
    except WorldCompileError as exc:
        return [*problems, f"compile: {exc}"]

    acct = world.account
    self_em = acct.email.lower()
    selves = [p for p in world.people.values() if p.is_self]
    need(len(selves) == 1, f"expected exactly 1 is_self PersonRecord, found {len(selves)}")
    if len(selves) == 1:
        me = selves[0]
        need(
            me.email.lower() == self_em and me.name == acct.name,
            f"is_self ({me.name} <{me.email}>) mismatches persona.yaml",
        )
        if meta.get("role") and me.role:
            need(
                me.role == str(meta["role"]),
                f"self role {me.role!r} disagrees with persona.yaml {meta['role']!r}",
            )
    if acct.account_type == "workspace" and acct.domain:
        need(
            self_em.endswith("@" + acct.domain.lower()),
            f"email {acct.email!r} mismatches domain {acct.domain!r}",
        )
    try:
        ZoneInfo(acct.timezone)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        problems.append(f"invalid IANA timezone: {acct.timezone!r}")
    try:
        need(
            datetime.fromisoformat(acct.now_iso).tzinfo is not None,
            f"now_iso must include offset or Z: {acct.now_iso!r}",
        )
    except ValueError:
        problems.append(f"invalid ISO now_iso: {acct.now_iso!r}")

    opaque: set[str] = set()
    for kind, oid in _iter_ids(world):
        need(not _is_synth(oid), f"synthetic compiled {kind} ID: {oid!r}")
        if len(oid) >= 8 and oid not in _ALLOWED and ("@" not in oid or oid.startswith("c_")):
            opaque.add(oid)
    for v in world.symbols.mapping.values():
        if len(v) >= 8 and v not in _ALLOWED and ("@" not in v or v.startswith("c_")):
            opaque.add(v)
    for f in world.drive.files.values():
        for sh in (f.sheet_state or {}).get("sheets") or []:
            if isinstance(sid := (sh.get("properties") or {}).get("sheetId"), int):
                need(sid >= 10_000_000, f"synthetic compiled sheetId {sid} on {f.title!r}")

    if acct.account_type == "personal":
        for p in world.people.values():
            need(
                p.directory_source is None,
                f"personal account has directory_source={p.directory_source!r} on {p.email}",
            )
        need(not world.drive.shared_drives, "personal account must not define shared_drives")
    need(
        world.drive.root_folder_id in world.drive.files,
        f"drive root_folder_id missing: {world.drive.root_folder_id}",
    )
    for f in world.drive.files.values():
        for pid in f.parent_ids:
            par = world.drive.files.get(pid)
            need(
                par is not None or pid in world.drive.shared_drives,
                f"drive {f.title!r}: missing parent {pid!r}",
            )
            need(
                par is None or par.mime_type == st.MIME_FOLDER,
                f"drive {f.title!r}: parent {pid!r} is not a folder",
            )
        need(
            not f.shared_drive_id or f.shared_drive_id in world.drive.shared_drives,
            f"drive {f.title!r}: missing shared_drive {f.shared_drive_id!r}",
        )
        need(
            f.mime_type != st.MIME_DOC or bool(f.doc_state and f.doc_state.get("title") == f.title),
            f"doc {f.title!r}: invalid doc_state",
        )
        need(
            f.mime_type != st.MIME_SHEET
            or bool(
                f.sheet_state and (f.sheet_state.get("properties") or {}).get("title") == f.title
            ),
            f"sheet {f.title!r}: invalid sheet_state",
        )
        need(
            f.mime_type != st.MIME_SLIDES
            or bool(f.slides_state and f.slides_state.get("title") == f.title),
            f"slides {f.title!r}: invalid slides_state",
        )

    for mid, msg in world.gmail.messages.items():
        need(
            msg.thread_id in world.gmail.threads and mid in world.gmail.threads[msg.thread_id],
            f"gmail {mid}: thread mismatch ({msg.thread_id})",
        )
        if "SENT" in msg.label_ids:
            need(
                _norm_email(msg.sender) == self_em,
                f"gmail SENT message {mid} sender {msg.sender!r} mismatches persona email {self_em!r}",
            )
        for lid in msg.label_ids:
            need(lid in world.gmail.labels, f"gmail {mid}: unknown label {lid!r}")
        for att in msg.attachments:
            need(
                not att.drive_file_id or att.drive_file_id in world.drive.files,
                f"gmail att {att.filename!r}: missing drive file {att.drive_file_id}",
            )
    for did, drf in world.gmail.drafts.items():
        need(
            _norm_email(drf.message.sender) == self_em,
            f"gmail draft {did} sender {drf.message.sender!r} mismatches persona email {self_em!r}",
        )
    for tid, mids in world.gmail.threads.items():
        for mid in mids:
            need(mid in world.gmail.messages, f"gmail thread {tid}: missing message {mid}")
    for flt in world.gmail.filters.values():
        for k in ("addLabelIds", "removeLabelIds"):
            for lid in flt.action.get(k) or []:
                need(lid in world.gmail.labels, f"gmail filter {flt.id}: unknown label {lid!r}")

    primaries = [c for c in world.calendar.calendars.values() if c.is_primary]
    need(len(primaries) == 1, f"calendar expected 1 primary calendar, found {len(primaries)}")
    if len(primaries) == 1:
        need(
            primaries[0].id.lower() == self_em,
            f"primary calendar id {primaries[0].id!r} mismatches persona email {self_em!r}",
        )
        need(
            primaries[0].time_zone == acct.timezone,
            f"primary calendar timezone {primaries[0].time_zone!r} mismatches persona.yaml {acct.timezone!r}",
        )
    for ev in world.calendar.events.values():
        need(
            ev.calendar_id in world.calendar.calendars,
            f"event {ev.summary!r}: missing calendar {ev.calendar_id!r}",
        )
        need(
            not ev.task_id or ev.task_id in world.tasks.tasks,
            f"event {ev.summary!r}: missing task_id {ev.task_id!r}",
        )
        need(
            not ev.recurring_event_id or ev.recurring_event_id in world.calendar.events,
            f"event {ev.summary!r}: missing recurring_event_id",
        )

    need("~default" in world.tasks.task_lists, "tasks missing '~default' task list")
    for tk in world.tasks.tasks.values():
        need(
            tk.task_list_id in world.tasks.task_lists,
            f"task {tk.title!r}: missing task_list_id {tk.task_list_id!r}",
        )
        need(
            not tk.parent_task_id or tk.parent_task_id in world.tasks.tasks,
            f"task {tk.title!r}: missing parent_task_id {tk.parent_task_id!r}",
        )

    for cm in world.chat.messages.values():
        need(cm.space_id in world.chat.spaces, f"chat {cm.name}: missing space_id {cm.space_id!r}")
        need(
            not cm.quoted_message_name or cm.quoted_message_name in world.chat.messages,
            f"chat {cm.name}: missing quoted_message_name",
        )
        for att in cm.attachments:
            need(
                not att.drive_file_id or att.drive_file_id in world.drive.files,
                f"chat att {att.content_name!r}: missing drive file",
            )

    for idx, prompt in enumerate(task_prompts or ()):
        if m := _INLINE_REF.search(prompt):
            problems.append(f"prompt[{idx}] leaks symbolic ref: {m.group(0)!r}")
        if "{{" in prompt or "}}" in prompt:
            problems.append(f"prompt[{idx}] contains unexpanded template braces")
        prompt_no_urls = re.sub(r"https://(?:docs|drive)\.google\.com/\S+", "", prompt)
        if leaked := next((oid for oid in sorted(opaque) if oid in prompt_no_urls), None):
            problems.append(f"prompt[{idx}] leaks opaque ID: {leaked!r}")
    return problems
