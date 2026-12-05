"""Mock MCP handlers for the official Google Chat MCP server (9 tools)."""

from __future__ import annotations

import base64
import json
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from tweval.mock._helpers import drop_none, paginate, parse_iso_dt, require_world
from tweval.mock.core import Handler, ToolError
from tweval.state import ChatAttachment, ChatMembership, ChatMessage, ChatSpace, WorkspaceState

_SPACE_TYPES = {
    "SPACE": "NAMED_SPACE",
    "NAMED_SPACE": "NAMED_SPACE",
    "GROUP_CHAT": "GROUP_CHAT",
    "DIRECT_MESSAGE": "DIRECT_MESSAGE",
    "DM": "DIRECT_MESSAGE",
}
_NOTIF = frozenset({"ALL", "MAIN_CONVERSATIONS", "FOR_YOU", "OFF"})
_CID_RE = re.compile(r"^[A-Za-z0-9_-]{1,63}$")
_URL_RE = re.compile(r"https?://[^\s<>)\"']+", re.IGNORECASE)
_ALL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@all(?![A-Za-z0-9_])|\busers/all\b", re.IGNORECASE)
_TAG_RE = re.compile(r"<chat-user\b[^>]*>", re.IGNORECASE)
_ATTR_USER_RE = re.compile(r'data-user=["\']([^"\']+)["\']', re.IGNORECASE)
_ATTR_EMAIL_RE = re.compile(r'data-email=["\']([^"\']+)["\']', re.IGNORECASE)


def _ts(val: str, field: str = "timestamp", *, require_offset: bool = False) -> datetime:
    try:
        if require_offset:
            raw = val.strip()
            if datetime.fromisoformat(raw).tzinfo is None:
                raise ToolError(
                    f"INVALID_ARGUMENT: {field} must include an RFC 3339 timezone offset "
                    f"(e.g. 'Z' or '+02:00'), got {val!r}."
                )
        return parse_iso_dt(val, default_tz="UTC").astimezone(UTC)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f"INVALID_ARGUMENT: Invalid ISO 8601 {field}: {val!r}") from exc


def _page_size(raw: int | None, default: int, limit: int, *, allow_neg: bool = False) -> int:
    if raw is not None and raw < 0 and not allow_neg:
        raise ToolError("INVALID_ARGUMENT: pageSize must be non-negative.")
    return default if raw is None or raw <= 0 else min(raw, limit)


def _stype(raw: str) -> str:
    return _SPACE_TYPES.get((raw or "").upper(), "NAMED_SPACE")


def _mstate(raw: str) -> str:
    val = (raw or "").upper().removeprefix("MEMBERSHIP_STATE_")
    return val if val in ("JOINED", "INVITED") else "JOINED"


def _is_self(ws: WorkspaceState, uid: str, email: str) -> bool:
    me = ws.self_person()
    return (bool(uid) and uid == me.chat_user_id) or (
        bool(email) and email.lower() == me.email.lower()
    )


def _caller(ws: WorkspaceState, sp: ChatSpace) -> tuple[str, ChatMembership | None]:
    mem = next((m for m in sp.memberships if _is_self(ws, m.user_id, m.email)), None)
    return (_mstate(mem.state), mem) if mem else ("JOINED" if not sp.memberships else "NONE", None)


def _get_space(ws: WorkspaceState, cid: str) -> ChatSpace:
    tail = cid.removeprefix("spaces/")
    if not cid.startswith("spaces/") or not tail or "/" in tail:
        raise ToolError(f"INVALID_ARGUMENT: Bad conversationId: {cid!r}")
    sp = ws.chat.spaces.get(cid)
    if sp is None:
        raise ToolError(f"NOT_FOUND: Conversation {cid} not found.")
    if _caller(ws, sp)[0] != "JOINED":
        raise ToolError(f"PERMISSION_DENIED: Not a joined member of {cid}.")
    return sp


