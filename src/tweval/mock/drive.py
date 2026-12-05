"""Mock MCP handlers for the official Google Drive MCP server (18 tools).

Operates directly on unified `WorkspaceState.drive` (`WorkspaceFile`) records so edits
from Docs, Sheets, and Slides stay live-projected across `read_file_content`,
`download_file_content`, `contentSnippet`, and `search_files(fullText=...)`.
"""

from __future__ import annotations

import base64
import copy
import csv
import io
import math
import operator
import re
from datetime import timedelta
from typing import Any

from tweval import state as st
from tweval.mock import _helpers as h
from tweval.mock.core import Handler, ToolError

MIME_DOC, MIME_SHEET, MIME_SLIDES, MIME_FOLDER = (
    st.MIME_DOC,
    st.MIME_SHEET,
    st.MIME_SLIDES,
    st.MIME_FOLDER,
)
MIME_SHORTCUT = "application/vnd.google-apps.shortcut"
MIME_PROJECT = "application/vnd.google-apps.project"
_NATIVE_APPS = frozenset({MIME_DOC, MIME_SHEET, MIME_SLIDES})

_CONVERTIBLE: dict[str, str] = {
    **dict.fromkeys(
        (
            "text/plain",
            "text/markdown",
            "text/html",
            "application/rtf",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.oasis.opendocument.text",
        ),
        MIME_DOC,
    ),
    **dict.fromkeys(
        (
            "text/csv",
            "text/tab-separated-values",
            "application/vnd.ms-excel",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.oasis.opendocument.spreadsheet",
        ),
        MIME_SHEET,
    ),
    **dict.fromkeys(
        (
            "application/vnd.ms-powerpoint",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "application/vnd.oasis.opendocument.presentation",
        ),
        MIME_SLIDES,
    ),
}
_READABLE_MIMES = _NATIVE_APPS | frozenset(
    [
        "application/pdf",
        "application/msword",
        "image/png",
        "image/jpeg",
        "image/jpg",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.presentation",
        "application/x-vnd.oasis.opendocument.text",
    ]
)
_ROLE_RANK = {
    "reader": 1,
    "commenter": 2,
    "writer": 3,
    "fileOrganizer": 4,
    "organizer": 5,
    "owner": 6,
}
_SHARE_ROLES = frozenset({"reader", "commenter", "writer"})
_SNIPPET_LIMITS = {
    "UNSPECIFIED": 5000,
    "BRIEF": 1000,
    "MEDIUM": 2500,
    "DETAILED": 5000,
    "MAX_ALLOWED": 20000,
}
_PALETTE = [
    "#ac725e",
    "#d06b64",
    "#f83a22",
    "#fa573c",
    "#ff7537",
    "#ffad46",
    "#42d692",
    "#16a765",
    "#7bd148",
    "#b3dc6c",
    "#fbe983",
    "#fad165",
    "#92e1c0",
    "#9fe1e7",
    "#9fc6e7",
    "#4986e7",
    "#9a9cff",
    "#b99aff",
    "#8f8f8f",
    "#cabdbf",
    "#cca6ac",
    "#f691b2",
    "#cd74e6",
    "#a47ae2",
]
_TIME_OPS = {
    "<=": operator.le,
    "<": operator.lt,
    "=": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
}
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_A1_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_TOKEN_RE = re.compile(
    r"\s+|(?P<PAREN>[()])|(?P<STR>'(?:\\.|[^'\\])*')|(?P<OP><=|>=|!=|[<>=])"
    r"|(?P<WORD>[A-Za-z0-9_]+)|(?P<BAD>.)"
)


# --- Dynamic Live Content Projection, Export & Conversion ---


