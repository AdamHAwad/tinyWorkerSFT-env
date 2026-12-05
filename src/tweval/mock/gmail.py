"""Mock MCP handlers for the official Google Gmail MCP server (30 tools)."""

from __future__ import annotations

import base64
import html
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Any

from tweval.mock._helpers import drop_none, format_iso_utc, paginate, parse_iso_dt, require_world
from tweval.mock.core import Handler, ToolError
from tweval.state import (
    DEFAULT_GMAIL_SYSTEM_LABELS,
    GmailAttachment,
    GmailDraft,
    GmailFilter,
    GmailLabel,
    GmailMessage,
    WorkspaceState,
)

_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
_MAX_PAGE_SIZE = 50
_DEFAULT_PAGE_SIZE = 20

_CATEGORY_ALIASES = {
    "primary": "CATEGORY_PERSONAL",
    "personal": "CATEGORY_PERSONAL",
    "social": "CATEGORY_SOCIAL",
    "promotions": "CATEGORY_PROMOTIONS",
    "updates": "CATEGORY_UPDATES",
    "forums": "CATEGORY_FORUMS",
    "reservations": "CATEGORY_RESERVATIONS",
    "purchases": "CATEGORY_PURCHASES",
}
_CATEGORY_LABELS = frozenset(_CATEGORY_ALIASES.values()) - {
    "CATEGORY_RESERVATIONS",
    "CATEGORY_PURCHASES",
}
_READONLY_LABELS = frozenset({"DRAFT", "SENT", "CHAT"})
_SENSITIVE_LABELS = frozenset({"TRASH", "SPAM"})
_SYSTEM_ORDER = {lid: i for i, (lid, _) in enumerate(DEFAULT_GMAIL_SYSTEM_LABELS)}

_COLOR_PRESETS: dict[str, tuple[str, str]] = {
    "LABEL_COLOR_PRESET_BLACK": ("#000000", "#ffffff"),
    "LABEL_COLOR_PRESET_DARK_GRAY": ("#434343", "#ffffff"),
    "LABEL_COLOR_PRESET_GRAY": ("#666666", "#ffffff"),
    "LABEL_COLOR_PRESET_LIGHT_GRAY": ("#cccccc", "#000000"),
    "LABEL_COLOR_PRESET_WHITE": ("#ffffff", "#000000"),
    "LABEL_COLOR_PRESET_RED": ("#fb4c2f", "#ffffff"),
    "LABEL_COLOR_PRESET_ORANGE": ("#ffad47", "#000000"),
    "LABEL_COLOR_PRESET_YELLOW": ("#fad165", "#000000"),
    "LABEL_COLOR_PRESET_GREEN": ("#16a765", "#ffffff"),
    "LABEL_COLOR_PRESET_MINT": ("#43d692", "#000000"),
    "LABEL_COLOR_PRESET_TEAL": ("#2da2bb", "#ffffff"),
    "LABEL_COLOR_PRESET_BLUE": ("#4a86e8", "#ffffff"),
    "LABEL_COLOR_PRESET_PURPLE": ("#a479e2", "#ffffff"),
    "LABEL_COLOR_PRESET_PINK": ("#f691b2", "#000000"),
    "LABEL_COLOR_PRESET_DARK_RED": ("#822111", "#ffffff"),
    "LABEL_COLOR_PRESET_DARK_ORANGE": ("#a46a21", "#ffffff"),
    "LABEL_COLOR_PRESET_DARK_GREEN": ("#076239", "#ffffff"),
    "LABEL_COLOR_PRESET_DARK_BLUE": ("#1c4587", "#ffffff"),
    "LABEL_COLOR_PRESET_DARK_PURPLE": ("#41236d", "#ffffff"),
    "LABEL_COLOR_PRESET_DARK_PINK": ("#83334c", "#ffffff"),
    "LABEL_COLOR_PRESET_BROWN": ("#7a4706", "#ffffff"),
}
_HEX_TO_PRESET = {v: k for k, v in _COLOR_PRESETS.items()}

_EMAIL_RE = re.compile(r"^[^\s@<>\"',;:]+@[^\s@<>\"',;:]+\.[^\s@<>\"',;:]+$")
_HTML_BREAK_RE = re.compile(r"(?i)</?(?:br|p|div|li|tr|h[1-6])\b[^>]*>")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CID_IMG_RE = re.compile(r"(?i)<img\b[^>]*\bsrc\s*=\s*[\"']cid:")
_WORD_RE = re.compile(r"[a-z0-9]+")
_DATE_YMD_RE = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$")
_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmg]?)$", re.IGNORECASE)
_DUR_RE = re.compile(r"^(\d+)([hdwmy])$", re.IGNORECASE)
_TOK_RE = re.compile(r'\s+|([(){}])|-(?=\S)|"((?:\\.|[^"\\])*)"|([^\s(){}"]+)')

_IN_MAP = {
    "inbox": "INBOX",
    "sent": "SENT",
    "trash": "TRASH",
    "spam": "SPAM",
    "draft": "DRAFT",
    "drafts": "DRAFT",
    "snoozed": "SNOOZED",
}
_IS_MAP = {
    "unread": "UNREAD",
    "starred": "STARRED",
    "important": "IMPORTANT",
    "muted": "MUTED",
    "sent": "SENT",
    "draft": "DRAFT",
    "snoozed": "SNOOZED",
    "spam": "SPAM",
}
_HAS_CONTENT_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "drive": (("drive.google.com", "docs.google.com"), ()),
    "document": (("docs.google.com/document",), (".doc", ".docx", ".pdf", ".odt")),
    "spreadsheet": (("docs.google.com/spreadsheets",), (".xls", ".xlsx", ".csv")),
    "presentation": (("docs.google.com/presentation",), (".ppt", ".pptx")),
    "youtube": (("youtube.com", "youtu.be"), ()),
}
_ADDR_OPS = ("from", "to", "cc", "bcc")
_DATE_OPS = ("after", "newer", "before", "older")
_REL_DATE_OPS = ("older_than", "newer_than")
_SIZE_OPS = ("size", "larger", "smaller")
_KNOWN_OPS = frozenset(
    (
        *_ADDR_OPS,
        *_DATE_OPS,
        *_REL_DATE_OPS,
        *_SIZE_OPS,
        "deliveredto",
        "list",
        "subject",
        "filename",
        "rfc822msgid",
        "label",
        "in",
        "is",
        "has",
        "category",
    )
)


# --- Core Helpers ---


def _bump_history(w: WorkspaceState) -> str:
    w.gmail.history_id += 1
    return str(w.gmail.history_id)


def _msg_dt(msg: GmailMessage) -> datetime:
    if msg.internal_date_ms:
        return datetime.fromtimestamp(msg.internal_date_ms / 1000.0, tz=UTC)
    return parse_iso_dt(msg.date).astimezone(UTC)


def _fmt_date(msg: GmailMessage) -> str:
    if msg.date:
        try:
            return format_iso_utc(parse_iso_dt(msg.date))
        except ValueError:
            pass
    return format_iso_utc(_msg_dt(msg))