def _space_msgs(ws: WorkspaceState, sid: str) -> list[ChatMessage]:
    return [
        m
        for m in ws.chat.messages.values()
        if m.space_id == sid and not m.deleted and not getattr(m, "is_private", False)
    ]


def _get_thread(
    ws: WorkspaceState, tid: str, *, cid: str | None = None, must_exist: bool = True
) -> ChatSpace:
    parts = tid.split("/")
    if len(parts) != 4 or parts[0] != "spaces" or parts[2] != "threads" or not all(parts):
        raise ToolError(f"INVALID_ARGUMENT: Bad threadId: {tid!r}")
    sid = f"spaces/{parts[1]}"
    if cid and cid != sid:
        raise ToolError(f"INVALID_ARGUMENT: threadId {tid} does not belong to {cid}.")
    sp = _get_space(ws, sid)
    if (
        must_exist
        and tid not in sp.thread_notification_settings
        and not any(m.space_id == sid and m.thread_name == tid for m in ws.chat.messages.values())
    ):
        raise ToolError(f"NOT_FOUND: Thread {tid} not found in {sid}.")
    return sp


def effective_read_time(space: ChatSpace, thread_name: str) -> str:
    """Return the effective ISO 8601 read watermark for a thread (or empty string)."""
    marks = space.thread_last_read_times
    if thread_name and thread_name in marks:
        return marks[thread_name]
    return space.last_read_time


def is_message_unread(world: WorkspaceState, space: ChatSpace, msg: ChatMessage) -> bool:
    """Return True iff `msg` is unread by the calling user."""
    if msg.deleted or getattr(msg, "is_private", False):
        return False
    if _is_self(world, msg.sender_user_id, msg.sender_email):
        return False
    mark = effective_read_time(space, msg.thread_name)
    return not mark or _ts(msg.create_time) > _ts(mark)


def _display_name(ws: WorkspaceState, sp: ChatSpace) -> str:
    if sp.display_name:
        return sp.display_name
    others = [m for m in sp.memberships if not _is_self(ws, m.user_id, m.email)]
    ctype = _stype(sp.space_type)
    if ctype == "DIRECT_MESSAGE":
        return (
            (others[0].display_name or others[0].email)
            if others
            else (ws.self_person().name or sp.name)
        )
    return (
        ", ".join(m.display_name or m.email for m in others)
        if ctype == "GROUP_CHAT" and others
        else sp.name
    )


def _active_ts(ws: WorkspaceState, sp: ChatSpace, msgs: list[ChatMessage] | None = None) -> str:
    if msgs is None:
        if sp.last_active_time:
            return sp.last_active_time
        msgs = _space_msgs(ws, sp.name)
    return (
        max(msgs, key=lambda m: _ts(m.create_time)).create_time
        if msgs
        else (sp.create_time or ws.now_iso())
    )


def _ser_user(uid: str, name: str, email: str | None, utype: str) -> dict[str, Any]:
    norm = "APP" if (utype or "").upper() in ("BOT", "APP") else "HUMAN"
    out: dict[str, Any] = {"userId": uid, "displayName": name, "userType": norm}
    if norm == "HUMAN" and email:
        out["email"] = email
    return out


def _ser_att(ws: WorkspaceState, att: ChatAttachment) -> dict[str, Any]:
    raw = (att.source or "").upper()
    src = (
        raw
        if raw in ("DRIVE_FILE", "UPLOADED_CONTENT")
        else ("DRIVE_FILE" if att.drive_file_id else "UPLOADED_CONTENT")
    )
    df = ws.get_file(att.drive_file_id) if src == "DRIVE_FILE" and att.drive_file_id else None
    out = {
        "attachmentId": att.name,
        "filename": att.content_name or (df.title if df else ""),
        "mimeType": att.content_type or (df.mime_type if df else "application/octet-stream"),
        "source": src,
    }
    if src == "DRIVE_FILE" and att.drive_file_id:
        out["driveFileId"] = att.drive_file_id
    return out