def _doc_elems_text(elements: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for el in elements:
        if "paragraph" in el:
            out.extend(
                p["textRun"]["content"]
                for p in el["paragraph"].get("elements", [])
                if p.get("textRun", {}).get("content")
            )
        elif "table" in el:
            for row in el["table"].get("tableRows", []):
                out.append(
                    " | ".join(
                        _doc_elems_text(c.get("content", [])).strip()
                        for c in row.get("tableCells", [])
                    )
                    + "\n"
                )
        elif "tableOfContents" in el:
            out.append(_doc_elems_text(el["tableOfContents"].get("content", [])))
    return "".join(out)


def _extract_doc_text(doc_state: dict[str, Any]) -> str:
    tabs = doc_state.get("tabs")
    if not isinstance(tabs, list) or not tabs:
        return _doc_elems_text(doc_state.get("body", [])).strip()
    chunks = []
    for tab in tabs:
        parts = [_doc_elems_text(tab.get("body", [])).strip()]
        for grp in ("headers", "footers", "footnotes"):
            parts.extend(
                _doc_elems_text(s.get("content", [])).strip()
                for s in (tab.get(grp) or {}).values()
                if isinstance(s, dict)
            )
        txt = "\n".join(p for p in parts if p)
        if txt:
            chunks.append(f"[{tab['title']}]\n{txt}" if len(tabs) > 1 and tab.get("title") else txt)
    return "\n\n".join(chunks)


def _cell_str(cell: Any) -> str:
    if not isinstance(cell, dict):
        return "" if cell is None else str(cell)
    for k in ("formatted", "formattedValue"):
        if cell.get(k) not in (None, ""):
            return str(cell[k])
    for k in ("value", "raw"):
        if cell.get(k) is not None:
            return str(cell[k])
    for k in ("effectiveValue", "userEnteredValue"):
        v = cell.get(k)
        if isinstance(v, dict):
            for f in ("stringValue", "numberValue", "boolValue", "formulaValue"):
                if v.get(f) is not None:
                    return str(v[f])
        elif v is not None:
            return str(v)
    return ""


def _sheet_tables(sheet_state: dict[str, Any]) -> list[tuple[str, list[list[str]]]]:
    tables: list[tuple[str, list[list[str]]]] = []
    for idx, sheet in enumerate(sheet_state.get("sheets", [])):
        title = sheet.get("properties", {}).get("title") or f"Sheet{idx + 1}"
        grid: dict[tuple[int, int], str] = {}
        if isinstance(sheet.get("cells"), dict):
            for key, cell in sheet["cells"].items():
                coord: tuple[int, int] | None = None
                if isinstance(key, tuple) and len(key) == 2:
                    coord = (int(key[0]), int(key[1]))
                elif isinstance(key, str) and "," in key:
                    r_s, c_s = key.split(",", 1)
                    coord = (int(r_s.strip()), int(c_s.strip()))
                elif isinstance(key, str) and (m := _A1_RE.match(key.strip())):
                    col = 0
                    for ch in m.group(1).upper():
                        col = col * 26 + (ord(ch) - 64)
                    coord = (int(m.group(2)) - 1, col - 1)
                if coord is not None:
                    grid[coord] = _cell_str(cell)
        elif isinstance(sheet.get("data"), list):
            for blk in sheet["data"]:
                sr, sc = int(blk.get("startRow", 0)), int(blk.get("startColumn", 0))
                for ro, row_obj in enumerate(blk.get("rowData", [])):
                    for co, cell in enumerate(row_obj.get("values", [])):
                        if txt := _cell_str(cell):
                            grid[(sr + ro, sc + co)] = txt
        if not grid:
            tables.append((title, []))
            continue
        mr, mc = max(r for r, _ in grid), max(c for _, c in grid)
        tables.append(
            (title, [[grid.get((r, c), "") for c in range(mc + 1)] for r in range(mr + 1)])
        )
    return tables


def _extract_sheet_text(sheet_state: dict[str, Any]) -> str:
    return "\n\n".join(
        "\n".join([f"# {t}", *(", ".join(r) for r in rows if any(c != "" for c in r))])
        for t, rows in _sheet_tables(sheet_state)
    )


def _export_sheet_csv(sheet_state: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    wr = csv.writer(buf, lineterminator="\n")
    tables = _sheet_tables(sheet_state)
    for idx, (title, rows) in enumerate(tables):
        if len(tables) > 1:
            if idx:
                wr.writerow([])
            wr.writerow([title])
        wr.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _slide_elems_text(elements: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for el in elements:
        if "shape" in el:
            txt = "".join(
                te["textRun"]["content"]
                for te in el["shape"].get("text", {}).get("textElements", [])
                if te.get("textRun", {}).get("content")
            ).strip()
            if txt:
                lines.append(txt)
        elif "table" in el:
            for row in el["table"].get("tableRows", []):
                lines.append(
                    " | ".join(
                        "".join(
                            te["textRun"]["content"]
                            for te in c.get("text", {}).get("textElements", [])
                            if te.get("textRun", {}).get("content")
                        ).strip()
                        for c in row.get("tableCells", [])
                    )
                )
        elif "elementGroup" in el:
            lines.extend(_slide_elems_text(el["elementGroup"].get("children", [])))
    return lines


def _extract_slides_text(slides_state: dict[str, Any]) -> str:
    out = []
    for idx, slide in enumerate(slides_state.get("slides", []), start=1):
        lines = [f"Slide {idx}:", *_slide_elems_text(slide.get("pageElements", []))]
        notes = _slide_elems_text(slide.get("notesPage", {}).get("pageElements", []))
        if notes:
            lines.append("Speaker Notes: " + " ".join(notes))
        out.append("\n".join(lines))
    return "\n\n".join(out)


def _extract_live_text(rec: st.WorkspaceFile) -> str:
    if rec.mime_type == MIME_DOC and rec.doc_state is not None:
        return _extract_doc_text(rec.doc_state)
    if rec.mime_type == MIME_SHEET and rec.sheet_state is not None:
        return _extract_sheet_text(rec.sheet_state)
    if rec.mime_type == MIME_SLIDES and rec.slides_state is not None:
        return _extract_slides_text(rec.slides_state)
    if not rec.blob_bytes:
        return ""
    if rec.blob_bytes.startswith(b"%PDF-"):
        chunks = re.findall(r"\(([^()]*)\)\s*Tj", rec.blob_bytes.decode("latin-1", "ignore"))
        if chunks:
            return "\n".join(
                c.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\") for c in chunks
            )
    return rec.blob_bytes.decode("utf-8", errors="replace")


def _minimal_pdf_bytes(title: str, text: str) -> bytes:
    lines = [title, *(ln for ln in text.splitlines() if ln.strip())]
    ops = ["BT", "/F1 11 Tf", "72 740 Td"]
    for idx, ln in enumerate(lines):
        esc = (
            ln.encode("latin-1", "replace")
            .decode("latin-1")
            .replace("\\", r"\\")
            .replace("(", r"\(")
            .replace(")", r"\)")
        )
        ops.append(("0 -14 Td\n" if idx else "") + f"({esc}) Tj")
    ops.append("ET")
    stream = ("\n".join(ops) + "\n").encode("latin-1")
    return (
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >> endobj\n"
        + f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
        + stream
        + b"endstream endobj\n%%EOF\n"
    )


def _seed_native(
    w: st.WorkspaceState,
    fid: str,
    target: str,
    src_mime: str,
    raw: bytes,
    doc_s: dict[str, Any] | None,
    sheet_s: dict[str, Any] | None,
    slides_s: dict[str, Any] | None,
) -> None:
    text = raw.decode("utf-8", errors="replace")
    if target == MIME_DOC and doc_s is not None:
        body: list[dict[str, Any]] = [
            {"startIndex": 0, "endIndex": 1, "sectionBreak": {"sectionStyle": {}}}
        ]
        cur = 1
        for line in text.splitlines() or [""]:
            chunk = line + "\n"
            u16 = len(chunk.encode("utf-16-le")) // 2
            body.append(
                {
                    "startIndex": cur,
                    "endIndex": cur + u16,
                    "paragraph": {
                        "elements": [
                            {
                                "startIndex": cur,
                                "endIndex": cur + u16,
                                "textRun": {"content": chunk},
                            }
                        ],
                        "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                    },
                }
            )
            cur += u16
        doc_s["tabs"][0]["body"] = body
    elif target == MIME_SHEET and sheet_s is not None:
        cells: dict[str, dict[str, Any]] = {}
        for r_i, row in enumerate(
            csv.reader(io.StringIO(text), delimiter="\t" if "tab" in src_mime else ",")
        ):
            for c_i, s in enumerate(row):
                val: Any = s
                if s.strip():
                    try:
                        val = int(s.strip())
                    except ValueError:
                        try:
                            f = float(s.strip())
                            val = f if math.isfinite(f) else s
                        except ValueError:
                            val = s
                cells[f"{r_i},{c_i}"] = {
                    "raw": val,
                    "formula": None,
                    "value": val,
                    "formatted": s,
                    "format": {},
                }
        sheet_s["sheets"][0]["cells"] = cells
    elif target == MIME_SLIDES and slides_s is not None and text.strip():
        slides_s["slides"][0]["pageElements"].append(
            {
                "objectId": w.id_mint.slides_object_id(f"import:{fid}"),
                "shape": {
                    "shapeType": "TEXT_BOX",
                    "text": {"textElements": [{"textRun": {"content": text + "\n"}}]},
                },
            }
        )


# --- Permissions, Derived Metadata & Serialization ---


def _perm_key(p: st.DrivePermission) -> tuple[str, str]:
    if cid := getattr(p, "chat_space_id", None):
        return ("chat", cid)
    if p.type == "anyone" or p.id == "anyoneWithLink":
        return ("anyone", "anyoneWithLink")
    if p.type == "domain":
        return ("domain", (p.domain or p.display_name or "").lower())
    return (p.type, (p.email_address or p.id).lower())


def _is_expired(w: st.WorkspaceState, p: st.DrivePermission) -> bool:
    exp = getattr(p, "expiration_time", None)
    return bool(exp and h.parse_iso_dt(exp) <= h.parse_iso_dt(w.now_iso()))


def _active_perms(w: st.WorkspaceState, rec: st.WorkspaceFile) -> list[st.DrivePermission]:
    perms = [p for p in rec.permissions if not _is_expired(w, p)]
    seen = {_perm_key(p) for p in perms}
    if not getattr(rec, "inherited_permissions_disabled", False):
        visited, queue = {rec.id}, list(rec.parent_ids)
        while queue:
            pid = queue.pop(0)
            if pid in visited or (parent := w.drive.files.get(pid)) is None:
                continue
            visited.add(pid)
            for p in parent.permissions:
                if not _is_expired(w, p) and p.role != "owner" and (k := _perm_key(p)) not in seen:
                    seen.add(k)
                    perms.append(p)
            if not getattr(parent, "inherited_permissions_disabled", False):
                queue.extend(parent.parent_ids)
    return perms


def _role_for(w: st.WorkspaceState, rec: st.WorkspaceFile, email: str) -> str | None:
    target = email.strip().lower()
    if rec.owner_email and rec.owner_email.lower() == target:
        return "owner"
    dom = target.rsplit("@", 1)[1] if "@" in target else ""
    best: str | None = None
    for p in _active_perms(w, rec):
        cid = getattr(p, "chat_space_id", None)
        hit = (
            (p.email_address and p.email_address.lower() == target)
            or (p.type == "domain" and dom and (p.domain or "").lower() == dom)
            or p.type == "anyone"
            or (
                cid in w.chat.spaces
                and any(
                    m.email.lower() == target and m.state == "JOINED"
                    for m in w.chat.spaces[cid].memberships
                )
            )
        )
        if hit and _ROLE_RANK.get(p.role, 0) > _ROLE_RANK.get(best or "", 0):
            best = p.role
    return best


def _req_role(w: st.WorkspaceState, rec: st.WorkspaceFile) -> str | None:
    if not rec.is_accessible:
        return None
    role = _role_for(w, rec, w.self_person().email)
    return role if role is not None else ("writer" if rec.shared_drive_id else "reader")


def _sd_restrictions(w: st.WorkspaceState, sd_id: str | None) -> dict[str, bool]:
    ent = w.drive.shared_drives.get(sd_id) if sd_id else None
    return (
        {k: bool(v) for k, v in ent["restrictions"].items()}
        if isinstance(ent, dict) and isinstance(ent.get("restrictions"), dict)
        else {}
    )


def _dl_restricted(w: st.WorkspaceState, rec: st.WorkspaceFile, role: str | None) -> bool:
    rank = _ROLE_RANK.get(role or "", 0)
    if rank >= _ROLE_RANK["organizer"]:
        return False
    dr = getattr(rec, "download_restriction", None) or {}
    if (dr.get("restrictedWriter") and rank <= _ROLE_RANK["writer"]) or (
        dr.get("restrictedReader") and rank <= _ROLE_RANK["commenter"]
    ):
        return True
    return bool(
        _sd_restrictions(w, rec.shared_drive_id).get("copyRequiresWriterPermission")
        and rank <= _ROLE_RANK["commenter"]
    )


def _ancestors(w: st.WorkspaceState, rec: st.WorkspaceFile) -> set[str]:
    seen: set[str] = set()
    stack = list(rec.parent_ids)
    if rec.shared_drive_id:
        stack.append(rec.shared_drive_id)
    elif not stack and not rec.shared_with_me and rec.id != w.drive.root_folder_id:
        stack.append(w.drive.root_folder_id)
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if parent := w.drive.files.get(pid):
            stack.extend(parent.parent_ids)
            if parent.shared_drive_id:
                stack.append(parent.shared_drive_id)
    return seen


def _eff_trashed(w: st.WorkspaceState, rec: st.WorkspaceFile) -> bool:
    return rec.trashed or any(
        (p := w.drive.files.get(aid)) is not None and p.trashed for aid in _ancestors(w, rec)
    )


def _is_ext(org: str, email: str | None) -> bool:
    return bool(email and "@" in email and email.rsplit("@", 1)[1].lower() != org)


def _visibility(w: st.WorkspaceState, rec: st.WorkspaceFile) -> str:
    perms = _active_perms(w, rec)
    for p in perms:
        if p.type == "anyone":
            return "PUBLIC" if p.allow_file_discovery else "UNLISTED"
    for p in perms:
        if p.type == "domain":
            return "PUBLIC_TO_DOMAIN" if p.allow_file_discovery else "UNLISTED_TO_DOMAIN"
    return "PRIVATE"


def _externality(w: st.WorkspaceState, rec: st.WorkspaceFile) -> str:
    if w.account.account_type == "personal" or not w.account.domain:
        return "NOT_APPLICABLE"
    org = w.account.domain.lower()
    for p in _active_perms(w, rec):
        if (
            p.type == "anyone"
            or (p.type == "domain" and (p.domain or "").lower() != org)
            or (p.role != "owner" and _is_ext(org, p.email_address))
        ):
            return "SHARED_EXTERNALLY"
    if _is_ext(org, rec.owner_email):
        return "OWNED_EXTERNALLY"
    if _is_ext(org, getattr(rec, "creator_email", None) or rec.owner_email):
        return "CREATOR_EXTERNAL"
    return "NOT_EXTERNAL"


def _follow_ups(w: st.WorkspaceState, rec: st.WorkspaceFile) -> list[dict[str, str]]:
    me = w.self_person().email.lower()
    out = []
    for t in rec.comment_threads:
        if t.status.upper() != "OPEN":
            continue
        if t.assignee_email and t.assignee_email.lower() == me:
            out.append({"commentId": t.id, "type": "ASSIGNMENT"})
        elif getattr(t, "is_suggestion", False) and rec.owner_email.lower() == me:
            out.append({"commentId": t.id, "type": "SUGGESTION"})
    return out


def _pub_meta(
    w: st.WorkspaceState, rec: st.WorkspaceFile, rev_id: str | None = None
) -> dict[str, Any]:
    pub_rev = (
        rev_id
        or (rec.revisions[-1].id if rec.revisions else None)
        or getattr(rec, "published_revision_id", None)
        or w.id_mint.drive_revision_id(f"pub:{rec.id}")
    )
    urls = {
        MIME_DOC: f"https://docs.google.com/document/d/e/{rec.id}/pub",
        MIME_SHEET: f"https://docs.google.com/spreadsheets/d/e/{rec.id}/pubhtml",
        MIME_SLIDES: f"https://docs.google.com/presentation/d/e/{rec.id}/pub",
    }
    return {
        "autoPublishEnabled": bool(rec.published_auto),
        "publishedOutsideDomain": bool(rec.published_outside_domain),
        "publishedRevisionId": pub_rev,
        "publishedUrl": rec.published_url
        or urls.get(rec.mime_type, f"https://drive.google.com/file/d/{rec.id}/pub"),
    }


def _view_url(rec: st.WorkspaceFile) -> str:
    return (
        f"https://drive.google.com/drive/projects/{rec.id}"
        if rec.mime_type == MIME_PROJECT
        else st.file_view_url(rec.id, rec.mime_type)
    )


def _ser_file(
    w: st.WorkspaceState,
    rec: st.WorkspaceFile,
    args: dict[str, Any] | None = None,
    *,
    allow_pub: bool = False,
) -> dict[str, Any]:
    a = args or {}
    inc_snip = not bool(a.get("excludeContentSnippets", False))
    verb = a.get("snippetVerbosity") or "DETAILED"
    rank = _ROLE_RANK.get(_req_role(w, rec) or "", 0)
    is_dir = rec.mime_type == MIME_FOLDER
    can_add = is_dir and rank >= _ROLE_RANK["writer"]
    live = "" if is_dir else _extract_live_text(rec)
    ext = None
    if not rec.mime_type.startswith("application/vnd.google-apps."):
        explicit = getattr(rec, "file_extension", None)
        ext = (
            str(explicit).lstrip(".")
            if explicit
            else (
                rec.title.rsplit(".", 1)[1]
                if "." in rec.title and not rec.title.endswith(".")
                else None
            )
        )
    dr = getattr(rec, "download_restriction", None)
    fp = getattr(rec, "folder_properties", None) if is_dir else None
    sd = getattr(rec, "shortcut_details", None) if rec.mime_type == MIME_SHORTCUT else None

    data: dict[str, Any] = {
        "id": rec.id,
        "title": rec.title,
        "mimeType": rec.mime_type,
        "parentId": rec.parent_ids[0] if rec.parent_ids else None,
        "sharedDriveId": rec.shared_drive_id,
        "owner": rec.owner_email or None,
        "description": rec.description or None,
        "contentSnippet": live[: _SNIPPET_LIMITS.get(verb, 5000)] if (inc_snip and live) else None,
        "createdTime": rec.created_time,
        "modifiedTime": rec.modified_time,
        "viewedByMeTime": getattr(rec, "viewed_by_me_time", None),
        "sharedWithMeTime": getattr(rec, "shared_with_me_time", None)
        or (rec.created_time if rec.shared_with_me else None),
        "fileExtension": ext,
        "fileSize": None
        if is_dir
        else str(len(rec.blob_bytes) if rec.blob_bytes is not None else len(live.encode("utf-8"))),
        "etag": rec.etag,
        "starred": bool(rec.starred),
        "trashed": bool(rec.trashed),
        "readOnly": bool(rec.read_only),
        "readOnlyReason": rec.read_only_reason if rec.read_only else None,
        "writersCanShare": bool(getattr(rec, "writers_can_share", True)),
        "inheritedPermissionsDisabled": bool(getattr(rec, "inherited_permissions_disabled", False))
        if is_dir
        else False,
        "resourceUri": f"https://drivemcp.googleapis.com/v1/files/{rec.id}",
        "viewUrl": _view_url(rec),
        "capabilities": {
            "canAddChildren": can_add,
            "canEdit": (not rec.read_only) and rank >= _ROLE_RANK["writer"],
            "canMoveItemWithinDrive": rank >= _ROLE_RANK["writer"],
            "canTrash": rank >= _ROLE_RANK["owner"]
            or (bool(rec.shared_drive_id) and rank >= _ROLE_RANK["writer"]),
        },
        "canAddChildren": can_add,
        "downloadRestriction": h.drop_none(dr)
        if isinstance(dr, dict) and h.drop_none(dr)
        else None,
        "followUps": _follow_ups(w, rec),
        "folderProperties": h.drop_none(fp) if isinstance(fp, dict) else None,
        "shortcutDetails": h.drop_none(sd) if isinstance(sd, dict) else None,
        "projectMetadata": getattr(rec, "project_metadata", None)
        if rec.mime_type == MIME_PROJECT
        else None,
    }
    if a.get("includeRichMetadata"):
        owner_p = w.person_by_email(rec.owner_email) if rec.owner_email else None
        c_ts = [t.modified_time for t in rec.comment_threads] + [
            r.modified_time for t in rec.comment_threads for r in t.replies
        ]
        data.update(
            {
                "ownerName": owner_p.name if owner_p else (rec.owner_email or None),
                "lastModifyingUserEmail": rec.last_modifying_user_email or None,
                "lastModifyingUserName": rec.last_modifying_user_name or None,
                "visibility": _visibility(w, rec),
                "lastCommentedTime": max(c_ts) if c_ts else None,
                "publishMetadata": _pub_meta(w, rec)
                if (allow_pub and rec.published and rank >= _ROLE_RANK["reader"])
                else None,
            }
        )
    if a.get("includeExternalityState"):
        data["externalityState"] = _externality(w, rec)
    return h.drop_none(data)


def _ser_perm(w: st.WorkspaceState, rec: st.WorkspaceFile, p: st.DrivePermission) -> dict[str, Any]:
    dname = None
    if p.type != "anyone":
        person = w.person_by_email(p.email_address) if p.email_address else None
        dname = p.display_name or (
            p.domain if p.type == "domain" else (person.name if person else p.email_address)
        )
    return h.drop_none(
        {
            "id": p.id,
            "type": p.type,
            "role": p.role,
            "emailAddress": p.email_address,
            "displayName": dname,
            "chatSpaceId": getattr(p, "chat_space_id", None),
            "expirationTime": getattr(p, "expiration_time", None),
            "pendingOwner": True
            if getattr(p, "pending_owner", False) and p.type == "user" and not rec.shared_drive_id
            else None,
            "view": getattr(p, "view", None),
        }
    )


def _ser_rev(
    w: st.WorkspaceState, rec: st.WorkspaceFile, rev: st.DriveRevision, *, latest: bool
) -> dict[str, Any]:
    can_dl = getattr(rev, "can_download", not _dl_restricted(w, rec, _req_role(w, rec)))
    pub = (
        _pub_meta(w, rec, rev_id=rev.id)
        if (getattr(rev, "published", False) or (latest and rec.published))
        else None
    )
    return h.drop_none(
        {
            "id": rev.id,
            "mimeType": rev.mime_type or rec.mime_type,
            "modifiedTime": rev.modified_time,
            "lastModifyingUserName": rev.modifier_name or rev.modifier_email,
            "canDownload": bool(can_dl),
            "pinned": bool(rev.keep_forever),
            "fileEtag": getattr(rev, "file_etag", None) or rec.etag,
            "publishMetadata": pub,
        }
    )


def _ser_sd(w: st.WorkspaceState, sd_id: str, entry: Any) -> dict[str, Any]:
    d = entry if isinstance(entry, dict) else {"name": str(entry)}
    caps, rest = d.get("capabilities") or {}, d.get("restrictions") or {}
    return h.drop_none(
        {
            "id": sd_id,
            "name": str(d.get("name", "")),
            "creator": d.get("creator") or w.account.email,
            "createTime": d.get("createTime") or d.get("create_time") or w.now_iso(),
            "hidden": bool(d.get("hidden", False)),
            "capabilities": {
                "canAddChildren": bool(caps.get("canAddChildren", True)),
                "canDownloadFiles": bool(caps.get("canDownloadFiles", True)),
            },
            "restrictions": {
                "copyRequiresWriterPermission": bool(
                    rest.get("copyRequiresWriterPermission", False)
                ),
                "domainUsersOnly": bool(rest.get("domainUsersOnly", False)),
                "driveMembersOnly": bool(rest.get("driveMembersOnly", False)),
                "sharingFoldersRequiresOrganizerPermission": bool(
                    rest.get("sharingFoldersRequiresOrganizerPermission", False)
                ),
            },
        }
    )


def _check_snippet_args(args: dict[str, Any]) -> None:
    if args.get("excludeContentSnippets") and args.get("snippetVerbosity") is not None:
        raise ToolError("excludeContentSnippets=true cannot be combined with snippetVerbosity.")


def _resolve_parent(w: st.WorkspaceState, parent_id: str | None) -> tuple[str, str | None]:
    if not parent_id or parent_id == "root":
        return w.drive.root_folder_id, None
    if parent_id in w.drive.shared_drives:
        return parent_id, parent_id
    folder = h.require_file(w, parent_id)
    if folder.mime_type != MIME_FOLDER:
        raise ToolError(f"Parent {parent_id} is not a folder.")
    return folder.id, folder.shared_drive_id


def _decode_upload(args: dict[str, Any], *, allow_dep: bool) -> tuple[bool, bytes]:
    has_t, has_b, has_d = (
        "textContent" in args,
        "base64Content" in args,
        allow_dep and "content" in args,
    )
    if sum((has_t, has_b, has_d)) > 1:
        raise ToolError("Specify at most one of textContent or base64Content.")
    if has_t:
        return True, args["textContent"].encode("utf-8")
    if has_b or has_d:
        try:
            return True, base64.b64decode(
                args["base64Content"] if has_b else args["content"], validate=True
            )
        except Exception as exc:
            raise ToolError("Invalid base64 content.") from exc
    return False, b""


# --- Compact Recursive-Descent Drive Query Parser ---


def _tokenize(query: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    for m in _TOKEN_RE.finditer(query):
        kind = m.lastgroup
        if kind is None:
            continue
        if kind == "BAD":
            raise ToolError(
                "Unterminated string literal in query."
                if m.group() == "'"
                else f"Unexpected char {m.group()!r}."
            )
        val = re.sub(r"\\(.)", r"\1", m.group()[1:-1]) if kind == "STR" else m.group()
        tokens.append((val if kind == "PAREN" else kind, val))
    return tokens


class _QueryParser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens, self.pos, self.mentions_trashed = tokens, 0, False

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self) -> Any:
        node = self._or()
        if self._peek() is not None:
            raise ToolError(f"Unexpected token {self._peek()!r} in query.")
        return node

    def _or(self) -> Any:
        left = self._and()
        while (t := self._peek()) and t[0] == "WORD" and t[1].lower() == "or":
            self._take()
            left = ("or", left, self._and())
        return left

    def _and(self) -> Any:
        left = self._not()
        while (t := self._peek()) and t[0] == "WORD" and t[1].lower() == "and":
            self._take()
            left = ("and", left, self._not())
        return left

    def _not(self) -> Any:
        if (t := self._peek()) and t[0] == "WORD" and t[1].lower() == "not":
            self._take()
            return ("not", self._not())
        return self._atom()

    def _atom(self) -> Any:
        tok = self._peek()
        if tok is None:
            raise ToolError("Unexpected end of query.")
        if tok[0] == "(":
            self._take()
            node = self._or()
            if self._peek() != (")", ")"):
                raise ToolError("Missing closing parenthesis in query.")
            self._take()
            return node
        if tok[0] == "STR":
            val = self._take()[1]
            kw = self._peek()
            if not kw or kw[0] != "WORD" or kw[1].lower() != "in":
                raise ToolError(f"Expected 'in' after {val!r}.")
            self._take()
            fld = self._peek()
            if not fld or fld[0] != "WORD":
                raise ToolError("Expected field name after 'in'.")
            return ("in", val, self._take()[1])
        if tok[0] != "WORD":
            raise ToolError(f"Unexpected token {tok[1]!r}.")
        field = self._take()[1]
        if field == "trashed":
            self.mentions_trashed = True
        op_t = self._peek()
        if op_t and op_t[0] == "OP":
            op = self._take()[1]
        elif op_t and op_t[0] == "WORD" and op_t[1].lower() == "contains":
            self._take()
            op = "contains"
        else:
            raise ToolError(f"Expected operator after {field!r}.")
        val_t = self._peek()
        if val_t and val_t[0] == "STR":
            return ("cmp", field, op, self._take()[1])
        if val_t and val_t[0] == "WORD" and val_t[1].lower() in ("true", "false"):
            return ("cmp", field, op, self._take()[1].lower() == "true")
        raise ToolError(f"Expected quoted string or boolean after {field} {op}.")


def _norm_search_text(text: str) -> str:
    """Normalize Drive filename/text separators (_, ., -) into spaces for Drive-like matching."""
    return re.sub(r"[\s_.\-]+", " ", text.lower()).strip()


def _cmp_str(actual: str, op: str, expected: Any, *, tokenize_separators: bool = False) -> bool:
    if not isinstance(expected, str) or op not in ("contains", "=", "!="):
        raise ToolError(f"Invalid string comparison: {op!r} {expected!r}.")
    a, e = actual.lower(), expected.lower()
    if op == "contains":
        if e in a:
            return True
        if tokenize_separators:
            ne = _norm_search_text(expected)
            return bool(ne) and ne in _norm_search_text(actual)
        return False
    return (a == e) if op == "=" else (a != e)


def _eval_file_q(w: st.WorkspaceState, rec: st.WorkspaceFile, node: Any) -> bool:
    kind = node[0]
    if kind in ("or", "and"):
        return (
            (_eval_file_q(w, rec, node[1]) or _eval_file_q(w, rec, node[2]))
            if kind == "or"
            else (_eval_file_q(w, rec, node[1]) and _eval_file_q(w, rec, node[2]))
        )
    if kind == "not":
        return not _eval_file_q(w, rec, node[1])
    me = w.self_person().email.lower()
    if kind == "in":
        val, field = node[1], node[2]
        if field == "ancestors":
            return (w.drive.root_folder_id if val == "root" else val) in _ancestors(w, rec)
        if field == "owners":
            return rec.owner_email.lower() == (me if val.lower() == "me" else val.lower())
        if field in ("readers", "writers"):
            role = _role_for(w, rec, me if val.lower() == "me" else val.lower())
            return (
                _ROLE_RANK.get(role or "", 0)
                >= _ROLE_RANK["writer" if field == "writers" else "reader"]
            )
        if field == "folderProperties":
            if val not in ("syncedComputer", "syncFolder"):
                raise ToolError(f"Unsupported folderProperties value: {val!r}")
            return rec.mime_type == MIME_FOLDER and bool(
                (getattr(rec, "folder_properties", None) or {}).get(val)
            )
        raise ToolError(f"Unsupported 'in' query field: {field!r}")

    _, field, op, val = node
    if field == "title":
        return _cmp_str(rec.title, op, val, tokenize_separators=True)
    if field == "mimeType":
        return _cmp_str(rec.mime_type, op, val)
    if field == "fullText":
        if op != "contains" or not isinstance(val, str):
            raise ToolError("fullText only supports 'contains' with a string.")
        needle = val.lower()
        norm_needle = _norm_search_text(val)
        haystacks = (rec.title, rec.description, _extract_live_text(rec))
        return any(
            needle in hay.lower() or (bool(norm_needle) and norm_needle in _norm_search_text(hay))
            for hay in haystacks
            if hay
        )
    if field in ("modifiedTime", "viewedByMeTime", "createdTime"):
        if not isinstance(val, str) or op not in _TIME_OPS:
            raise ToolError(f"Invalid timestamp clause on {field}.")
        try:
            exp_dt = h.parse_iso_dt(val)
        except ValueError as exc:
            raise ToolError(f"Invalid RFC3339 timestamp: {val!r}") from exc
        actual_ts = (
            rec.modified_time
            if field == "modifiedTime"
            else (
                rec.created_time
                if field == "createdTime"
                else getattr(rec, "viewed_by_me_time", None)
            )
        )
        return bool(actual_ts and _TIME_OPS[op](h.parse_iso_dt(actual_ts), exp_dt))
    if field in ("sharedWithMe", "starred", "trashed"):
        if op not in ("=", "!=") or not isinstance(val, bool):
            raise ToolError(f"{field} requires '=' or '!=' with a boolean.")
        act = (
            _eff_trashed(w, rec)
            if field == "trashed"
            else (rec.shared_with_me if field == "sharedWithMe" else rec.starred)
        )
        return (act == val) if op == "=" else (act != val)
    if op not in ("=", "!=") or not isinstance(val, str):
        raise ToolError(f"{field} requires '=' or '!=' with a string.")
    if field == "parentId":
        parents = set(rec.parent_ids) or (
            {rec.shared_drive_id}
            if rec.shared_drive_id
            else (set() if rec.shared_with_me else {w.drive.root_folder_id})
        )
        hit = (w.drive.root_folder_id if val == "root" else val) in parents
    elif field in ("owner", "creator", "sharedFrom", "sharedTo"):
        target = me if val.lower() == "me" else val.lower()
        if field == "owner":
            hit = rec.owner_email.lower() == target
        elif field == "creator":
            hit = (getattr(rec, "creator_email", None) or rec.owner_email).lower() == target
        elif field == "sharedFrom":
            hit = (
                getattr(rec, "shared_from", None) or (rec.owner_email if rec.shared_with_me else "")
            ).lower() == target
        else:
            hit = any(
                p.role != "owner" and p.email_address and p.email_address.lower() == target
                for p in _active_perms(w, rec)
            )
    elif field == "visibility":
        vis = _visibility(w, rec)
        vmap = {
            "anyonewithlink": vis == "UNLISTED",
            "anyonecanfind": vis == "PUBLIC",
            "anyone": vis in {"PUBLIC", "UNLISTED"},
            "domainwithlink": vis == "UNLISTED_TO_DOMAIN",
            "domaincanfind": vis == "PUBLIC_TO_DOMAIN",
            "domain": vis in {"PUBLIC_TO_DOMAIN", "UNLISTED_TO_DOMAIN"},
            "limited": vis == "PRIVATE",
            "external": _externality(w, rec) == "SHARED_EXTERNALLY",
        }
        if val.lower() not in vmap:
            raise ToolError(f"Unsupported visibility value: {val!r}")
        hit = vmap[val.lower()]
    elif field == "followUp":
        fups = _follow_ups(w, rec)
        fmap = {
            "assignedcomments": any(f["type"] == "ASSIGNMENT" for f in fups),
            "todos": any(f["type"] == "ASSIGNMENT" for f in fups),
            "actionitems": any(f["type"] == "ASSIGNMENT" for f in fups),
            "suggestions": any(f["type"] == "SUGGESTION" for f in fups),
            "any": bool(fups),
        }
        if val.lower() not in fmap:
            raise ToolError(f"Unsupported followUp value: {val!r}")
        hit = fmap[val.lower()]
    else:
        raise ToolError(f"Unsupported search_files query field: {field!r}")
    return hit if op == "=" else not hit


def _eval_sd_q(sd: dict[str, Any], node: Any) -> bool:
    if node[0] in ("or", "and"):
        return (
            (_eval_sd_q(sd, node[1]) or _eval_sd_q(sd, node[2]))
            if node[0] == "or"
            else (_eval_sd_q(sd, node[1]) and _eval_sd_q(sd, node[2]))
        )
    if node[0] == "not":
        return not _eval_sd_q(sd, node[1])
    if node[0] == "cmp" and node[1] == "name":
        return _cmp_str(sd["name"], node[2], node[3])
    raise ToolError(f"list_shared_drives query only supports 'name', got {node!r}.")


# --- 18 Official Google Drive MCP Tool Handlers ---


def _store_new_file(
    w: st.WorkspaceState,
    fid: str,
    title: str,
    mime: str,
    parent_id: str,
    sd_id: str | None,
    *,
    desc: str = "",
    blob: bytes | None = None,
    doc_s: dict[str, Any] | None = None,
    sheet_s: dict[str, Any] | None = None,
    slides_s: dict[str, Any] | None = None,
    rev_id: str | None = None,
) -> st.WorkspaceFile:
    now, me = w.tick_iso(), w.self_person()
    etag = w.id_mint.etag(f"{fid}:{now}:{w.clock_seq}")
    revs: list[st.DriveRevision] = []
    if mime != MIME_FOLDER:
        rev = st.DriveRevision(
            id=rev_id or w.id_mint.drive_revision_id(w.id_mint.next_key("rev")),
            modified_time=now,
            modifier_email=me.email,
            modifier_name=me.name,
            mime_type=mime,
            file_size=len(blob) if blob is not None else 0,
            blob_bytes=blob,
            doc_snapshot=copy.deepcopy(doc_s),
            sheet_snapshot=copy.deepcopy(sheet_s),
            slides_snapshot=copy.deepcopy(slides_s),
        )
        rev.file_etag = etag  # type: ignore[attr-defined]
        revs.append(rev)
    perm = st.DrivePermission(
        id=w.id_mint.drive_permission_id(w.id_mint.next_key("perm")),
        role="organizer" if sd_id else "owner",
        type="user",
        email_address=me.email,
        display_name=me.name,
    )
    rec = st.WorkspaceFile(
        id=fid,
        title=title,
        mime_type=mime,
        owner_email=me.email,
        created_time=now,
        modified_time=now,
        last_modifying_user_email=me.email,
        last_modifying_user_name=me.name,
        etag=etag,
        parent_ids=[parent_id],
        shared_drive_id=sd_id,
        description=desc,
        permissions=[perm],
        revisions=revs,
        blob_bytes=blob,
        doc_state=doc_s,
        sheet_state=sheet_s,
        slides_state=slides_s,
    )
    w.drive.files[fid] = rec
    return rec


def add_comment_reply(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_writable_file(w, args["fileId"])
    if _ROLE_RANK.get(_req_role(w, rec) or "", 0) < _ROLE_RANK["commenter"]:
        raise ToolError("Permission denied: commenter role required.")
    if not args["replyContent"].strip():
        raise ToolError("replyContent must be non-empty.")
    thread = next((t for t in rec.comment_threads if t.id == args["commentId"]), None)
    if thread is None:
        raise ToolError(f"Comment thread not found: {args['commentId']}")
    now, me = w.tick_iso(), w.self_person()
    pid = w.id_mint.drive_reply_id(w.id_mint.next_key("reply"))
    thread.replies.append(
        st.DriveCommentReply(
            id=pid,
            author_email=me.email,
            author_name=me.name,
            content=args["replyContent"],
            created_time=now,
            modified_time=now,
        )
    )
    thread.modified_time = now
    rec.etag = w.id_mint.etag(f"{rec.id}:{now}:{w.clock_seq}")
    return {
        "postId": pid,
        "authorName": me.name,
        "content": args["replyContent"],
        "modifiedTime": now,
    }


def copy_file(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    src = h.require_file(w, args["fileId"])
    if src.mime_type == MIME_FOLDER:
        raise ToolError("Folders cannot be copied.")
    if _dl_restricted(w, src, _req_role(w, src)):
        raise ToolError("Copying is restricted for your role on this file.")
    if pre_id := args.get("pregeneratedId"):
        if src.mime_type.startswith("application/vnd.google-apps."):
            raise ToolError("pregeneratedId is not supported for native Google Workspace files.")
        if pre_id in w.drive.files:
            raise ToolError(f"File ID already exists: {pre_id}")

    if args.get("parentId"):
        pid, sd_id = _resolve_parent(w, args["parentId"])
    elif src.parent_ids and src.parent_ids[0] in w.drive.shared_drives:
        pid = sd_id = src.parent_ids[0]
    elif (
        src.parent_ids
        and (orig := w.drive.files.get(src.parent_ids[0])) is not None
        and _ROLE_RANK.get(_req_role(w, orig) or "", 0) >= _ROLE_RANK["writer"]
    ):
        pid, sd_id = orig.id, orig.shared_drive_id
    else:
        pid, sd_id = w.drive.root_folder_id, None

    title = args.get("title") or f"Copy of {src.title}"
    fid = pre_id or w.id_mint.drive_file_id(w.id_mint.next_key("copy"))
    rev_id = w.id_mint.drive_revision_id(w.id_mint.next_key("rev"))
    doc_c, sheet_c, slides_c = (
        copy.deepcopy(src.doc_state),
        copy.deepcopy(src.sheet_state),
        copy.deepcopy(src.slides_state),
    )
    if doc_c is not None:
        doc_c.update({"title": title, "revisionId": rev_id})
    if sheet_c is not None and isinstance(sheet_c.get("properties"), dict):
        sheet_c["properties"]["title"] = title
    if slides_c is not None:
        slides_c.update({"title": title, "revisionId": rev_id})
    copied = _store_new_file(
        w,
        fid,
        title,
        src.mime_type,
        pid,
        sd_id,
        desc=src.description,
        blob=bytes(src.blob_bytes) if src.blob_bytes is not None else None,
        doc_s=doc_c,
        sheet_s=sheet_c,
        slides_s=slides_c,
        rev_id=rev_id,
    )
    return _ser_file(w, copied)


def create_file(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    if not args["title"].strip():
        raise ToolError("title must not be empty.")
    if "mimeType" in args and "contentMimeType" not in args:
        raise ToolError("Deprecated field 'mimeType' is disallowed; set 'contentMimeType'.")
    has_data, raw = _decode_upload(args, allow_dep=True)
    src_mime = args.get("contentMimeType")
    if has_data and not src_mime:
        raise ToolError("contentMimeType is required when content is provided.")
    src_mime = src_mime or "application/octet-stream"
    no_conv = bool(args.get("disableConversionToGoogleType", False))
    mime = _CONVERTIBLE.get(src_mime, src_mime) if (has_data and not no_conv) else src_mime

    if pre_id := args.get("pregeneratedId"):
        if mime in _NATIVE_APPS:
            raise ToolError("pregeneratedId is not supported for Google Workspace document types.")
        if has_data and not no_conv:
            raise ToolError("disableConversionToGoogleType must be true with pregeneratedId.")
        if pre_id in w.drive.files:
            raise ToolError(f"File ID already exists: {pre_id}")
    if args.get("inheritedPermissionsDisabled") and mime != MIME_FOLDER:
        raise ToolError("inheritedPermissionsDisabled is only supported for folders.")

    pid, sd_id = _resolve_parent(w, args.get("parentId"))
    key = w.id_mint.next_key("create")
    fid = pre_id or (
        w.id_mint.drive_folder_id(key) if mime == MIME_FOLDER else w.id_mint.drive_file_id(key)
    )
    doc_s, sheet_s, slides_s = h.init_native_payload(
        w, file_id=fid, title=args["title"], mime_type=mime
    )
    if mime in _NATIVE_APPS and has_data:
        _seed_native(w, fid, mime, src_mime, raw, doc_s, sheet_s, slides_s)
    created = _store_new_file(
        w,
        fid,
        args["title"],
        mime,
        pid,
        sd_id,
        blob=None if mime in (*_NATIVE_APPS, MIME_FOLDER) else raw,
        doc_s=doc_s,
        sheet_s=sheet_s,
        slides_s=slides_s,
        rev_id=(doc_s or {}).get("revisionId") or (slides_s or {}).get("revisionId"),
    )
    if mime == MIME_FOLDER and "inheritedPermissionsDisabled" in args:
        created.inherited_permissions_disabled = bool(args["inheritedPermissionsDisabled"])  # type: ignore[attr-defined]
    return _ser_file(w, created)


def download_file_content(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_file(w, args["fileId"])
    if rec.mime_type == MIME_FOLDER:
        raise ToolError("Folders cannot be downloaded.")
    if _dl_restricted(w, rec, _req_role(w, rec)):
        raise ToolError("Downloading is restricted for your role on this file.")
    rev: st.DriveRevision | None = None
    if (rid := args.get("revisionId")) is not None:
        rev = next((r for r in rec.revisions if r.id == rid), None)
        if rev is None:
            raise ToolError(f"Revision not found: {rid}")
        if not getattr(rev, "can_download", True):
            raise ToolError(f"Revision {rid} cannot be downloaded.")

    if rec.mime_type in _NATIVE_APPS:
        exp = args.get("exportMimeType") or (
            "text/csv" if rec.mime_type == MIME_SHEET else "text/plain"
        )
        doc_s = rev.doc_snapshot if (rev and rev.doc_snapshot is not None) else rec.doc_state
        sheet_s = (
            rev.sheet_snapshot if (rev and rev.sheet_snapshot is not None) else rec.sheet_state
        )
        slides_s = (
            rev.slides_snapshot if (rev and rev.slides_snapshot is not None) else rec.slides_state
        )
        if rec.mime_type == MIME_SHEET and exp == "text/csv":
            raw = _export_sheet_csv(sheet_s or {})
        else:
            txt = (
                _extract_doc_text(doc_s or {})
                if rec.mime_type == MIME_DOC
                else (
                    _extract_sheet_text(sheet_s or {})
                    if rec.mime_type == MIME_SHEET
                    else _extract_slides_text(slides_s or {})
                )
            )
            if exp == "application/pdf":
                raw = _minimal_pdf_bytes(rec.title, txt)
            elif exp == "text/html":
                raw = f"<html><body>{''.join(f'<p>{ln}</p>' for ln in txt.splitlines())}</body></html>".encode()
            else:
                raw = txt.encode("utf-8")
        eff_mime = exp
    else:
        raw = rev.blob_bytes if (rev and rev.blob_bytes is not None) else (rec.blob_bytes or b"")
        eff_mime = (rev.mime_type if rev else None) or rec.mime_type
    return {
        "id": rec.id,
        "title": rec.title,
        "mimeType": eff_mime,
        "content": base64.b64encode(raw).decode("ascii"),
    }


def get_file_metadata(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    _check_snippet_args(args)
    return _ser_file(w, h.require_file(w, args["fileId"]), args, allow_pub=True)


def get_file_permissions(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_file(w, args["fileId"])
    perms = _active_perms(w, rec)
    if not perms and rec.owner_email and not rec.shared_drive_id:
        owner = w.person_by_email(rec.owner_email)
        perms = [
            st.DrivePermission(
                id=w.id_mint.drive_permission_id(f"owner:{rec.id}"),
                role="owner",
                type="user",
                email_address=rec.owner_email,
                display_name=owner.name if owner else rec.owner_email,
            )
        ]
    return {"permissions": [_ser_perm(w, rec, p) for p in perms]}


def get_shared_drive_metadata(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    sd_id = args["sharedDriveId"]
    if sd_id not in w.drive.shared_drives:
        raise ToolError(f"Shared drive not found: {sd_id}")
    return _ser_sd(w, sd_id, w.drive.shared_drives[sd_id])


def list_file_revisions(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_file(w, args["fileId"])
    if rec.mime_type == MIME_FOLDER:
        raise ToolError("Revisions are not supported for folders.")
    ordered = sorted(rec.revisions, key=lambda r: (r.modified_time, r.id))
    return {
        "revisions": [
            _ser_rev(w, rec, r, latest=(i == len(ordered) - 1)) for i, r in enumerate(ordered)
        ]
    }


def list_recent_files(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    _check_snippet_args(args)
    order = (
        args.get("orderBy")
        if args.get("orderBy") in ("recency", "lastModified", "lastModifiedByMe")
        else "recency"
    )
    me = w.self_person().email.lower()
    items = [
        f
        for f in w.drive.files.values()
        if f.id != w.drive.root_folder_id and f.is_accessible and not _eff_trashed(w, f)
    ]

    def _key(f: st.WorkspaceFile) -> tuple[Any, ...]:
        if order == "lastModified":
            return (f.modified_time, f.id)
        if order == "lastModifiedByMe":
            mine = [r.modified_time for r in f.revisions if r.modifier_email.lower() == me]
            if f.last_modifying_user_email.lower() == me:
                mine.append(f.modified_time)
            best = max(mine) if mine else ""
            return (1 if best else 0, best, f.modified_time, f.id)
        ts = [
            t
            for t in (
                f.modified_time,
                f.created_time,
                getattr(f, "viewed_by_me_time", None),
                getattr(f, "shared_with_me_time", None),
            )
            if t
        ]
        return (max(ts) if ts else "", f.id)

    items.sort(key=_key, reverse=True)
    page, nxt = h.paginate(
        items,
        page_size=args.get("pageSize"),
        page_token=args.get("pageToken"),
        default_size=10,
        max_size=100,
    )
    return h.drop_none({"files": [_ser_file(w, f, args) for f in page], "nextPageToken": nxt})


def list_shared_drives(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    drives = sorted(
        (_ser_sd(w, sid, ent) for sid, ent in w.drive.shared_drives.items()),
        key=lambda d: (d["name"].lower(), d["id"]),
    )
    if raw_q := (args.get("query") or "").strip():
        ast = _QueryParser(_tokenize(raw_q)).parse()
        drives = [sd for sd in drives if _eval_sd_q(sd, ast)]
    page, nxt = h.paginate(
        drives,
        page_size=args.get("pageSize"),
        page_token=args.get("pageToken"),
        default_size=20,
        max_size=100,
    )
    return h.drop_none({"sharedDrives": page, "nextPageToken": nxt})


def read_file_content(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_file(w, args["fileId"])
    supported = rec.mime_type in _READABLE_MIMES or rec.mime_type.startswith(("text/", "video/"))
    content = _extract_live_text(rec) if supported else ""
    threads_out: list[dict[str, Any]] | None = None
    no_comments: bool | None = None
    if args.get("includeComments"):
        if rec.mime_type in _NATIVE_APPS:
            threads_out = []
            for t in rec.comment_threads:
                st_val = t.status.upper()
                threads_out.append(
                    {
                        "commentId": t.id,
                        "headPost": {
                            "postId": t.id,
                            "authorName": t.author_name,
                            "content": t.content,
                            "modifiedTime": t.created_time if t.replies else t.modified_time,
                        },
                        "replies": [
                            {
                                "postId": r.id,
                                "authorName": r.author_name,
                                "content": r.content,
                                "modifiedTime": r.modified_time,
                            }
                            for r in t.replies
                        ],
                        "status": st_val
                        if st_val in ("OPEN", "RESOLVED")
                        else "STATUS_UNSPECIFIED",
                    }
                )
                tag = f"[Comment {t.id}]"
                content = (
                    content.replace(t.quoted_content, f"{t.quoted_content} {tag}", 1)
                    if (t.quoted_content and t.quoted_content in content)
                    else (f"{content}\n{tag}" if content else tag)
                )
        else:
            no_comments = True
    return h.drop_none(
        {
            "title": rec.title,
            "viewUrl": _view_url(rec),
            "sharedDriveId": rec.shared_drive_id,
            "fileContent": content,
            "textFormattingNotSupported": not supported,
            "commentThreads": threads_out,
            "commentsNotSupported": no_comments,
        }
    )


def request_access(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_file(w, args["fileId"], require_accessible=False)
    role = args["role"]
    if role not in _SHARE_ROLES:
        raise ToolError(f"Unsupported role {role!r}; expected writer, commenter, or reader.")
    if rec.is_accessible and _ROLE_RANK.get(_req_role(w, rec) or "", 0) >= _ROLE_RANK[role]:
        raise ToolError(f"Requester already has sufficient access to {rec.id}.")
    w.drive.access_requests.append(
        st.AccessRequestRecord(
            file_id=rec.id,
            requester_email=w.self_person().email,
            role=role,
            requested_time=w.tick_iso(),
            message=args.get("emailMessage"),
        )
    )
    return {"fileId": rec.id, "role": role}


def resolve_comment_thread(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    op = args["operation"]
    if op == "OPERATION_UNSPECIFIED":
        raise ToolError("operation must be RESOLVE or REOPEN.")
    rec = h.require_writable_file(w, args["fileId"])
    if _ROLE_RANK.get(_req_role(w, rec) or "", 0) < _ROLE_RANK["commenter"]:
        raise ToolError("Permission denied: commenter role required.")
    thread = next((t for t in rec.comment_threads if t.id == args["commentId"]), None)
    if thread is None:
        raise ToolError(f"Comment thread not found: {args['commentId']}")
    target_status = "RESOLVED" if op == "RESOLVE" else "OPEN"
    if thread.status == target_status:
        return {}
    now = w.tick_iso()
    thread.status = target_status
    thread.modified_time = now
    rec.etag = w.id_mint.etag(f"{rec.id}:{now}:{w.clock_seq}")
    return {}


def search_files(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    _check_snippet_args(args)
    sort_field, sort_desc = None, True
    if raw_order := (args.get("orderBy") or "").strip():
        parts = raw_order.split()
        if len(parts) > 2 or parts[0] not in ("modifiedTime", "viewedByMeTime"):
            raise ToolError(f"Unsupported orderBy clause: {raw_order!r}")
        sort_field = parts[0]
        if len(parts) == 2:
            if parts[1].lower() not in ("asc", "desc"):
                raise ToolError(f"Invalid sort direction: {raw_order!r}")
            sort_desc = parts[1].lower() == "desc"
    ast, has_trashed = None, False
    if raw_q := (args.get("query") or "").strip():
        parser = _QueryParser(_tokenize(raw_q))
        ast, has_trashed = parser.parse(), parser.mentions_trashed
    matches = [
        f
        for f in w.drive.files.values()
        if f.id != w.drive.root_folder_id
        and f.is_accessible
        and (has_trashed or not _eff_trashed(w, f))
        and (ast is None or _eval_file_q(w, f, ast))
    ]
    matches.sort(
        key=(lambda f: (getattr(f, "viewed_by_me_time", None) or "", f.id))
        if sort_field == "viewedByMeTime"
        else (lambda f: (f.modified_time, f.id)),
        reverse=sort_desc,
    )
    page, nxt = h.paginate(
        matches,
        page_size=args.get("pageSize"),
        page_token=args.get("pageToken"),
        default_size=20,
        max_size=100,
    )
    return h.drop_none(
        {"files": [_ser_file(w, f, args, allow_pub=False) for f in page], "nextPageToken": nxt}
    )


def share_file(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_writable_file(w, args["fileId"])
    role = args["role"]
    if role not in _SHARE_ROLES:
        raise ToolError(f"Unsupported role {role!r}; expected writer, commenter, or reader.")
    email, chat_id, perm_id = (
        args.get("emailAddress"),
        args.get("chatSpaceId"),
        args.get("permissionId"),
    )
    if sum(bool(x) for x in (email, chat_id, perm_id)) != 1:
        raise ToolError("Exactly one of emailAddress, chatSpaceId, or permissionId is required.")
    if perm_id and perm_id != "anyoneWithLink":
        raise ToolError("permissionId must be 'anyoneWithLink'.")
    if chat_id and not chat_id.startswith("spaces/"):
        raise ToolError("chatSpaceId must have format 'spaces/{space}'.")

    caller = _req_role(w, rec)
    rank = _ROLE_RANK.get(caller or "", 0)
    if rank < _ROLE_RANK["writer"] or (
        caller == "writer" and not getattr(rec, "writers_can_share", True)
    ):
        raise ToolError("Permission denied: cannot share this file.")
    sd_rest = _sd_restrictions(w, rec.shared_drive_id)
    org = (w.account.domain or "").lower()
    if sd_rest.get("domainUsersOnly") and (perm_id or (email and org and _is_ext(org, email))):
        raise ToolError("Shared drive restricts access to domain users only.")
    if sd_rest.get("driveMembersOnly") and perm_id:
        raise ToolError("Shared drive restricts access to drive members only.")
    if (
        sd_rest.get("sharingFoldersRequiresOrganizerPermission")
        and rec.mime_type == MIME_FOLDER
        and rank < _ROLE_RANK["organizer"]
    ):
        raise ToolError("Sharing folders in this shared drive requires organizer permission.")

    exp_time = args.get("expirationTime")
    if exp_time:
        if perm_id or rec.id in w.drive.shared_drives or rec.shared_drive_id == rec.id:
            raise ToolError(
                "expirationTime is not allowed on anyoneWithLink or Shared Drive roots."
            )
        if rec.mime_type == MIME_FOLDER and role != "reader":
            raise ToolError("For folders, expirationTime is only allowed for role 'reader'.")
        now_dt = h.parse_iso_dt(w.now_iso())
        try:
            exp_dt = h.parse_iso_dt(exp_time)
        except ValueError as exc:
            raise ToolError(f"Invalid expirationTime: {exp_time!r}") from exc
        if exp_dt <= now_dt or exp_dt > now_dt + timedelta(days=366):
            raise ToolError("expirationTime must be in the future and within 1 year.")

    if perm_id:
        existing = next(
            (p for p in rec.permissions if p.id == "anyoneWithLink" or p.type == "anyone"), None
        )
    elif email:
        existing = next(
            (
                p
                for p in rec.permissions
                if p.email_address and p.email_address.lower() == email.lower()
            ),
            None,
        )
    else:
        existing = next(
            (p for p in rec.permissions if getattr(p, "chat_space_id", None) == chat_id), None
        )

    if existing is not None:
        if _ROLE_RANK[role] > _ROLE_RANK.get(existing.role, 0):
            existing.role = role
        if exp_time:
            existing.expiration_time = exp_time  # type: ignore[attr-defined]
    else:
        if perm_id:
            perm = st.DrivePermission(
                id="anyoneWithLink", role=role, type="anyone", allow_file_discovery=False
            )
        elif email:
            person = w.person_by_email(email)
            perm = st.DrivePermission(
                id=w.id_mint.drive_permission_id(w.id_mint.next_key("perm")),
                role=role,
                type="user",
                email_address=email,
                display_name=person.name if person else email,
                domain=email.rsplit("@", 1)[1] if "@" in email else None,
            )
        else:
            space = w.chat.spaces.get(chat_id or "")
            perm = st.DrivePermission(
                id=w.id_mint.drive_permission_id(w.id_mint.next_key("perm")),
                role=role,
                type="group",
                display_name=space.display_name if (space and space.display_name) else chat_id,
            )
            perm.chat_space_id = chat_id  # type: ignore[attr-defined]
        if exp_time:
            perm.expiration_time = exp_time  # type: ignore[attr-defined]
        rec.permissions.append(perm)
    h.touch_file(w, rec)
    return {"shareableLink": _view_url(rec)} if perm_id else {}


def trash_file(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_writable_file(w, args["fileId"])
    if rec.id == w.drive.root_folder_id:
        raise ToolError("Cannot trash root My Drive folder.")
    rank = _ROLE_RANK.get(_req_role(w, rec) or "", 0)
    if rank < _ROLE_RANK["owner"] and not (rec.shared_drive_id and rank >= _ROLE_RANK["writer"]):
        raise ToolError(f"Permission denied: cannot trash file {rec.id}.")
    if rec.trashed:
        return {}
    rec.trashed = True
    h.touch_file(w, rec)
    return {}


def update_file(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_file(w, args["fileId"])
    if "etag" in args and args["etag"] != rec.etag:
        raise ToolError(f"FAILED_PRECONDITION: etag mismatch for file {rec.id}.")
    if (
        rec.read_only
        and args.get("readOnly") is not False
        and not (set(args) <= {"fileId", "etag", "starred"})
    ):
        reason = f" ({rec.read_only_reason})" if rec.read_only_reason else ""
        raise ToolError(f"File {rec.id} is locked read-only{reason}.")
    if "readOnlyReason" in args and args.get("readOnly") is not True:
        raise ToolError("readOnlyReason can only be set when readOnly is true.")
    if "title" in args and not args["title"].strip():
        raise ToolError("title must not be empty.")

    new_parent: tuple[str, str | None] | None = None
    if "parentId" in args:
        if not args["parentId"].strip():
            raise ToolError("parentId must not be empty.")
        pid, sd_id = _resolve_parent(w, args["parentId"])
        dest = w.drive.files.get(pid)
        if pid == rec.id or (dest is not None and rec.id in _ancestors(w, dest)):
            raise ToolError("Cannot move a folder into itself or a descendant.")
        new_parent = (pid, sd_id)

    snapped: str | None = None
    if "folderColorRgb" in args:
        if rec.mime_type != MIME_FOLDER:
            raise ToolError("folderColorRgb only applies to folders.")
        hx = args["folderColorRgb"]
        if not _HEX_RE.match(hx):
            raise ToolError(f"Invalid folderColorRgb {hx!r}; expected #RRGGBB.")
        r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
        snapped = min(
            _PALETTE,
            key=lambda c: (
                (int(c[1:3], 16) - r) ** 2 + (int(c[3:5], 16) - g) ** 2 + (int(c[5:7], 16) - b) ** 2
            ),
        )
    if "inheritedPermissionsDisabled" in args and rec.mime_type != MIME_FOLDER:
        raise ToolError("inheritedPermissionsDisabled only applies to folders.")

    rank = _ROLE_RANK.get(_req_role(w, rec) or "", 0)
    if "downloadRestriction" in args:
        if rec.mime_type in (
            MIME_FOLDER,
            "application/vnd.google-apps.site",
            "application/vnd.google-apps.form",
        ):
            raise ToolError("downloadRestriction cannot be set on folders, Sites, or Forms.")
        if rank < _ROLE_RANK["organizer"]:
            raise ToolError("Only the owner or organizer can modify downloadRestriction.")
    if (set(args) - {"fileId", "etag", "starred"}) and rank < _ROLE_RANK["writer"]:
        raise ToolError(f"Permission denied: writer access required to update {rec.id}.")

    before_meta = (
        rec.read_only,
        rec.read_only_reason,
        rec.title,
        rec.description,
        list(rec.parent_ids),
        rec.shared_drive_id,
        rec.starred,
        getattr(rec, "writers_can_share", True),
        copy.deepcopy(getattr(rec, "download_restriction", None)),
        getattr(rec, "folder_color_rgb", None),
        getattr(rec, "inherited_permissions_disabled", False),
    )
    if "readOnly" in args:
        rec.read_only = bool(args["readOnly"])
        rec.read_only_reason = args.get("readOnlyReason") if rec.read_only else None
    if "title" in args:
        rec.title = args["title"]
        if rec.doc_state is not None:
            rec.doc_state["title"] = rec.title
        if rec.sheet_state is not None and isinstance(rec.sheet_state.get("properties"), dict):
            rec.sheet_state["properties"]["title"] = rec.title
        if rec.slides_state is not None:
            rec.slides_state["title"] = rec.title
    if "description" in args:
        rec.description = args["description"]
    if new_parent is not None:
        rec.parent_ids, rec.shared_drive_id = [new_parent[0]], new_parent[1]
    if "starred" in args:
        rec.starred = bool(args["starred"])
    if "writersCanShare" in args:
        rec.writers_can_share = bool(args["writersCanShare"])  # type: ignore[attr-defined]
    if "downloadRestriction" in args:
        dr = dict(args["downloadRestriction"])
        if dr.get("restrictedWriter"):
            dr["restrictedReader"] = True
        rec.download_restriction = h.drop_none(dr)  # type: ignore[attr-defined]
    if snapped is not None:
        rec.folder_color_rgb = snapped  # type: ignore[attr-defined]
    if "inheritedPermissionsDisabled" in args:
        rec.inherited_permissions_disabled = bool(args["inheritedPermissionsDisabled"])  # type: ignore[attr-defined]
    after_meta = (
        rec.read_only,
        rec.read_only_reason,
        rec.title,
        rec.description,
        list(rec.parent_ids),
        rec.shared_drive_id,
        rec.starred,
        getattr(rec, "writers_can_share", True),
        getattr(rec, "download_restriction", None),
        getattr(rec, "folder_color_rgb", None),
        getattr(rec, "inherited_permissions_disabled", False),
    )
    if after_meta != before_meta:
        h.touch_file(w, rec)
    return _ser_file(w, rec)


def upload_file_revision(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = h.require_world(world)
    rec = h.require_writable_file(w, args["fileId"])
    if rec.mime_type.startswith("application/vnd.google-apps."):
        raise ToolError(
            "upload_file_revision only supports blob files, not Google Workspace native files."
        )
    if _ROLE_RANK.get(_req_role(w, rec) or "", 0) < _ROLE_RANK["writer"]:
        raise ToolError("Permission denied: writer access required.")
    if "etag" in args and args["etag"] != rec.etag:
        raise ToolError(f"FAILED_PRECONDITION: etag mismatch for file {rec.id}.")
    mime = args.get("contentMimeType")
    if not mime:
        raise ToolError("contentMimeType is required.")
    has_data, raw = _decode_upload(args, allow_dep=False)
    if not has_data:
        raise ToolError("Exactly one of textContent or base64Content must be provided.")
    now, me = h.touch_file(w, rec), w.self_person()
    rec.blob_bytes, rec.mime_type = raw, mime
    rev = st.DriveRevision(
        id=w.id_mint.drive_revision_id(w.id_mint.next_key("rev")),
        modified_time=now,
        modifier_email=me.email,
        modifier_name=me.name,
        mime_type=mime,
        file_size=len(raw),
        blob_bytes=raw,
    )
    rev.file_etag = rec.etag  # type: ignore[attr-defined]
    rec.revisions.append(rev)
    return _ser_rev(w, rec, rev, latest=True)


HANDLERS: dict[str, Handler] = {
    "add_comment_reply": add_comment_reply,
    "copy_file": copy_file,
    "create_file": create_file,
    "download_file_content": download_file_content,
    "get_file_metadata": get_file_metadata,
    "get_file_permissions": get_file_permissions,
    "get_shared_drive_metadata": get_shared_drive_metadata,
    "list_file_revisions": list_file_revisions,
    "list_recent_files": list_recent_files,
    "list_shared_drives": list_shared_drives,
    "read_file_content": read_file_content,
    "request_access": request_access,
    "resolve_comment_thread": resolve_comment_thread,
    "search_files": search_files,
    "share_file": share_file,
    "trash_file": trash_file,
    "update_file": update_file,
    "upload_file_revision": upload_file_revision,
}