def _split_addr(raw: str) -> tuple[str, str | None]:
    name, addr = parseaddr(raw)
    return (addr.strip(), name.strip() or None) if addr else (raw.strip(), None)


def _plain_emails(values: Sequence[str] | None, field: str) -> list[str]:
    out = [raw.strip() for raw in (values or ())]
    for addr in out:
        if not _EMAIL_RE.match(addr):
            raise ToolError(f"INVALID_ARGUMENT: {field} requires plain emails, got {addr!r}.")
    return out


def _rcpts(args: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    return (
        _plain_emails(args.get("to"), "to"),
        _plain_emails(args.get("cc"), "cc"),
        _plain_emails(args.get("bcc"), "bcc"),
    )


def _html_to_text(raw_html: str) -> str:
    text = html.unescape(_HTML_TAG_RE.sub("", _HTML_BREAK_RE.sub("\n", raw_html)))
    return "\n".join(s for line in text.splitlines() if (s := " ".join(line.split())))


def _snippet(body_text: str, body_html: str | None) -> str:
    return " ".join((body_text or (_html_to_text(body_html) if body_html else "")).split())[:120]


def _est_size(msg: GmailMessage) -> int:
    s = (msg.sender, *msg.to, *msg.cc, *msg.bcc, msg.subject, msg.body_text, msg.body_html or "")
    return sum(len(x.encode("utf-8")) for x in s) + 256 + sum(a.size for a in msg.attachments)


def _gmail_paginate(items: list[Any], args: dict[str, Any]) -> tuple[list[Any], str | None]:
    size = args.get("pageSize")
    if size is not None and (size <= 0 or size > _MAX_PAGE_SIZE):
        raise ToolError(f"INVALID_ARGUMENT: pageSize must be 1..{_MAX_PAGE_SIZE}, got {size}.")
    return paginate(
        items,
        page_size=size,
        page_token=args.get("pageToken"),
        default_size=_DEFAULT_PAGE_SIZE,
        max_size=_MAX_PAGE_SIZE,
    )


def _is_draft(w: WorkspaceState, msg: GmailMessage) -> bool:
    return "DRAFT" in msg.label_ids or any(d.message.id == msg.id for d in w.gmail.drafts.values())


def _require_msg(w: WorkspaceState, msg_id: str, *, allow_draft: bool = False) -> GmailMessage:
    if not allow_draft and any(d.message.id == msg_id for d in w.gmail.drafts.values()):
        raise ToolError("INVALID_ARGUMENT: Draft messages are not supported by this tool.")
    if (msg := w.gmail.messages.get(msg_id)) is not None:
        if not allow_draft and _is_draft(w, msg):
            raise ToolError("INVALID_ARGUMENT: Draft messages are not supported by this tool.")
        return msg
    if allow_draft:
        for draft in w.gmail.drafts.values():
            if draft.message.id == msg_id:
                return draft.message
    raise ToolError(f"Message not found: {msg_id}")


def _parse_atts(
    w: WorkspaceState, raw_items: Sequence[dict[str, Any]] | None, *, existing_bytes: int = 0
) -> list[GmailAttachment]:
    out: list[GmailAttachment] = []
    total = existing_bytes
    for item in raw_items or ():
        content = (item.get("content") or "").strip()
        try:
            decoded = base64.b64decode(re.sub(r"\s+", "", content), validate=True)
        except Exception as exc:
            raise ToolError("INVALID_ARGUMENT: Attachment content must be valid base64.") from exc
        total += len(decoded)
        if total > _MAX_ATTACHMENT_BYTES:
            raise ToolError("INVALID_ARGUMENT: Combined attachment size exceeds 25MB limit.")
        out.append(
            GmailAttachment(
                attachment_id=w.id_mint.gmail_attachment_id(w.id_mint.next_key("att")),
                filename=item.get("filename") or "",
                mime_type=item.get("mimeType") or "application/octet-stream",
                size=len(decoded),
                data_b64=content,
            )
        )
    return out


def _apply_sig(
    w: WorkspaceState, text: str, html_body: str | None, inc: bool
) -> tuple[str, str | None]:
    if not inc:
        return text, html_body
    sig = str(w.gmail.vacation.get("signature") or w.account.name)
    if text or html_body is None:
        sep = "\n\n" if text else ""
        text = f"{text}{sep}-- \n{sig}"
    if html_body is not None:
        html_body = f'{html_body}<br><div class="gmail_signature">-- <br>{html.escape(sig)}</div>'
    return text, html_body


def _stamp_msg(w: WorkspaceState, msg: GmailMessage) -> None:
    dt = parse_iso_dt(w.tick_iso())
    msg.date = format_iso_utc(dt)
    msg.internal_date_ms = int(dt.timestamp() * 1000)
    msg.snippet = _snippet(msg.body_text, msg.body_html)
    msg.history_id = _bump_history(w)


def _build_msg(
    w: WorkspaceState,
    thread_id: str,
    rcpts: tuple[list[str], list[str], list[str]],
    subject: str,
    body_text: str,
    body_html: str | None,
    *,
    label_ids: Sequence[str] = ("SENT",),
    attachments: Sequence[GmailAttachment] = (),
    reply_orig: GmailMessage | None = None,
) -> GmailMessage:
    mid = w.id_mint.gmail_message_id(w.id_mint.next_key("msg"))
    ref = (reply_orig.message_id_header or reply_orig.id) if reply_orig else None
    to, cc, bcc = rcpts
    msg = GmailMessage(
        id=mid,
        thread_id=thread_id,
        sender=w.account.email,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=subject,
        date="",
        internal_date_ms=0,
        body_text=body_text,
        body_html=body_html,
        label_ids=list(label_ids),
        attachments=list(attachments),
        message_id_header=f"<{mid}@mail.gmail.com>",
        in_reply_to=ref,
        references=[*reply_orig.references, ref] if (reply_orig and ref) else [],
    )
    _stamp_msg(w, msg)
    return msg


def _render_raw_mime(msg: GmailMessage) -> str:
    if msg.attachments:
        raise ToolError("INVALID_ARGUMENT: RAW format is not supported for items with attachments.")
    if msg.body_html and _CID_IMG_RE.search(msg.body_html):
        raise ToolError("INVALID_ARGUMENT: RAW format is not supported for inline images.")
    if "BEGIN:VCALENDAR" in f"{msg.body_text}\n{msg.body_html or ''}" or "text/calendar" in (
        msg.body_html or ""
    ):
        raise ToolError("INVALID_ARGUMENT: RAW format is not supported for calendar invites.")
    hdrs = [
        f"From: {msg.sender}",
        f"To: {', '.join(msg.to)}" if msg.to else "",
        f"Cc: {', '.join(msg.cc)}" if msg.cc else "",
        f"Bcc: {', '.join(msg.bcc)}" if msg.bcc else "",
        f"Date: {_fmt_date(msg)}",
        f"Subject: {msg.subject}",
        f"Message-ID: {msg.message_id_header or f'<{msg.id}@mail.gmail.com>'}",
        "MIME-Version: 1.0",
    ]
    head = "\r\n".join(h for h in hdrs if h)
    if msg.body_text and msg.body_html:
        b = f"bnd_{msg.id[:12]}"
        return (
            f'{head}\r\nContent-Type: multipart/alternative; boundary="{b}"\r\n\r\n'
            f"--{b}\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{msg.body_text}\r\n"
            f"--{b}\r\nContent-Type: text/html; charset=utf-8\r\n\r\n{msg.body_html}\r\n--{b}--\r\n"
        )
    ctype, body = ("text/html", msg.body_html) if msg.body_html else ("text/plain", msg.body_text)
    return f"{head}\r\nContent-Type: {ctype}; charset=utf-8\r\n\r\n{body}"


def _norm_label(name: str) -> str:
    return re.sub(r"[\s/]+", "-", name.strip().lower())


# --- Recursive-Descent Gmail Query Parser & Evaluator ---


def _tokenize_query(query: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    for m in _TOK_RE.finditer(query):
        punct, quoted, word = m.group(1), m.group(2), m.group(3)
        if punct:
            tokens.append((punct, punct))
        elif quoted is not None:
            tokens.append(("QUOTE", re.sub(r"\\(.)", r"\1", quoted)))
        elif word is not None:
            if ":" in word and (head := word.split(":", 1)[0].lower()) in _KNOWN_OPS:
                tokens.append(("OP", head))
                rest = word.split(":", 1)[1]
                if rest.startswith("-"):
                    tokens.append(("-", "-"))
                    rest = rest[1:]
                if rest:
                    tokens.append(("WORD", rest))
            else:
                tokens.append((word if word in ("OR", "AND", "AROUND") else "WORD", word))
        elif m.group(0) == "-":
            tokens.append(("-", "-"))
    return tokens


def _parse_query(query: str | None) -> Any:
    if not query or not query.strip():
        return None
    toks = _tokenize_query(query)
    pos = 0

    def peek() -> tuple[str, str] | None:
        return toks[pos] if pos < len(toks) else None

    def pop() -> tuple[str, str]:
        nonlocal pos
        tok = toks[pos]
        pos += 1
        return tok

    def p_or(op: str | None) -> Any:
        if (left := p_and(op)) is None:
            return None
        items = [left]
        while (t := peek()) is not None and t[0] == "OR":
            pop()
            if (right := p_and(op)) is not None:
                items.append(right)
        return items[0] if len(items) == 1 else ("or", tuple(items))

    def p_and(op: str | None) -> Any:
        items = []
        while (t := peek()) is not None and t[0] not in (")", "}", "OR"):
            if t[0] == "AND":
                pop()
            elif (item := p_unary(op)) is not None:
                items.append(item)
            else:
                break
        return None if not items else (items[0] if len(items) == 1 else ("and", tuple(items)))

    def p_unary(op: str | None) -> Any:
        t = peek()
        if t is None or t[0] in (")", "}", "OR", "AND"):
            return None
        if t[0] == "-":
            pop()
            child = p_unary(op)
            return ("not", child) if child is not None else None
        return p_primary(op)

    def p_primary(op: str | None) -> Any:
        if (t := peek()) is None:
            return None
        kind, val = t
        if kind in ("(", "{"):
            close = ")" if kind == "(" else "}"
            pop()
            if kind == "(":
                inner = p_or(op)
            else:
                items = []
                while (n := peek()) is not None and n[0] != "}":
                    if n[0] in ("OR", "AND"):
                        pop()
                    elif (item := p_unary(op)) is not None:
                        items.append(item)
                    else:
                        pop()
                inner = (
                    None if not items else (items[0] if len(items) == 1 else ("or", tuple(items)))
                )
            if (n := peek()) is not None and n[0] == close:
                pop()
            return inner
        if kind == "OP":
            pop()
            n = peek()
            if n is None or n[0] in (")", "}", "OR", "AND"):
                return ("text", f"{val}:", "word")
            if n[0] in ("(", "{"):
                return p_primary(val)
            if n[0] == "-":
                pop()
                sub = p_primary(val)
                return ("not", sub) if sub is not None else None
            return ("op", val, pop()[1])
        pop()
        if op is not None:
            return ("op", op, val)
        if (
            (n := peek()) is not None
            and n[0] == "AROUND"
            and pos + 2 < len(toks)
            and toks[pos + 1][1].isdigit()
            and toks[pos + 2][0] in ("WORD", "QUOTE")
        ):
            pop()
            return ("around", val, int(pop()[1]), pop()[1])
        if kind == "QUOTE":
            return ("text", val, "phrase")
        if val.startswith("+") and len(val) > 1:
            return ("text", val[1:], "exact")
        return ("text", val, "word")

    nodes = []
    while peek() is not None:
        if (node := p_or(None)) is not None:
            nodes.append(node)
        else:
            pop()
    return None if not nodes else (nodes[0] if len(nodes) == 1 else ("and", tuple(nodes)))


def _query_scope_flags(node: Any, *, negated: bool = False) -> tuple[bool, bool]:
    if node is None:
        return False, False
    tag = node[0]
    if tag == "not":
        return _query_scope_flags(node[1], negated=not negated)
    if tag in ("and", "or"):
        pairs = [_query_scope_flags(c, negated=negated) for c in node[1]]
        return any(a for a, _ in pairs), any(b for _, b in pairs)
    if tag == "op" and not negated and node[1] in ("in", "label", "is"):
        v = _norm_label(node[2])
        if v == "spam":
            return False, True
        if node[1] in ("in", "label") and (v == "trash" or (node[1] == "in" and v == "anywhere")):
            return True, False
    return False, False


def _addr_hay(w: WorkspaceState, raw_addrs: Sequence[str]) -> str:
    parts: list[str] = []
    for raw in raw_addrs:
        addr, disp = _split_addr(raw)
        parts.append(addr)
        if disp:
            parts.append(disp)
        if (p := w.person_by_email(addr)) is not None and p.name:
            parts.append(p.name)
    return " ".join(parts).lower()


def _parse_qdate(value: str) -> datetime | None:
    text = value.strip()
    if text.isdigit():
        return datetime.fromtimestamp(int(text), tz=UTC)
    if m := _DATE_YMD_RE.match(text):
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=UTC)
        except ValueError:
            return None
    try:
        return parse_iso_dt(text.replace("/", "-"), default_tz="UTC").astimezone(UTC)
    except ValueError:
        return None


def _eval_op(op: str, value: str, msg: GmailMessage, w: WorkspaceState) -> bool:
    v, labels = value.strip().lower(), set(msg.label_ids)
    if op in ("from", "to", "cc", "bcc"):
        return v in _addr_hay(w, (msg.sender,) if op == "from" else getattr(msg, op))
    if op == "deliveredto":
        hay = _addr_hay(w, (*msg.to, *msg.cc, *msg.bcc))
        return v in (hay if "SENT" in labels else f"{hay} {w.account.email.lower()}")
    if op == "list":
        hay = f"{_addr_hay(w, (msg.sender, *msg.to, *msg.cc))} {' '.join(msg.references)}"
        return v in hay.lower()
    if op == "subject":
        return v in msg.subject.lower()
    if op == "filename":
        return any(v in a.filename.lower() or v in a.mime_type.lower() for a in msg.attachments)
    if op == "rfc822msgid":
        hdr = msg.message_id_header.strip("<>").lower()
        return bool(hdr) and v.strip("<>") in hdr
    if op == "label":
        want = _norm_label(value)
        return any(
            (lb := w.gmail.labels.get(lid)) is not None and _norm_label(lb.name) == want
            for lid in labels
        )
    if op == "in":
        if v == "anywhere":
            return True
        if v == "archive":
            return not (labels & {"INBOX", "TRASH", "SPAM", "DRAFT", "SENT"})
        return (_IN_MAP[v] in labels) if v in _IN_MAP else _eval_op("label", value, msg, w)
    if op == "category":
        cat = _CATEGORY_ALIASES.get(v, f"CATEGORY_{v.upper()}")
        return cat in labels or (
            cat == "CATEGORY_PERSONAL" and "INBOX" in labels and not (labels & _CATEGORY_LABELS)
        )
    if op == "is":
        return ("UNREAD" not in labels) if v == "read" else (_IS_MAP.get(v) in labels)
    if op == "has":
        if v == "attachment":
            return bool(msg.attachments)
        if v in ("userlabels", "nouserlabels"):
            has_u = any((lb := w.gmail.labels.get(lid)) and lb.type == "USER" for lid in labels)
            return has_u if v == "userlabels" else not has_u
        if v in _HAS_CONTENT_RULES:
            urls, exts = _HAS_CONTENT_RULES[v]
            body = f"{msg.body_text}\n{msg.body_html or ''}".lower()
            if any(u in body for u in urls):
                return True
            if v == "drive" and any(a.drive_file_id for a in msg.attachments):
                return True
            return any(
                a.filename.lower().endswith(exts)
                or (v == "document" and any(k in a.mime_type.lower() for k in ("document", "pdf")))
                for a in msg.attachments
            )
        return "STARRED" in labels if v.endswith("-star") else False
    if op in ("after", "newer", "before", "older"):
        b = _parse_qdate(value)
        return b is not None and (
            _msg_dt(msg) >= b if op in ("after", "newer") else _msg_dt(msg) < b
        )
    if op in ("older_than", "newer_than") and (m := _DUR_RE.match(v)):
        hrs = int(m.group(1)) * {"h": 1, "d": 24, "w": 168, "m": 720, "y": 8760}[m.group(2)]
        cut = parse_iso_dt(w.account.now_iso).astimezone(UTC) - timedelta(hours=hrs)
        return _msg_dt(msg) < cut if op == "older_than" else _msg_dt(msg) >= cut
    if op in ("size", "larger", "smaller") and (m := _SIZE_RE.match(v)):
        lim = int(float(m.group(1)) * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[m.group(2)])
        sz = _est_size(msg)
        return sz < lim if op == "smaller" else sz >= lim
    return False


def _eval_query(node: Any, msg: GmailMessage, w: WorkspaceState) -> bool:
    if node is None:
        return True
    tag = node[0]
    if tag == "and":
        return all(_eval_query(c, msg, w) for c in node[1])
    if tag == "or":
        return any(_eval_query(c, msg, w) for c in node[1])
    if tag == "not":
        return not _eval_query(node[1], msg, w)
    if tag == "op":
        return _eval_op(node[1], node[2], msg, w)
    hay = "\n".join(
        (
            msg.subject,
            msg.body_text,
            _html_to_text(msg.body_html) if msg.body_html else "",
            _addr_hay(w, (msg.sender, *msg.to, *msg.cc, *msg.bcc)),
            *(a.filename for a in msg.attachments),
        )
    ).lower()
    if tag == "around":
        words = _WORD_RE.findall(hay)
        pl = [i for i, tok in enumerate(words) if tok == node[1].lower()]
        pr = [i for i, tok in enumerate(words) if tok == node[3].lower()]
        return any(abs(a - b) <= node[2] + 1 for a in pl for b in pr)
    needle, mode = node[1].lower(), node[2]
    if mode == "exact":
        return re.search(rf"\b{re.escape(needle)}\b", hay) is not None
    if mode == "phrase" or "-" not in needle:
        return needle in hay
    pieces = [p for p in needle.split("-") if p]
    return needle in hay or (bool(pieces) and all(p in hay for p in pieces))


# --- Serializers ---


def _serialize_email(
    w: WorkspaceState,
    msg: GmailMessage,
    *,
    fmt: str = "PLAIN_TEXT",
    draft_id: str | None = None,
    original_message_id: str | None = None,
) -> dict[str, Any]:
    eff = "PLAIN_TEXT" if fmt == "MESSAGE_FORMAT_UNSPECIFIED" else fmt
    is_draft = draft_id is not None
    url = (
        f"https://mail.google.com/mail/u/0/#drafts?compose={msg.id}"
        if is_draft
        else f"https://mail.google.com/mail/u/0/#all/{msg.id}"
    )
    out: dict[str, Any] = {
        "id": draft_id if is_draft else msg.id,
        "threadId": msg.thread_id,
        "labelIds": list(msg.label_ids),
        "viewUrl": url,
    }
    if is_draft:
        out["messageId"] = msg.id
    else:
        out["historyId"] = str(msg.history_id)
        out["internalDate"] = str(msg.internal_date_ms)
        out["sizeEstimate"] = _est_size(msg)
    if eff == "RAW":
        out["raw"] = _render_raw_mime(msg)
        return out
    out["sender"] = _split_addr(msg.sender)[0]
    out["date"] = _fmt_date(msg)
    if not is_draft:
        seen: set[str] = set()
        names = []
        for raw in (msg.sender, *msg.to, *msg.cc, *msg.bcc):
            addr, disp = _split_addr(raw)
            if not (key := addr.lower()) or key in seen:
                continue
            if not disp and (p := w.person_by_email(addr)) is not None and p.name:
                disp = p.name
            if disp:
                seen.add(key)
                names.append({"displayName": disp, "emailAddress": addr})
        if names:
            out["addressDisplayNames"] = names
        if original_message_id:
            out["originalMessageId"] = original_message_id
    for k, raw_l in (
        ("toRecipients", msg.to),
        ("ccRecipients", msg.cc),
        ("bccRecipients", msg.bcc),
    ):
        if addrs := [_split_addr(a)[0] for a in raw_l]:
            out[k] = addrs
    if eff == "METADATA_ONLY":
        return out
    out["subject"] = msg.subject
    out["snippet"] = msg.snippet or _snippet(msg.body_text, msg.body_html)
    if eff == "MINIMAL":
        return out
    if eff == "PLAIN_TEXT":
        if plain := (msg.body_text or (_html_to_text(msg.body_html) if msg.body_html else "")):
            out["plaintextBody"] = plain
    elif eff == "FULL_CONTENT":
        if msg.body_text:
            out["plaintextBody"] = msg.body_text
        if msg.body_html:
            out["htmlBody"] = msg.body_html
    if not is_draft and msg.attachments:
        out["attachmentIds"] = [a.attachment_id for a in msg.attachments]
        out["attachments"] = [
            {
                "id": a.attachment_id,
                "filename": a.filename,
                "mimeType": a.mime_type,
                "partId": str(i + 1),
            }
            for i, a in enumerate(msg.attachments)
        ]
    return out


def _serialize_label(label: GmailLabel, all_msgs: list[GmailMessage]) -> dict[str, Any]:
    matched = [m for m in all_msgs if label.id in m.label_ids]
    unread = [m for m in matched if "UNREAD" in m.label_ids]
    out: dict[str, Any] = {
        "labelId": label.id,
        "name": label.name,
        "labelType": label.type,
        "labelListVisibility": label.label_list_visibility,
        "messageListVisibility": label.message_list_visibility,
        "messagesTotal": len(matched),
        "messagesUnread": len(unread),
        "threadsTotal": len({m.thread_id for m in matched}),
        "threadsUnread": len({m.thread_id for m in unread}),
        "colorPreset": "LABEL_COLOR_PRESET_UNSPECIFIED",
    }
    if label.color_bg or label.color_text:
        pair = ((label.color_bg or "").lower(), (label.color_text or "").lower())
        out["colorPreset"] = _HEX_TO_PRESET.get(pair, "LABEL_COLOR_PRESET_UNSPECIFIED")
        out["color"] = drop_none({"backgroundColor": label.color_bg, "textColor": label.color_text})
    return out


def _all_msgs_for_counts(w: WorkspaceState) -> list[GmailMessage]:
    seen = set(w.gmail.messages)
    extra = [d.message for d in w.gmail.drafts.values() if d.message.id not in seen]
    return [*w.gmail.messages.values(), *extra]


# --- Group A: Drafts (4 tools) ---


def create_draft(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    to, cc, bcc = _rcpts(args)
    atts = _parse_atts(w, args.get("attachments"))
    subj, text, html_body = (
        args.get("subject") or "",
        args.get("body") or "",
        args.get("htmlBody") or None,
    )
    orig: GmailMessage | None = None
    if rid := args.get("replyToMessageId"):
        orig = _require_msg(w, rid)
        tid = orig.thread_id
        if not subj:
            subj = orig.subject if orig.subject.lower().startswith("re:") else f"Re: {orig.subject}"
        if not to:
            os = _split_addr(orig.sender)[0]
            to = (
                [os]
                if os.lower() != w.account.email.lower()
                else [_split_addr(a)[0] for a in orig.to]
            )
        if text:
            op = orig.body_text or (_html_to_text(orig.body_html) if orig.body_html else "")
            quoted = "\n".join(f"> {line}" for line in op.splitlines())
            text = f"{text}\n\nOn {_fmt_date(orig)}, {orig.sender} wrote:\n{quoted}"
        if html_body is not None:
            oh = orig.body_html or html.escape(orig.body_text)
            html_body = f"{html_body}<br><br><blockquote>{oh}</blockquote>"
    else:
        tid = w.id_mint.gmail_thread_id(w.id_mint.next_key("thread"))
    text, html_body = _apply_sig(w, text, html_body, bool(args.get("includeSignature")))
    msg = _build_msg(
        w,
        tid,
        (to, cc, bcc),
        subj,
        text,
        html_body,
        label_ids=("DRAFT",),
        attachments=atts,
        reply_orig=orig,
    )
    did = w.id_mint.gmail_draft_id(w.id_mint.next_key("draft"))
    w.gmail.drafts[did] = GmailDraft(id=did, message=msg)
    return _serialize_email(w, msg, fmt="FULL_CONTENT", draft_id=did)


def update_draft(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    if (draft := w.gmail.drafts.get(args["draftId"])) is None:
        raise ToolError(f"Draft not found: {args['draftId']}")
    msg = draft.message
    before = (
        list(msg.to),
        list(msg.cc),
        list(msg.bcc),
        msg.subject,
        msg.body_text,
        msg.body_html,
        [(a.filename, a.mime_type, a.size, a.data_b64, a.drive_file_id) for a in msg.attachments],
    )
    for field in ("to", "cc", "bcc"):
        if args.get(field):
            setattr(msg, field, _plain_emails(args[field], field))
    if args.get("subject"):
        msg.subject = args["subject"]
    hb, hh = bool(args.get("body")), bool(args.get("htmlBody"))
    if hb and hh:
        msg.body_text, msg.body_html = args["body"], args["htmlBody"]
    elif hb:
        msg.body_text, msg.body_html = args["body"], None
    elif hh:
        msg.body_text, msg.body_html = "", args["htmlBody"]
    kept_lines: list[str] = []
    html_no_quote = re.sub(r"(?is)<blockquote\b[^>]*>.*?</blockquote>", "", msg.body_html or "")
    for raw in (msg.body_text, html_no_quote):
        for line in raw.splitlines():
            s = line.strip()
            if s.startswith((">", "---------- Forwarded message")) or re.match(
                r"^On .+ wrote:$", s
            ):
                break
            kept_lines.append(line)
    unquoted = "\n".join(kept_lines)
    kept_drive = [a for a in msg.attachments if a.drive_file_id and a.drive_file_id in unquoted]
    msg.attachments = kept_drive + _parse_atts(w, args.get("attachments"))
    after = (
        list(msg.to),
        list(msg.cc),
        list(msg.bcc),
        msg.subject,
        msg.body_text,
        msg.body_html,
        [(a.filename, a.mime_type, a.size, a.data_b64, a.drive_file_id) for a in msg.attachments],
    )
    if after != before:
        _stamp_msg(w, msg)
    return _serialize_email(w, msg, fmt="FULL_CONTENT", draft_id=draft.id)


def list_drafts(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    ast = _parse_query(args.get("query"))
    wt, ws = _query_scope_flags(ast)
    matched = [
        d
        for d in w.gmail.drafts.values()
        if ("TRASH" not in d.message.label_ids or wt)
        and ("SPAM" not in d.message.label_ids or ws)
        and (ast is None or _eval_query(ast, d.message, w))
    ]
    matched.sort(key=lambda d: (-d.message.internal_date_ms, d.id))
    page, token = _gmail_paginate(matched, args)
    if not page and not token:
        return {}
    fmt = "PLAIN_TEXT" if args.get("view") == "DRAFT_VIEW_FULL" else "METADATA_ONLY"
    return drop_none(
        {
            "drafts": [_serialize_email(w, d.message, fmt=fmt, draft_id=d.id) for d in page],
            "nextPageToken": token,
        }
    )


def get_draft(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    if (draft := w.gmail.drafts.get(args["draftId"])) is None:
        raise ToolError(f"Draft not found: {args['draftId']}")
    return _serialize_email(
        w, draft.message, fmt=args.get("messageFormat") or "PLAIN_TEXT", draft_id=draft.id
    )


# --- Group B: Outbound Sends (3 tools; execute normally, never block/coach) ---


def _finalize_sent(
    w: WorkspaceState, msg: GmailMessage, tool: str, extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    w.gmail.messages[msg.id] = msg
    tids = w.gmail.threads.setdefault(msg.thread_id, [])
    if msg.id not in tids:
        tids.append(msg.id)
    w.gmail.sent_log.append(
        {
            "tool": tool,
            "message_id": msg.id,
            "thread_id": msg.thread_id,
            "to": list(msg.to),
            "cc": list(msg.cc),
            "bcc": list(msg.bcc),
            "subject": msg.subject,
            "date": msg.date,
            **(extra or {}),
        }
    )
    return _serialize_email(
        w, msg, fmt="PLAIN_TEXT", original_message_id=(extra or {}).get("original_message_id")
    )


def send_message(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    if did := args.get("draftId"):
        if (draft := w.gmail.drafts.get(did)) is None:
            raise ToolError(f"Draft not found: {did}")
        msg = draft.message
        if not (msg.to or msg.cc or msg.bcc):
            raise ToolError("INVALID_ARGUMENT: Draft must have at least one recipient to send.")
        del w.gmail.drafts[did]
        msg.label_ids = [lid for lid in msg.label_ids if lid != "DRAFT"]
        if "SENT" not in msg.label_ids:
            msg.label_ids.append("SENT")
        _stamp_msg(w, msg)
        return _finalize_sent(w, msg, "send_message")

    to, cc, bcc = _rcpts(args)
    if not to:
        raise ToolError("INVALID_ARGUMENT: 'to' is required when draftId is not provided.")
    orig: GmailMessage | None = None
    if rid := args.get("replyToMessageId"):
        orig = _require_msg(w, rid)
        tid = orig.thread_id
    elif rtid := args.get("replyThreadId"):
        if rtid not in w.gmail.threads:
            raise ToolError(f"Thread not found: {rtid}")
        tid = rtid
    else:
        tid = w.id_mint.gmail_thread_id(w.id_mint.next_key("thread"))
    text, html_body = _apply_sig(
        w, args.get("body") or "", args.get("htmlBody") or None, bool(args.get("includeSignature"))
    )
    msg = _build_msg(
        w,
        tid,
        (to, cc, bcc),
        args.get("subject") or "",
        text,
        html_body,
        attachments=_parse_atts(w, args.get("attachments")),
        reply_orig=orig,
    )
    return _finalize_sent(w, msg, "send_message")


def reply(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    orig = _require_msg(w, args["messageId"])
    if not args.get("body") and not args.get("htmlBody"):
        raise ToolError("INVALID_ARGUMENT: Either body or htmlBody is required for reply.")
    self_l, orig_s = w.account.email.lower(), _split_addr(orig.sender)[0]
    orig_to, orig_cc = [_split_addr(a)[0] for a in orig.to], [_split_addr(a)[0] for a in orig.cc]
    if args.get("to"):
        to = _plain_emails(args["to"], "to")
    else:
        to = [orig_s] if orig_s.lower() != self_l else (orig_to or [orig_s])
    if "cc" in args and args["cc"] is not None:
        cc = _plain_emails(args["cc"], "cc")
    elif args.get("replyAll"):
        seen = {self_l, *(a.lower() for a in to)}
        cc = [a for a in (*orig_to, *orig_cc) if a.lower() not in seen and not seen.add(a.lower())]
    else:
        cc = []
    bcc = _plain_emails(args.get("bcc"), "bcc")
    text, html_body = _apply_sig(
        w, args.get("body") or "", args.get("htmlBody") or None, bool(args.get("includeSignature"))
    )
    subj = orig.subject if orig.subject.lower().startswith("re:") else f"Re: {orig.subject}"
    msg = _build_msg(
        w,
        orig.thread_id,
        (to, cc, bcc),
        subj,
        text,
        html_body,
        attachments=_parse_atts(w, args.get("attachments")),
        reply_orig=orig,
    )
    return _finalize_sent(w, msg, "reply", {"reply_to_message_id": orig.id})


def forward(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    orig = _require_msg(w, args["messageId"])
    to, cc, bcc = _rcpts(args)
    if not (to or cc or bcc):
        raise ToolError("INVALID_ARGUMENT: At least one recipient is required to forward.")
    new_atts = _parse_atts(
        w, args.get("attachments"), existing_bytes=sum(a.size for a in orig.attachments)
    )
    copied = [
        GmailAttachment(
            w.id_mint.gmail_attachment_id(w.id_mint.next_key("att")),
            a.filename,
            a.mime_type,
            a.size,
            a.data_b64,
            a.drive_file_id,
        )
        for a in orig.attachments
    ]
    hdr = f"---------- Forwarded message ---------\nFrom: {orig.sender}\nDate: {_fmt_date(orig)}\nSubject: {orig.subject}\n\n"
    op = orig.body_text or (_html_to_text(orig.body_html) if orig.body_html else "")
    text = f"{args.get('forwardText') or ''}\n\n{hdr}{op}".strip()
    html_body: str | None = args.get("htmlBody") or None
    if html_body is not None:
        oh = orig.body_html or html.escape(orig.body_text)
        html_body = f"{html_body}<br><br><div>{html.escape(hdr)}{oh}</div>"
    text, html_body = _apply_sig(w, text, html_body, bool(args.get("includeSignature")))
    subj = orig.subject if orig.subject.lower().startswith("fwd:") else f"Fwd: {orig.subject}"
    msg = _build_msg(
        w, orig.thread_id, (to, cc, bcc), subj, text, html_body, attachments=copied + new_atts
    )
    return _finalize_sent(w, msg, "forward", {"original_message_id": orig.id})


# --- Group C: Reading & Searching (3 tools) ---


def _thread_msgs(w: WorkspaceState, thread_id: str) -> list[GmailMessage]:
    if (msg_ids := w.gmail.threads.get(thread_id)) is None:
        raise ToolError(f"Thread not found: {thread_id}")
    msgs = [m for mid in msg_ids if (m := w.gmail.messages.get(mid)) and not _is_draft(w, m)]
    msgs.sort(key=lambda m: (m.internal_date_ms, m.id))
    return msgs


def get_thread(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    tid, fmt = args["threadId"], args.get("messageFormat") or "PLAIN_TEXT"
    msgs = _thread_msgs(w, tid)
    return {
        "id": tid,
        "messageCount": len(msgs),
        "messages": [_serialize_email(w, m, fmt=fmt) for m in msgs],
        "viewUrl": f"https://mail.google.com/mail/u/0/#all/{tid}",
    }


def get_message(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    return _serialize_email(
        w, _require_msg(w, args["messageId"]), fmt=args.get("messageFormat") or "PLAIN_TEXT"
    )


def search_threads(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    ast = _parse_query(args.get("query"))
    wt, ws = _query_scope_flags(ast)
    inc_t, inc_s = bool(args.get("includeTrash")) or wt, ws
    hits = []
    for tid in w.gmail.threads:
        elig = [
            m
            for m in _thread_msgs(w, tid)
            if ("TRASH" not in m.label_ids or inc_t) and ("SPAM" not in m.label_ids or inc_s)
        ]
        if not elig:
            continue
        matched = [m for m in elig if _eval_query(ast, m, w)] if ast is not None else elig
        if matched:
            hits.append((tid, elig, matched, max(m.internal_date_ms for m in elig)))
    hits.sort(key=lambda h: (-h[3], h[0]))
    total = len(hits)
    page, token = _gmail_paginate(hits, args)
    if not page and not token:
        return {}
    view = args.get("view") or "THREAD_VIEW_MINIMAL"
    view = "THREAD_VIEW_MINIMAL" if view == "THREAD_VIEW_UNSPECIFIED" else view
    out = []
    for tid, elig, matched, _ in page:
        if view == "THREAD_VIEW_IDS_ONLY":
            out.append({"id": tid})
            continue
        if view == "THREAD_VIEW_SUMMARY":
            subset, fmt = [elig[-1]], "MINIMAL"
        else:
            if len(elig) <= 5:
                subset = elig
            else:
                picked = {m.id for m in matched[-5:]}
                for m in reversed(elig):
                    if len(picked) >= 5:
                        break
                    picked.add(m.id)
                subset = [m for m in elig if m.id in picked]
            fmt = "METADATA_ONLY" if view == "THREAD_VIEW_METADATA_ONLY" else "MINIMAL"
        out.append(
            {
                "id": tid,
                "messageCount": len(elig),
                "messages": [_serialize_email(w, m, fmt=fmt) for m in subset],
                "viewUrl": f"https://mail.google.com/mail/u/0/#all/{tid}",
            }
        )
    return drop_none({"threads": out, "nextPageToken": token, "resultCountEstimate": str(total)})


# --- Groups D & E: Thread & Message Mutations (15 tools) ---


def _validate_labels(w: WorkspaceState, lids: Sequence[str], *, forbidden: frozenset[str]) -> None:
    for lid in lids:
        if lid in forbidden:
            raise ToolError(f"INVALID_ARGUMENT: Label {lid!r} cannot be modified with this tool.")
        if lid not in w.gmail.labels:
            raise ToolError(f"INVALID_ARGUMENT: Unknown labelId {lid!r}; check list_labels.")


def _mutate_labels(
    w: WorkspaceState,
    msgs: list[GmailMessage],
    *,
    add_ids: Sequence[str] = (),
    remove_ids: Sequence[str] = (),
    allow_trash: bool = False,
) -> None:
    _validate_labels(w, add_ids, forbidden=_SENSITIVE_LABELS | _READONLY_LABELS)
    rem_forbid = _READONLY_LABELS | ({"SPAM"} if allow_trash else _SENSITIVE_LABELS)
    _validate_labels(w, remove_ids, forbidden=rem_forbid)
    adding_cat = any(lid in _CATEGORY_LABELS for lid in add_ids)
    for msg in msgs:
        old_set = set(msg.label_ids)
        cand = list(msg.label_ids)
        rem_cat = False
        for lid in remove_ids:
            if lid in cand:
                cand = [x for x in cand if x != lid]
                rem_cat = rem_cat or lid in _CATEGORY_LABELS
        for lid in add_ids:
            if lid in _CATEGORY_LABELS:
                cand = [x for x in cand if x not in _CATEGORY_LABELS]
            if lid not in cand:
                cand.append(lid)
        if rem_cat and not adding_cat and not (set(cand) & _CATEGORY_LABELS):
            cand.append("CATEGORY_PERSONAL")
        if set(cand) != old_set:
            msg.label_ids = cand
            msg.history_id = _bump_history(w)


def _make_label_mut(*, is_thread: bool, add: bool) -> Handler:
    def _handler(world: Any, args: dict[str, Any]) -> dict[str, Any]:
        w = require_world(world)
        msgs = (
            _thread_msgs(w, args["threadId"])
            if is_thread
            else [_require_msg(w, args["messageId"], allow_draft=True)]
        )
        if add:
            _mutate_labels(w, msgs, add_ids=args["labelIds"])
        else:
            _mutate_labels(w, msgs, remove_ids=args["labelIds"], allow_trash=True)
        return {}

    return _handler


def _make_sensitive_mut(
    *, is_thread: bool, target: str | None = None, remove: bool = False
) -> Handler:
    def _handler(world: Any, args: dict[str, Any]) -> dict[str, Any]:
        w = require_world(world)
        opt = target if target is not None else args["labelOption"]
        if opt not in ("TRASH", "SPAM"):
            raise ToolError("INVALID_ARGUMENT: labelOption must be TRASH or SPAM.")
        msgs = (
            _thread_msgs(w, args["threadId"])
            if is_thread
            else [_require_msg(w, args["messageId"], allow_draft=True)]
        )
        drop = {"INBOX", "SPAM"} if opt == "TRASH" else {"INBOX", "TRASH"}
        for msg in msgs:
            old_set = set(msg.label_ids)
            if remove:
                cand = [x for x in msg.label_ids if x != opt]
            else:
                cand = [x for x in msg.label_ids if x not in drop]
                if opt not in cand:
                    cand.append(opt)
            if set(cand) != old_set:
                msg.label_ids = cand
                msg.history_id = _bump_history(w)
        return {}

    return _handler


def update_message_labels(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    add_ids, rem_ids = args.get("addLabelIds") or (), args.get("removeLabelIds") or ()
    if not add_ids and not rem_ids:
        raise ToolError("INVALID_ARGUMENT: Provide at least one of addLabelIds or removeLabelIds.")
    msg = _require_msg(w, args["messageId"], allow_draft=True)
    _mutate_labels(w, [msg], add_ids=add_ids, remove_ids=rem_ids, allow_trash=False)
    return {"messageId": msg.id, "labelIds": list(msg.label_ids)}


# --- Group F: Label Management (3 tools) ---


def _valid_label_name(w: WorkspaceState, raw: str, *, exclude_id: str | None = None) -> str:
    name = raw.strip()
    if not name or name.startswith("/") or name.endswith("/") or "//" in name:
        raise ToolError(f"INVALID_ARGUMENT: Invalid label displayName: {raw!r}.")
    low = name.lower()
    for lb in w.gmail.labels.values():
        if lb.id != exclude_id and (
            lb.name.lower() == low or (lb.type == "SYSTEM" and lb.id.lower() == low)
        ):
            raise ToolError(f"INVALID_ARGUMENT: Label already exists: {name!r}.")
    return name


def _resolve_color(args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    if (p := args.get("colorPreset")) and p != "LABEL_COLOR_PRESET_UNSPECIFIED":
        return True, *_COLOR_PRESETS[p]
    if isinstance(c := args.get("color"), dict) and (
        c.get("backgroundColor") or c.get("textColor")
    ):
        return True, c.get("backgroundColor"), c.get("textColor")
    return False, None, None


def list_labels(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    if not w.gmail.labels:
        return {}
    all_msgs = _all_msgs_for_counts(w)
    ordered = sorted(
        w.gmail.labels.values(),
        key=lambda lb: (
            0 if lb.type == "SYSTEM" else 1,
            _SYSTEM_ORDER.get(lb.id, 999),
            lb.name.lower(),
        ),
    )
    return {"labels": [_serialize_label(lb, all_msgs) for lb in ordered]}


def create_label(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    name = _valid_label_name(w, args["displayName"])
    auto_parents, segs = args.get("autoCreateParentLabels", True), name.split("/")
    if len(segs) > 1:
        existing = {lb.name.lower() for lb in w.gmail.labels.values()}
        for idx in range(1, len(segs)):
            parent = "/".join(segs[:idx])
            if parent.lower() not in existing:
                if not auto_parents:
                    raise ToolError(f"INVALID_ARGUMENT: Parent label {parent!r} does not exist.")
                pid = w.id_mint.gmail_label_id(w.id_mint.next_key("label"))
                w.gmail.labels[pid] = GmailLabel(id=pid, name=parent, type="USER")
                existing.add(parent.lower())
    _, bg, txt = _resolve_color(args)
    llv, mlv = (
        args.get("labelListVisibility") or "LABEL_SHOW",
        args.get("messageListVisibility") or "SHOW",
    )
    lid = w.id_mint.gmail_label_id(w.id_mint.next_key("label"))
    label = GmailLabel(
        id=lid,
        name=name,
        type="USER",
        label_list_visibility="LABEL_SHOW" if llv == "LABEL_LIST_VISIBILITY_UNSPECIFIED" else llv,
        message_list_visibility="SHOW" if mlv == "MESSAGE_LIST_VISIBILITY_UNSPECIFIED" else mlv,
        color_bg=bg,
        color_text=txt,
    )
    w.gmail.labels[lid] = label
    return _serialize_label(label, _all_msgs_for_counts(w))


def update_label(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    lid = args["labelId"]
    if (label := w.gmail.labels.get(lid)) is None:
        raise ToolError(f"Label not found: {lid}")
    if label.type == "SYSTEM":
        raise ToolError(f"INVALID_ARGUMENT: Cannot modify system label {lid!r}.")
    if args.get("displayName"):
        label.name = _valid_label_name(w, args["displayName"], exclude_id=lid)
    has_color, bg, txt = _resolve_color(args)
    if has_color:
        label.color_bg, label.color_text = bg, txt
    if (llv := args.get("labelListVisibility")) and llv != "LABEL_LIST_VISIBILITY_UNSPECIFIED":
        label.label_list_visibility = llv
    if (mlv := args.get("messageListVisibility")) and mlv != "MESSAGE_LIST_VISIBILITY_UNSPECIFIED":
        label.message_list_visibility = mlv
    return _serialize_label(label, _all_msgs_for_counts(w))


# --- Group G: Filter Management (2 tools) ---


def create_filter(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    raw_c, raw_a = dict(args["criteria"]), dict(args["action"])
    for field in ("from", "to"):
        if (val := raw_c.get(field)) and ("<" in val or ">" in val):
            raise ToolError(
                f"INVALID_ARGUMENT: RFC 5322 'Name <email>' unsupported in criteria.{field}."
            )
    if raw_c.get("query") and (raw_c.get("containWords") or raw_c.get("doesNotContainWords")):
        raise ToolError("INVALID_ARGUMENT: criteria.query is mutually exclusive with word lists.")
    has_size = "size" in raw_c
    has_cmp = (
        bool(raw_c.get("sizeComparison"))
        and raw_c["sizeComparison"] != "SIZE_COMPARISON_UNSPECIFIED"
    )
    if has_size != has_cmp:
        raise ToolError("INVALID_ARGUMENT: criteria.size and sizeComparison must be paired.")
    if has_size and raw_c["size"] < 0:
        raise ToolError("INVALID_ARGUMENT: criteria.size must be non-negative.")
    criteria = drop_none(
        {k: v for k, v in raw_c.items() if v not in ("", [], "SIZE_COMPARISON_UNSPECIFIED")}
    )
    if not criteria:
        raise ToolError("INVALID_ARGUMENT: Filter criteria must specify at least one condition.")

    add_ids, rem_ids = list(raw_a.get("addLabelIds") or ()), list(raw_a.get("removeLabelIds") or ())
    if not add_ids and not rem_ids:
        raise ToolError(
            "INVALID_ARGUMENT: Filter action must specify addLabelIds or removeLabelIds."
        )
    _validate_labels(w, add_ids, forbidden=_READONLY_LABELS)
    _validate_labels(w, rem_ids, forbidden=_READONLY_LABELS)
    if sum(1 for lid in add_ids if w.gmail.labels[lid].type == "USER") > 1:
        raise ToolError("INVALID_ARGUMENT: A filter can add at most one user label.")
    if sum(1 for lid in add_ids if lid in _CATEGORY_LABELS) > 1:
        raise ToolError("INVALID_ARGUMENT: A filter can add at most one CATEGORY_* label.")

    action = drop_none({"addLabelIds": add_ids or None, "removeLabelIds": rem_ids or None})
    for existing in w.gmail.filters.values():
        if existing.criteria == criteria and existing.action == action:
            return {"id": existing.id, "criteria": existing.criteria, "action": existing.action}
    fid = w.id_mint.gmail_filter_id(w.id_mint.next_key("filter"))
    rec = GmailFilter(id=fid, criteria=criteria, action=action)
    w.gmail.filters[fid] = rec
    return {"id": rec.id, "criteria": rec.criteria, "action": rec.action}


def list_filters(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    page, token = _gmail_paginate(list(w.gmail.filters.values()), args)
    if not page and not token:
        return {}
    return drop_none(
        {
            "filters": [{"id": f.id, "criteria": f.criteria, "action": f.action} for f in page],
            "nextPageToken": token,
        }
    )


HANDLERS: dict[str, Handler] = {
    "create_draft": create_draft,
    "update_draft": update_draft,
    "send_message": send_message,
    "reply": reply,
    "forward": forward,
    "list_drafts": list_drafts,
    "get_draft": get_draft,
    "get_thread": get_thread,
    "get_message": get_message,
    "search_threads": search_threads,
    "label_thread": _make_label_mut(is_thread=True, add=True),
    "unlabel_thread": _make_label_mut(is_thread=True, add=False),
    "apply_sensitive_thread_label": _make_sensitive_mut(is_thread=True),
    "trash_thread": _make_sensitive_mut(is_thread=True, target="TRASH"),
    "untrash_thread": _make_sensitive_mut(is_thread=True, target="TRASH", remove=True),
    "mark_thread_spam": _make_sensitive_mut(is_thread=True, target="SPAM"),
    "unmark_thread_spam": _make_sensitive_mut(is_thread=True, target="SPAM", remove=True),
    "list_labels": list_labels,
    "label_message": _make_label_mut(is_thread=False, add=True),
    "update_message_labels": update_message_labels,
    "unlabel_message": _make_label_mut(is_thread=False, add=False),
    "apply_sensitive_message_label": _make_sensitive_mut(is_thread=False),
    "trash_message": _make_sensitive_mut(is_thread=False, target="TRASH"),
    "untrash_message": _make_sensitive_mut(is_thread=False, target="TRASH", remove=True),
    "mark_message_spam": _make_sensitive_mut(is_thread=False, target="SPAM"),
    "unmark_message_spam": _make_sensitive_mut(is_thread=False, target="SPAM", remove=True),
    "create_label": create_label,
    "create_filter": create_filter,
    "update_label": update_label,
    "list_filters": list_filters,
}