def _ser_msg(
    ws: WorkspaceState, msg: ChatMessage, *, is_reply: bool | None = None
) -> dict[str, Any]:
    if is_reply is None:
        t_msgs = [m for m in _space_msgs(ws, msg.space_id) if msg.thread_name == m.thread_name]
        root = min(t_msgs, key=lambda m: (_ts(m.create_time), m.name)) if t_msgs else msg
        is_reply = bool(msg.thread_name) and len(t_msgs) > 1 and root.name != msg.name
    qm = None
    if msg.quoted_message_name and (q := ws.chat.messages.get(msg.quoted_message_name)):
        same = q.space_id == msg.space_id and q.thread_name == msg.thread_name
        qm = {
            "messageId": q.name,
            "sender": q.sender_name,
            "plaintextBody": q.text,
            "lastUpdateTime": q.last_update_time or q.create_time,
            "quoteType": "REPLY" if same else "FORWARD",
        }
        if not same and q.attachments:
            qm["attachments"] = [_ser_att(ws, a) for a in q.attachments]
        if not same and (src := ws.chat.spaces.get(q.space_id)):
            qm["forwardedMetadata"] = {
                "conversationId": src.name,
                "conversationDisplayName": _display_name(ws, src),
            }
    counts = Counter(r.emoji_unicode for r in msg.reactions)
    return drop_none(
        {
            "messageId": msg.name,
            "threadId": msg.thread_name or None,
            "threadedReply": is_reply,
            "sender": _ser_user(
                msg.sender_user_id, msg.sender_name, msg.sender_email, msg.sender_type
            ),
            "plaintextBody": msg.text,
            "createTime": msg.create_time,
            "attachments": [_ser_att(ws, a) for a in msg.attachments] or None,
            "reactionSummaries": [{"emoji": e, "count": c} for e, c in counts.items()] or None,
            "quotedMessageMetadata": qm,
        }
    )


def _matches_sender(ws: WorkspaceState, msg: ChatMessage, raw: str) -> bool:
    t = raw.strip()
    low = t.lower()
    stripped = low.removeprefix("users/") if low.startswith("users/") else ""
    if msg.sender_user_id == t or (
        msg.sender_email and msg.sender_email.lower() in (low, stripped)
    ):
        return True
    p = (
        ws.person_by_chat_id(t)
        or ws.person_by_email(low)
        or (ws.person_by_email(stripped) if stripped else None)
    )
    return bool(
        p
        and (
            msg.sender_user_id == p.chat_user_id
            or (msg.sender_email and msg.sender_email.lower() == p.email.lower())
        )
    )


def _mentions_me(ws: WorkspaceState, text: str) -> bool:
    me = ws.self_person()
    for tag in _TAG_RE.findall(text):
        u, e = _ATTR_USER_RE.search(tag), _ATTR_EMAIL_RE.search(tag)
        if u and u.group(1).strip().lower() == me.chat_user_id.lower():
            return True
        if e and me.email and e.group(1).strip().lower() == me.email.lower():
            return True
    parts = [p for p in me.name.split() if not p.endswith(".")] if me.name else []
    first = parts[0] if parts and len(parts[0]) >= 2 else ""
    for tok in (me.name, first, me.email):
        if tok and re.search(
            rf"(?<![A-Za-z0-9._%+-])@{re.escape(tok)}(?![A-Za-z0-9_])", text, re.IGNORECASE
        ):
            return True
    return False


def _match_participants(targets: list[str], members: list[ChatMembership]) -> bool:
    if len(targets) > len(members):
        return False
    used: set[int] = set()

    def _bt(idx: int) -> bool:
        if idx == len(targets):
            return True
        tok = targets[idx]
        for i, m in enumerate(members):
            if i not in used and (
                (m.email and m.email.lower() == tok)
                or ("@" not in tok and m.display_name and tok in m.display_name.lower())
            ):
                used.add(i)
                if _bt(idx + 1):
                    return True
                used.remove(i)
        return False

    return _bt(0)


def _validate_send(args: dict[str, Any]) -> None:
    text, cards = args["messageText"], args.get("cards") or []
    inline, footer = args.get("inlineCitations") or [], args.get("footerCitedSources") or []
    if not text.strip() and not cards:
        raise ToolError("INVALID_ARGUMENT: messageText must be non-empty.")
    if _ALL_RE.search(text):
        raise ToolError("INVALID_ARGUMENT: Mentioning @all or users/all is prohibited.")
    if len(_TAG_RE.findall(text)) > 10:
        raise ToolError("INVALID_ARGUMENT: A maximum of 10 mentions are allowed.")
    if len(inline) > 20:
        raise ToolError("INVALID_ARGUMENT: A maximum of 20 inline citations are allowed.")
    seen_cids, sources = set(), list(footer)
    for cit in inline:
        cid = cit.get("id", "")
        if not _CID_RE.match(cid) or cid in seen_cids or not cit.get("citedSources"):
            raise ToolError(f"INVALID_ARGUMENT: Invalid citation {cid!r}.")
        seen_cids.add(cid)
        sources.extend(cit["citedSources"])
    if len(sources) > 50:
        raise ToolError("INVALID_ARGUMENT: Maximum of 50 total cited sources allowed.")
    for src in sources:
        if not isinstance(src.get("title"), str) or not src["title"].strip():
            raise ToolError("INVALID_ARGUMENT: CitedSource title must be non-empty.")
        if not src.get("url", "").startswith(("http://", "https://")):
            raise ToolError("INVALID_ARGUMENT: CitedSource url must use http:// or https://")
        if src.get("imageUrl") is not None and not src["imageUrl"].startswith("https://"):
            raise ToolError("INVALID_ARGUMENT: CitedSource imageUrl must use https://")
        if src.get("snippet") is not None and len(src["snippet"]) > 1000:
            raise ToolError("INVALID_ARGUMENT: CitedSource snippet exceeds 1000 chars.")
    seen_cards: set[str] = set()
    for card in cards:
        if len(json.dumps(card, ensure_ascii=False).encode()) > 32 * 1024:
            raise ToolError("INVALID_ARGUMENT: Card exceeds 32768 bytes.")
        if len(cards) > 1:
            name = card.get("name")
            if not isinstance(name, str) or not name.strip() or name in seen_cards:
                raise ToolError("INVALID_ARGUMENT: Multiple cards need unique non-empty 'name'.")
            seen_cards.add(name)


def list_messages(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """List messages in a conversation (newest first), with optional thread/time filters."""
    ws = require_world(world)
    cid, tid = args["conversationId"], args.get("threadId")
    sp = _get_thread(ws, tid, cid=cid, must_exist=False) if tid else _get_space(ws, cid)
    lo = _ts(args["startTime"], "startTime") if args.get("startTime") else None
    hi = _ts(args["endTime"], "endTime") if args.get("endTime") else None
    msgs = [
        m
        for m in _space_msgs(ws, sp.name)
        if (not tid or m.thread_name == tid)
        and (lo is None or _ts(m.create_time) > lo)
        and (hi is None or _ts(m.create_time) < hi)
    ]
    msgs.sort(key=lambda m: (_ts(m.create_time), m.name), reverse=True)
    size = _page_size(args.get("pageSize"), 20, 50)
    page, tok = paginate(msgs, page_size=size, page_token=args.get("pageToken"), max_size=50)
    return drop_none({"messages": [_ser_msg(ws, m) for m in page], "nextPageToken": tok})


def search_messages(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Search Chat messages across accessible spaces using structured SearchParameters."""
    ws = require_world(world)
    p: dict[str, Any] = args["searchParameters"]
    size = _page_size(args.get("pageSize"), 25, 100)
    spaces = (
        [_get_space(ws, p["conversationId"])]
        if p.get("conversationId")
        else [sp for sp in ws.chat.spaces.values() if _caller(ws, sp)[0] == "JOINED"]
    )
    if ctypes := {
        c for c in (p.get("conversationTypes") or []) if c != "CONVERSATION_TYPE_UNSPECIFIED"
    }:
        spaces = [sp for sp in spaces if _stype(sp.space_type) in ctypes]
    if frags := [n.strip().lower() for n in (p.get("spaceDisplayNames") or []) if n.strip()]:
        spaces = [sp for sp in spaces if any(f in _display_name(ws, sp).lower() for f in frags)]
        spaces.sort(key=lambda sp: (_ts(_active_ts(ws, sp)), sp.name), reverse=True)
        spaces = spaces[:5]
    lo = _ts(p["startTime"], "startTime") if p.get("startTime") else None
    hi = _ts(p["endTime"], "endTime") if p.get("endTime") else None
    kws = [k.strip().lower() for k in (p.get("keywords") or []) if k.strip()]

    matched: list[ChatMessage] = []
    for sp in spaces:
        for msg in _space_msgs(ws, sp.name):
            dt = _ts(msg.create_time)
            if (lo and dt <= lo) or (hi and dt >= hi):
                continue
            if p.get("sender") and not _matches_sender(ws, msg, p["sender"]):
                continue
            bool_checks = (
                ("isUnread", is_message_unread(ws, sp, msg)),
                ("mentionsMe", _mentions_me(ws, msg.text)),
                ("hasLink", bool(_URL_RE.search(msg.text))),
                ("hasAttachment", bool(msg.attachments)),
            )
            if any(p.get(k) is not None and val != p[k] for k, val in bool_checks):
                continue
            if kws:
                bits = [msg.text] + [
                    a.content_name
                    or (
                        df.title if a.drive_file_id and (df := ws.get_file(a.drive_file_id)) else ""
                    )
                    for a in msg.attachments
                ]
                if msg.quoted_message_name and (q := ws.chat.messages.get(msg.quoted_message_name)):
                    bits.append(q.text)
                haystack = "\n".join(bits).lower()
                matched_kws = True
                for raw_kw in kws:
                    kw = raw_kw.strip()
                    if len(kw) >= 2 and kw[0] == '"' and kw[-1] == '"':
                        if kw[1:-1] not in haystack:
                            matched_kws = False
                            break
                    elif not all(tok in haystack for tok in kw.split()):
                        matched_kws = False
                        break
                if not matched_kws:
                    continue
            matched.append(msg)

    matched.sort(key=lambda m: (_ts(m.create_time), m.name), reverse=True)
    page, tok = paginate(matched, page_size=size, page_token=args.get("pageToken"), max_size=100)
    return drop_none({"messages": [_ser_msg(ws, m) for m in page], "nextPageToken": tok})


def search_conversations(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Search Chat conversations with strict 4-mode + experimental mode separation."""
    ws = require_world(world)
    query = args.get("spaceNameQuery") or ""
    if len(query) > 1000:
        raise ToolError("INVALID_ARGUMENT: spaceNameQuery exceeds 1000 characters.")
    raw_parts = args.get("participants") or []
    has_parts, disc, pending = (
        bool(raw_parts),
        bool(args.get("discoverableSpaces")),
        bool(args.get("pendingInvites")),
    )
    if sum((disc, pending, has_parts)) > 1:
        raise ToolError("INVALID_ARGUMENT: discoverable/pending/participants mutually exclusive.")
    size = _page_size(args.get("pageSize"), 20, 50 if disc else 1000)
    mode = "disc" if disc else "inv" if pending else "parts" if has_parts else "named"
    offset = 0
    if raw_tok := args.get("pageToken"):
        try:
            tok = json.loads(
                base64.urlsafe_b64decode(
                    (raw_tok + "=" * (-len(raw_tok) % 4)).encode("ascii")
                ).decode()
            )
            if not isinstance(tok, dict) or not isinstance(tok.get("o"), int) or tok["o"] < 0:
                raise ValueError
        except Exception as exc:
            raise ToolError(f"INVALID_ARGUMENT: Invalid pageToken: {raw_tok!r}") from exc
        if (disc or pending or tok.get("m") in ("disc", "inv")) and (
            tok.get("m") != mode or tok.get("q") != query
        ):
            raise ToolError("INVALID_ARGUMENT: pageToken does not match mode and spaceNameQuery.")
        offset = tok["o"]

    me, q_low, targets = ws.self_person(), query.lower(), []
    if has_parts:
        cleaned = [p.strip() for p in raw_parts if p.strip()]
        if len(cleaned) != len(raw_parts):
            raise ToolError("INVALID_ARGUMENT: participants entries must be non-empty.")
        deduped = list(dict.fromkeys(p.lower() for p in cleaned))
        targets = [p for p in deduped if p not in (me.email.lower(), me.name.lower())] or deduped

    def _matches_space(sp: ChatSpace) -> bool:
        if q_low and q_low not in _display_name(ws, sp).lower():
            return False
        cstate, _ = _caller(ws, sp)
        ctype = _stype(sp.space_type)
        if disc:
            return (
                ws.account.account_type != "personal"
                and ctype == "NAMED_SPACE"
                and cstate == "NONE"
                and getattr(sp, "discoverable", True)
            )
        if pending:
            return ctype in ("NAMED_SPACE", "GROUP_CHAT") and cstate == "INVITED"
        if has_parts:
            others = [
                m
                for m in sp.memberships
                if not _is_self(ws, m.user_id, m.email) and _mstate(m.state) == "JOINED"
            ]
            want = "DIRECT_MESSAGE" if len(targets) == 1 else "GROUP_CHAT"
            return cstate == "JOINED" and ctype == want and _match_participants(targets, others)
        return cstate == "JOINED" and ctype == "NAMED_SPACE"

    matched = [sp for sp in ws.chat.spaces.values() if _matches_space(sp)]
    matched.sort(
        key=lambda sp: (
            _ts(
                mem.create_time
                if pending and (mem := _caller(ws, sp)[1]) and mem.create_time
                else _active_ts(ws, sp)
            ),
            sp.name,
        ),
        reverse=True,
    )
    page = matched[offset : offset + size]
    next_tok = None
    if offset + size < len(matched) and (has_parts or disc or pending):
        raw = json.dumps(
            {"o": offset + size, "m": mode, "q": query}, separators=(",", ":")
        ).encode()
        next_tok = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    convs = [
        {
            "conversationId": sp.name,
            "displayName": _display_name(ws, sp),
            "conversationType": _stype(sp.space_type),
            "lastActiveTimestamp": _active_ts(ws, sp),
        }
        for sp in page
    ]
    return drop_none({"conversations": convs, "nextPageToken": next_tok})


def send_message(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Send a Markdown message to a conversation, optionally within an existing thread."""
    ws = require_world(world)
    cid, tid = args["conversationId"], args.get("threadId")
    sp = _get_space(ws, cid)
    _validate_send(args)
    if tid:
        _get_thread(ws, tid, cid=cid, must_exist=True)
        is_reply = True
    else:
        tid = ws.id_mint.chat_thread_id(cid, ws.id_mint.next_key("chat_thread"))
        is_reply = False
    mid, now, me = (
        ws.id_mint.chat_message_id(cid, ws.id_mint.next_key("chat_msg")),
        ws.tick_iso(),
        ws.self_person(),
    )
    msg = ChatMessage(
        name=mid,
        space_id=cid,
        thread_name=tid,
        sender_user_id=me.chat_user_id,
        sender_email=me.email,
        sender_name=me.name,
        sender_type=me.user_type,
        text=args["messageText"],
        create_time=now,
    )
    ws.chat.messages[mid] = msg
    sp.last_active_time = now
    return {"message": _ser_msg(ws, msg, is_reply=is_reply)}


def list_memberships(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """List human and Chat app memberships in a conversation (Chat apps ordered last)."""
    ws = require_world(world)
    sp = _get_space(ws, args["conversationId"])
    mf = args.get("membershipFilter") or "JOINED_ONLY"
    size = _page_size(args.get("pageSize"), 20, 50, allow_neg=True)
    members = [
        m for m in sp.memberships if mf == "JOINED_AND_INVITED" or _mstate(m.state) == "JOINED"
    ]
    members.sort(key=lambda m: 1 if (m.user_type or "").upper() in ("BOT", "APP") else 0)
    page, tok = paginate(members, page_size=size, page_token=args.get("pageToken"), max_size=50)
    roles = ("MEMBER", "MANAGER", "ASSISTANT_MANAGER")
    rows = [
        {
            "member": _ser_user(m.user_id, m.display_name, m.email, m.user_type),
            "role": r if (r := (m.role or "").upper().removeprefix("ROLE_")) in roles else "MEMBER",
            "state": _mstate(m.state),
        }
        for m in page
    ]
    out: dict[str, Any] = {"memberships": rows, "nextPageToken": tok}
    if args.get("includeGroups"):
        out["groupMemberships"] = [
            {"groupId": g["groupId"], "state": _mstate(g.get("state", "JOINED"))}
            for g in getattr(sp, "group_memberships", [])
        ]
    return drop_none(out)


def mark_as_read(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Bulk mark up to 10 conversations and/or 10 threads as read with partial failure maps."""
    ws = require_world(world)
    cids, tids = args.get("conversationIds") or [], args.get("threadIds") or []
    if not cids and not tids:
        raise ToolError("INVALID_ARGUMENT: At least one of conversationIds or threadIds required.")
    if len(cids) > 10 or len(tids) > 10:
        raise ToolError("INVALID_ARGUMENT: Maximum of 10 items allowed per list.")
    failed_c, failed_t = {}, {}
    for idx, cid in enumerate(cids):
        try:
            sp = _get_space(ws, cid)
        except ToolError as exc:
            failed_c[str(idx)] = str(exc)
            continue
        latest = _active_ts(ws, sp, _space_msgs(ws, sp.name))
        if not sp.last_read_time or _ts(latest) > _ts(sp.last_read_time):
            sp.last_read_time = latest
        marks = sp.thread_last_read_times
        for k in list(marks):
            if not marks[k] or _ts(marks[k]) < _ts(sp.last_read_time):
                marks[k] = sp.last_read_time
    for idx, tid in enumerate(tids):
        try:
            sp = _get_thread(ws, tid, must_exist=True)
        except ToolError as exc:
            failed_t[str(idx)] = str(exc)
            continue
        latest = _active_ts(ws, sp, [m for m in _space_msgs(ws, sp.name) if m.thread_name == tid])
        if not (cur := effective_read_time(sp, tid)) or _ts(latest) > _ts(cur):
            sp.thread_last_read_times[tid] = latest
        all_t = set(sp.thread_notification_settings) | {
            m.thread_name for m in _space_msgs(ws, sp.name) if m.thread_name
        }
        wmarks = [effective_read_time(sp, t) for t in all_t]
        if wmarks and all(wmarks):
            floor = min(wmarks, key=_ts)
            if not sp.last_read_time or _ts(floor) > _ts(sp.last_read_time):
                sp.last_read_time = floor
    return {"failedConversationReadStates": failed_c, "failedThreadReadStates": failed_t}


def mark_as_unread(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Move a conversation or thread read watermark backward to `lastReadTime` (or no-op)."""
    ws = require_world(world)
    cid, tid = args.get("conversationId"), args.get("threadId")
    if bool(cid) == bool(tid):
        raise ToolError("INVALID_ARGUMENT: Exactly one of conversationId or threadId is required.")
    last_read, target = (
        args["lastReadTime"],
        _ts(args["lastReadTime"], "lastReadTime", require_offset=True),
    )
    if cid:
        sp = _get_space(ws, cid)
        if sp.last_read_time and target < _ts(sp.last_read_time):
            sp.last_read_time = last_read
        if sp.thread_last_read_times:
            for k, wt in list(sp.thread_last_read_times.items()):
                if wt and target < _ts(wt):
                    sp.thread_last_read_times[k] = last_read
        return {}
    assert tid is not None
    sp = _get_thread(ws, tid, must_exist=True)
    if not (cur := effective_read_time(sp, tid)) or target >= _ts(cur):
        return {}
    marks = sp.thread_last_read_times
    if sp.last_read_time:
        all_t = set(sp.thread_notification_settings) | {
            m.thread_name for m in _space_msgs(ws, sp.name) if m.thread_name
        }
        for other in all_t:
            if other != tid and other not in marks:
                marks[other] = sp.last_read_time
    marks[tid] = last_read
    if sp.last_read_time and target < _ts(sp.last_read_time):
        sp.last_read_time = last_read
    return {}


def get_notification_settings(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Read space notification/mute settings or thread follow state."""
    ws = require_world(world)
    cid, tid = args.get("conversationId"), args.get("threadId")
    if tid:
        sp = _get_thread(ws, tid, cid=cid, must_exist=True)
        if (saved := sp.thread_notification_settings.get(tid)) in ("FOLLOWED", "NOT_FOLLOWED"):
            return {"threadId": tid, "followState": saved}
        joined = any(
            m.thread_name == tid and _is_self(ws, m.sender_user_id, m.sender_email)
            for m in _space_msgs(ws, sp.name)
        )
        return {"threadId": tid, "followState": "FOLLOWED" if joined else "NOT_FOLLOWED"}
    if not cid:
        raise ToolError("INVALID_ARGUMENT: conversationId is required when threadId is omitted.")
    sp = _get_space(ws, cid)
    n, m = (sp.notification_setting or "").upper(), (sp.mute_setting or "").upper()
    return {
        "notificationSetting": n if n in _NOTIF else "MAIN_CONVERSATIONS",
        "muteSetting": m if m in ("UNMUTED", "MUTED") else "UNMUTED",
    }


def update_notification_settings(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Update space notification/mute settings or thread follow state with strict mode isolation."""
    ws = require_world(world)
    cid, tid = args.get("conversationId"), args.get("threadId")
    follow, notif, mute = (
        args.get("followState"),
        args.get("notificationSetting"),
        args.get("muteSetting"),
    )
    has_thread = bool(tid) or follow is not None
    if has_thread and (notif is not None or mute is not None):
        raise ToolError("INVALID_ARGUMENT: Cannot mix thread fields with space settings.")
    if has_thread:
        if not tid or follow not in ("FOLLOWED", "NOT_FOLLOWED"):
            raise ToolError("INVALID_ARGUMENT: Thread mode requires threadId and followState.")
        sp = _get_thread(ws, tid, cid=cid, must_exist=True)
        sp.thread_notification_settings[tid] = follow
        return {"threadId": tid, "followState": follow}
    if not cid:
        raise ToolError("INVALID_ARGUMENT: conversationId is required for space settings.")
    eff_n = notif if notif in _NOTIF else None
    eff_m = mute if mute in ("UNMUTED", "MUTED") else None
    if eff_n is None and eff_m is None:
        raise ToolError("INVALID_ARGUMENT: Provide notificationSetting and/or muteSetting.")
    sp = _get_space(ws, cid)
    if eff_n == "FOR_YOU" and _stype(sp.space_type) == "DIRECT_MESSAGE":
        raise ToolError("INVALID_ARGUMENT: FOR_YOU is not supported for 1:1 direct messages.")
    if eff_n is not None:
        sp.notification_setting = eff_n
    if eff_m is not None:
        sp.mute_setting = eff_m
    return get_notification_settings(ws, {"conversationId": cid})


HANDLERS: dict[str, Handler] = {
    "list_messages": list_messages,
    "search_messages": search_messages,
    "search_conversations": search_conversations,
    "send_message": send_message,
    "list_memberships": list_memberships,
    "mark_as_read": mark_as_read,
    "mark_as_unread": mark_as_unread,
    "update_notification_settings": update_notification_settings,
    "get_notification_settings": get_notification_settings,
}
