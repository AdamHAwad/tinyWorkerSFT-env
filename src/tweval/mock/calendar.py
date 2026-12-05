"""Mock MCP handlers for the official Google Calendar MCP server (9 tools)."""

from __future__ import annotations

import base64
import calendar as pycal
import copy
import hashlib
import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tweval.mock._helpers import drop_none, paginate, parse_iso_dt, require_world
from tweval.mock.core import Handler, ToolError
from tweval.state import CalendarEvent, CalendarItem, WorkspaceState

_TYPES = {"DEFAULT", "OUT_OF_OFFICE", "FOCUS_TIME", "WORKING_LOCATION", "BIRTHDAY", "FROM_GMAIL"}
_DEF_TYPES = {"DEFAULT", "OUT_OF_OFFICE", "FOCUS_TIME", "FROM_GMAIL"}
_WRITE = {"owner", "writer", "writerWithoutPrivateAccess"}
_COLORS = {str(i) for i in range(1, 12)}
_VIS = {"default", "public", "private"}
_RESPS = {"declined", "tentative", "accepted"}
_ORDER = {"default", "startTime", "startTimeDesc", "lastModified"}
_WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_HOUR_RE = re.compile(r"^([01]\d|2[0-4]):([0-5]\d)$")
_BYDAY_RE = re.compile(r"^([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)$")
_TASK_RE = re.compile(r"https?://tasks\.google\.com/task/([A-Za-z0-9_-]+)")
_TOK_RE = re.compile(r"[a-z0-9]+")
_STOP = {"a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to", "with"}
_DEF_REM = [{"method": "popup", "minutes": 10}]
_UTC_FMT = "%Y%m%dT%H%M%SZ"
_SNAKE_ATT = {
    "display_name": "displayName",
    "optional_attendee": "optionalAttendee",
    "additional_guests": "additionalGuests",
    "response_status": "responseStatus",
}
_ATT_KEYS = {
    "email",
    "displayName",
    "id",
    "optionalAttendee",
    "organizer",
    "resource",
    "additionalGuests",
    "responseStatus",
    "self",
    "comment",
}


def _strip(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _strip(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_strip(x) for x in v if x is not None]
    return v


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ToolError(f"Invalid timeZone: {name!r}") from exc


def _dt(val: str, tzn: str, field: str) -> datetime:
    _tz(tzn)
    try:
        return parse_iso_dt(val, default_tz=tzn)
    except (ValueError, TypeError) as exc:
        raise ToolError(f"Invalid {field}: {val!r}") from exc


def _fmt_dt(val: str, all_day: bool, tzn: str) -> dict[str, Any]:
    if all_day:
        return {"date": val[:10]}
    d = _dt(val, tzn, "dateTime").astimezone(_tz(tzn)).replace(microsecond=0)
    return {"dateTime": d.isoformat(), "timeZone": tzn}


def _bounds(ev: CalendarEvent, def_tz: str) -> tuple[datetime, datetime]:
    tzn = ev.time_zone or def_tz
    tz = _tz(tzn)
    if ev.all_day:
        s, e = date.fromisoformat(ev.start[:10]), date.fromisoformat(ev.end[:10])
        return datetime.combine(s, time.min, tzinfo=tz), datetime.combine(e, time.min, tzinfo=tz)
    return _dt(ev.start, tzn, "start").astimezone(tz), _dt(ev.end, tzn, "end").astimezone(tz)


def _html_link(eid: str, cid: str) -> str:
    b = base64.urlsafe_b64encode(f"{eid} {cid}".encode()).decode("ascii").rstrip("=")
    return f"https://www.google.com/calendar/event?eid={b}"


def _meet(world: WorkspaceState, eid: str, args: dict[str, Any]) -> dict[str, Any] | None:
    if raw := args.get("googleMeetUrl"):
        s = raw.strip()
        uri = s if s.startswith(("http://", "https://")) else f"https://meet.google.com/{s}"
    elif args.get("addGoogleMeetUrl"):
        seed = f"{world.account.world_seed}:meet:{eid}".encode()
        n = int.from_bytes(hashlib.sha256(seed).digest()[:12], "big")
        c = "".join("abcdefghijklmnopqrstuvwxyz"[(n // (26**i)) % 26] for i in range(10))
        uri = f"https://meet.google.com/{c[:3]}-{c[3:7]}-{c[7:10]}"
    else:
        return None
    return {"solutionName": "Google Meet", "videoEntryPoint": {"uri": uri}}


def _etype(raw: str | None) -> str:
    v = (raw or "DEFAULT").upper()
    return "DEFAULT" if v == "EVENT_TYPE_UNSPECIFIED" else v


def _avail(ev: CalendarEvent) -> str:
    if (ev.transparency or "").upper() in {"TRANSPARENT", "FREE", "AVAILABILITY_FREE"}:
        return "AVAILABILITY_FREE"
    return "AVAILABILITY_BUSY"


def _transp(avail: str | None, et: str) -> str:
    if not avail or avail == "AVAILABILITY_UNSPECIFIED":
        return "TRANSPARENT" if et in {"WORKING_LOCATION", "BIRTHDAY"} else "OPAQUE"
    return "TRANSPARENT" if avail == "AVAILABILITY_FREE" else "OPAQUE"


def _cal(world: WorkspaceState, cid: str | None, *, write: bool = False) -> CalendarItem:
    cals = world.calendar.calendars
    if not cid or cid == "primary":
        c = next((x for x in cals.values() if x.is_primary), None) or cals.get(world.account.email)
    else:
        low = cid.strip().lower()
        c = cals.get(cid) or next((x for x in cals.values() if x.id.lower() == low), None)
    if c is None or c.access_role == "none":
        raise ToolError(f"Calendar not found or inaccessible: {cid}")
    if write and c.access_role not in _WRITE:
        raise ToolError(f"Insufficient permissions ({c.access_role}) on calendar {c.id}.")
    return c


def _masked(ev: CalendarEvent, cal: CalendarItem, world: WorkspaceState) -> bool:
    if cal.access_role == "freeBusyReader":
        return True
    is_priv = (ev.visibility or "default").lower() == "private"
    if cal.access_role in {"reader", "writerWithoutPrivateAccess"} and is_priv:
        me = world.account.email.lower()
        return not any((a.get("email") or "").lower() == me for a in ev.attendees)
    return False


def _ser_event(
    ev: CalendarEvent, cal: CalendarItem, world: WorkspaceState, *, inst: bool = False
) -> dict[str, Any]:
    tzn = ev.time_zone or cal.time_zone or world.account.timezone
    et, hide = _etype(ev.event_type), _masked(ev, cal, world)
    out: dict[str, Any] = {
        "id": ev.id,
        "summary": "Busy" if hide else ev.summary,
        "start": _fmt_dt(ev.start, ev.all_day, tzn),
        "end": _fmt_dt(ev.end, ev.all_day, tzn),
        "status": (ev.status or "confirmed").lower(),
        "eventType": et,
        "availability": _avail(ev),
        "visibility": (ev.visibility or "default").lower(),
    }
    if ev.recurring_event_id:
        out["recurringEventId"] = ev.recurring_event_id
    if ev.original_start_time:
        out["originalStartTime"] = _fmt_dt(ev.original_start_time, ev.all_day, tzn)
    if hide:
        return _strip(out)

    def _princ(em: str, name: str | None = None) -> dict[str, Any]:
        p = world.person_by_email(em)
        dn = name or (p.name if p else None)
        return drop_none({"email": em, "displayName": dn, "self": em.lower() == cal.id.lower()})

    ed = cal.access_role in _WRITE
    atts = []
    for a in ev.attendees:
        d = {_SNAKE_ATT[k]: v for k, v in a.items() if k in _SNAKE_ATT and v is not None}
        d.update({k: v for k, v in a.items() if k in _ATT_KEYS and v is not None})
        d.setdefault("email", "")
        d.setdefault("responseStatus", "needsAction")
        if d.get("self") or d["email"].lower() == cal.id.lower():
            d["self"] = True
        if not d.get("comment"):
            d.pop("comment", None)
        atts.append(d)
    files = [
        drop_none({"fileUrl": u, "title": a.get("title") or None})
        for a in ev.attachments
        if (u := a.get("fileUrl") or a.get("file_url"))
    ]
    ovr = ev.override_reminders
    rems = [{"method": r["method"], "minutes": int(r["minutes"])} for r in ovr] if ovr else None
    wlp = ev.working_location_properties if et == "WORKING_LOCATION" else None
    tid = (
        (ev.task_id or (ev.focus_time_properties or {}).get("taskId"))
        if et == "FOCUS_TIME"
        else None
    )
    rec = list(ev.recurrence) if ev.recurrence and not inst and not ev.recurring_event_id else None
    org = _princ(ev.organizer_email, ev.organizer_name or None) if ev.organizer_email else None
    crt = _princ(ev.creator_email) if ev.creator_email else None
    out.update(
        {
            "description": ev.description or None,
            "location": ev.location or None,
            "colorId": ev.color_id if ed else None,
            "creator": crt,
            "organizer": org,
            "attendees": atts or None,
            "guestPermissions": ev.guest_permissions,
            "attachments": files or None,
            "conferenceData": ev.conference_data,
            "recurrence": rec,
            "useDefaultReminders": bool(ev.use_default_reminders),
            "overrideReminders": rems,
            "workingLocationProperties": {**wlp, "timeZone": wlp.get("timeZone") or tzn}
            if wlp
            else None,
            "taskId": tid or None,
            "label": ev.label if ed else None,
            "htmlLink": ev.html_link or _html_link(ev.id, cal.id),
            "created": ev.created or None,
            "updated": ev.updated or None,
        }
    )
    return _strip(out)


# --- Recurrence (RFC 5545 RRULE + EXDATE) ---


def _parse_rrule(rule: str) -> dict[str, str]:
    body = rule.strip()
    body = body[6:] if body.upper().startswith("RRULE:") else body
    parts: dict[str, str] = {}
    for tok in body.split(";"):
        if "=" in tok:
            k, v = tok.split("=", 1)
            parts[k.strip().upper()] = v.strip().upper()
    if parts.get("FREQ") not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        raise ToolError(f"Unsupported or invalid RRULE: {rule!r}")
    for k in ("INTERVAL", "COUNT"):
        if k in parts and (not parts[k].isdigit() or int(parts[k]) <= 0):
            raise ToolError(f"Invalid RRULE {k}: {rule!r}")
    return parts


def _stamp(raw: str, tz: ZoneInfo) -> datetime:
    s = raw.strip().upper()
    try:
        if len(s) == 8 and s.isdigit():
            d = datetime.strptime(s, "%Y%m%d").date()
            return datetime.combine(d, time(23, 59, 59), tzinfo=tz)
        if len(s) >= 15 and s[8] == "T":
            dt = datetime.strptime(s[:15], "%Y%m%dT%H%M%S")
            return dt.replace(tzinfo=UTC if s.endswith("Z") else tz)
    except ValueError as exc:
        raise ToolError(f"Invalid recurrence timestamp: {raw!r}") from exc
    raise ToolError(f"Invalid recurrence timestamp: {raw!r}")


def _iter_dates(base: date, parts: dict[str, str]) -> Iterator[date]:
    freq, n = parts["FREQ"], int(parts.get("INTERVAL", "1"))
    byday = []
    for tok in parts.get("BYDAY", "").split(","):
        if m := _BYDAY_RE.match(tok.strip()):
            byday.append((int(m.group(1)) if m.group(1) else None, _WD[m.group(2)]))
    bmd = [int(x) for x in parts.get("BYMONTHDAY", "").split(",") if x.lstrip("+-").isdigit()]
    if freq == "DAILY":
        wds = {w for _, w in byday} if byday else None
        for i in range(4000):
            c = base + timedelta(days=i * n)
            if wds is None or c.weekday() in wds:
                yield c
    elif freq == "WEEKLY":
        wds_l = sorted({w for _, w in byday}) if byday else [base.weekday()]
        mon0 = base - timedelta(days=base.weekday())
        for i in range(2000):
            for wd in wds_l:
                if (c := mon0 + timedelta(weeks=i * n, days=wd)) >= base:
                    yield c
    elif freq == "MONTHLY":
        for i in range(1000):
            y, m0 = divmod((base.year * 12 + base.month - 1) + i * n, 12)
            mo, dim, cs = m0 + 1, pycal.monthrange(y, m0 + 1)[1], []
            if byday:
                for ord_n, wd in byday:
                    ds = [
                        date(y, mo, d) for d in range(1, dim + 1) if date(y, mo, d).weekday() == wd
                    ]
                    if ord_n is None:
                        cs.extend(ds)
                    elif 1 <= abs(ord_n) <= len(ds):
                        cs.append(ds[ord_n - 1 if ord_n > 0 else ord_n])
            elif bmd:
                for x in bmd:
                    if 1 <= (d := x if x > 0 else dim + 1 + x) <= dim:
                        cs.append(date(y, mo, d))
            elif base.day <= dim:
                cs = [date(y, mo, base.day)]
            yield from (c for c in sorted(set(cs)) if c >= base)
    else:
        for i in range(300):
            y = base.year + i * n
            if base.day <= pycal.monthrange(y, base.month)[1]:
                yield date(y, base.month, base.day)


def _iid(mid: str, dt: datetime, all_day: bool) -> str:
    st = dt.strftime("%Y%m%d") if all_day else dt.astimezone(UTC).strftime(_UTC_FMT)
    return f"{mid}_{st}"


def _expand(
    master: CalendarEvent, cal_tz: str, ws: datetime, we: datetime, ovr: dict[str, CalendarEvent]
) -> list[CalendarEvent]:
    rrule = next((x for x in master.recurrence if x.upper().startswith(("RRULE:", "FREQ="))), None)
    if not rrule:
        return []
    tzn = master.time_zone or cal_tz
    tz, (bs, be) = _tz(tzn), _bounds(master, tzn)
    dur, span = be - bs, (be.date() - bs.date()).days if master.all_day else 0
    parts = _parse_rrule(rrule)
    limit = int(parts["COUNT"]) if "COUNT" in parts else None
    until = _stamp(parts["UNTIL"], tz) if "UNTIL" in parts else None
    ex: set[str] = set()
    for ln in master.recurrence:
        if ln.upper().startswith("EXDATE"):
            for v in (s.strip().upper() for s in ln.partition(":")[2].split(",") if s.strip()):
                if len(v) == 8 and v.isdigit():
                    ex.add(v)
                elif len(v) >= 15 and v[8] == "T":
                    d0 = _stamp(v, tz)
                    ex.add(d0.astimezone(UTC).strftime(_UTC_FMT))
                    ex.add(d0.astimezone(tz).strftime("%Y%m%d"))
    out: list[CalendarEvent] = []
    for seen, d in enumerate(_iter_dates(bs.date(), parts), 1):
        os = datetime.combine(d, bs.time(), tzinfo=tz)
        if (until and os > until) or (limit and seen > limit) or os >= we:
            break
        ed = d + timedelta(days=span)
        oe = datetime.combine(ed, time.min, tzinfo=tz) if master.all_day else os + dur
        iid = _iid(master.id, os, master.all_day)
        utc_st = os.astimezone(UTC).strftime(_UTC_FMT)
        if oe <= ws or iid in ovr or d.strftime("%Y%m%d") in ex or utc_st in ex:
            continue
        inst = copy.deepcopy(master)
        inst.id, inst.recurrence, inst.recurring_event_id = iid, [], master.id
        inst.start = d.isoformat() if master.all_day else os.replace(microsecond=0).isoformat()
        inst.end = ed.isoformat() if master.all_day else oe.replace(microsecond=0).isoformat()
        inst.original_start_time, inst.html_link = inst.start, _html_link(iid, master.calendar_id)
        out.append(inst)
    return out


def _collect(
    world: WorkspaceState, cal: CalendarItem, ws: datetime, we: datetime
) -> list[tuple[CalendarEvent, bool]]:
    evs = [e for e in world.calendar.events.values() if e.calendar_id == cal.id]
    ovr = {e.id: e for e in evs if e.recurring_event_id}
    for e in list(ovr.values()):
        if e.original_start_time:
            d0 = _dt(e.original_start_time, e.time_zone or cal.time_zone, "originalStartTime")
            ovr[_iid(e.recurring_event_id or "", d0, e.all_day)] = e
    items: list[tuple[CalendarEvent, bool]] = []
    for ev in evs:
        if (ev.status or "confirmed").lower() == "cancelled":
            continue
        if ev.recurrence and not ev.recurring_event_id:
            items.extend((i, True) for i in _expand(ev, cal.time_zone, ws, we, ovr))
        elif (b := _bounds(ev, cal.time_zone))[0] < we and b[1] > ws:
            items.append((ev, bool(ev.recurring_event_id)))
    return items


def _find(
    world: WorkspaceState, cal: CalendarItem, eid: str, *, mat: bool = False
) -> tuple[CalendarEvent, bool]:
    if (ev := world.calendar.events.get(eid)) is not None and ev.calendar_id == cal.id:
        return ev, bool(ev.recurring_event_id)
    if "_" in eid:
        mid, st = eid.rsplit("_", 1)
        m = world.calendar.events.get(mid)
        if m is not None and m.calendar_id == cal.id and m.recurrence:
            try:
                anc = _stamp(st, _tz(m.time_zone or cal.time_zone))
            except ToolError:
                anc = None
            if anc is not None:
                cands = _expand(
                    m, cal.time_zone, anc - timedelta(days=2), anc + timedelta(days=2), {}
                )
                for i in cands:
                    if i.id == eid:
                        if mat:
                            world.calendar.events[i.id] = i
                        return i, True
    raise ToolError(f"Event not found: {eid}")


# --- Shared Mutation Helpers ---


def _check_common(args: dict[str, Any], et: str, *, upd: bool) -> None:
    if "allDay" in args:
        if args["allDay"] and et in {"OUT_OF_OFFICE", "FOCUS_TIME"}:
            raise ToolError(f"{et} events cannot be all-day.")
        if upd and ("startTime" not in args or "endTime" not in args):
            raise ToolError("When setting allDay, both startTime and endTime must be provided.")
    if "colorId" in args and args["colorId"] not in _COLORS:
        raise ToolError(f"Invalid colorId: {args['colorId']!r}")
    if "visibility" in args and args["visibility"].lower() not in _VIS:
        raise ToolError(f"Invalid visibility: {args['visibility']!r}")


def _times(
    args: dict[str, Any],
    tzn: str,
    all_day: bool,
    old: tuple[datetime, datetime, bool] | None = None,
) -> tuple[str, str]:
    tz = _tz(tzn)
    if old is None:
        s0 = _dt(args["startTime"], tzn, "startTime").astimezone(tz)
        e0 = _dt(args["endTime"], tzn, "endTime").astimezone(tz)
    else:
        os, oe, was_ad = old
        s0 = (
            _dt(args["startTime"], tzn, "startTime").astimezone(tz)
            if "startTime" in args
            else os.astimezone(tz)
        )
        if "endTime" in args:
            e0 = _dt(args["endTime"], tzn, "endTime").astimezone(tz)
        elif all_day:
            span = max(1, (oe.date() - os.date()).days) if was_ad else 1
            e0 = datetime.combine(s0.date() + timedelta(days=span), time.min, tzinfo=tz)
        else:
            e0 = s0 + (oe - os)
    if all_day:
        if e0.date() <= s0.date():
            raise ToolError("endTime must be after startTime.")
        return s0.date().isoformat(), e0.date().isoformat()
    if e0 <= s0:
        raise ToolError("endTime must be after startTime.")
    return s0.replace(microsecond=0).isoformat(), e0.replace(microsecond=0).isoformat()


def _apply_rem(ev: CalendarEvent, args: dict[str, Any], *, create: bool) -> None:
    ud, raw = args.get("useDefaultReminders"), args.get("overrideReminders")
    ovr: list[dict[str, Any]] | None = None
    if raw is not None:
        ovr = []
        for r in raw:
            m, mins = r.get("method"), r.get("minutes")
            bad = (
                m not in {"email", "popup"}
                or not isinstance(mins, int)
                or isinstance(mins, bool)
                or mins < 0
            )
            if bad:
                raise ToolError(f"Invalid reminder: {r!r}")
            ovr.append({"method": m, "minutes": mins})
        if ud is True and ovr:
            raise ToolError("useDefaultReminders cannot be true when overrideReminders are set.")
    if create:
        ev.use_default_reminders = (not bool(ovr)) if ud is None else ud
        ev.override_reminders = list(ovr) if ovr else []
    elif ud is True or (ud is False and ovr is None):
        ev.use_default_reminders, ev.override_reminders = ud, []
    elif ovr is not None:
        ev.override_reminders = list(ovr)
        ev.use_default_reminders = False if ud is None else ud


def _merge_atts(
    world: WorkspaceState,
    cal: CalendarItem,
    cur: list[dict[str, Any]],
    args: dict[str, Any],
    *,
    create: bool,
) -> list[dict[str, Any]]:
    drop = {e.strip().lower() for e in (args.get("removedAttendeeEmails") or [])}
    by_em = {
        (a.get("email") or "").lower(): dict(a)
        for a in cur
        if (a.get("email") or "").lower() not in drop
    }
    for raw in args.get("attendees" if create else "addedAttendees") or []:
        em, st = (raw.get("email") or "").strip(), raw.get("responseStatus") or "needsAction"
        if not em or st not in (_RESPS | {"needsAction"}):
            raise ToolError(f"Invalid attendee: {raw!r}")
        ent = _strip({**raw, "email": em, "responseStatus": st})
        if "displayName" not in ent and (p := world.person_by_email(em)):
            ent["displayName"] = p.name
        k = em.lower()
        if k in by_em and "resource" in by_em[k]:
            ent["resource"] = by_em[k]["resource"]
        by_em[k] = {**by_em.get(k, {}), **ent}
    for re_em in args.get("attendeeEmails" if create else "addedAttendeeEmails") or []:
        if (em := re_em.strip()) and em.lower() not in by_em:
            p = world.person_by_email(em)
            dn = p.name if p else None
            by_em[em.lower()] = drop_none(
                {"email": em, "displayName": dn, "responseStatus": "needsAction"}
            )
    if create and cal.is_primary:
        me = world.self_person()
        mk = me.email.lower()
        if any(k != mk for k in by_em):
            base = by_em.get(
                mk, {"email": me.email, "displayName": me.name, "responseStatus": "accepted"}
            )
            by_em[mk] = {**base, "organizer": True, "self": True}
    return list(by_em.values())


def _linked_task(world: WorkspaceState, desc: str) -> str | None:
    for m in _TASK_RE.finditer(desc or ""):
        if m.group(1) in world.tasks.tasks:
            return m.group(1)
    return None


# --- 9 Official Calendar Tool Handlers ---


def list_calendars(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    ps = args.get("pageSize")
    if ps is not None and not 1 <= ps <= 250:
        raise ToolError("pageSize must be between 1 and 250.")
    cals = [
        c
        for c in world.calendar.calendars.values()
        if not c.is_directory_only and not c.hidden and c.access_role != "none"
    ]
    cals.sort(key=lambda c: (not c.is_primary, c.summary.lower(), c.id.lower()))
    page, nxt = paginate(
        cals, page_size=ps, page_token=args.get("pageToken"), default_size=100, max_size=250
    )
    items = []
    for c in page:
        row = {"id": c.id, "summary": c.summary, "timeZone": c.time_zone}
        if c.description:
            row["description"] = c.description
        items.append(row)
    return drop_none({"calendars": items, "nextPageToken": nxt})


def list_events(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    cal = _cal(world, args.get("calendarId"))
    tzn = args.get("timeZone") or cal.time_zone or world.account.timezone
    now_dt = parse_iso_dt(world.now_iso(), world.account.timezone).astimezone(_tz(tzn))
    s_dt = _dt(args["startTime"], tzn, "startTime") if args.get("startTime") else now_dt
    e_dt = _dt(args["endTime"], tzn, "endTime") if args.get("endTime") else s_dt + timedelta(days=7)
    if s_dt >= e_dt:
        raise ToolError("startTime must be less than endTime.")
    if (order := args.get("orderBy") or "default") not in _ORDER:
        raise ToolError(f"Invalid orderBy: {order!r}")
    if (ps := args.get("pageSize")) is not None and not 1 <= ps <= 250:
        raise ToolError("pageSize must be between 1 and 250.")
    raw_t = args.get("eventType") or args.get("eventTypeFilter")
    allowed = {_etype(t) for t in raw_t} if raw_t else set(_DEF_TYPES)
    if allowed - _TYPES:
        raise ToolError(f"Invalid eventType values: {sorted(allowed - _TYPES)}")
    terms = (args.get("fullText") or "").strip().lower().split()

    matched: list[tuple[CalendarEvent, bool, datetime]] = []
    for ev, inst in _collect(world, cal, s_dt, e_dt):
        if _etype(ev.event_type) not in allowed:
            continue
        if terms:
            if _masked(ev, cal, world):
                hay = "busy"
            else:
                att_s = " ".join(
                    f"{a.get('displayName', '')} {a.get('email', '')}" for a in ev.attendees
                )
                hay = f"{ev.summary} {ev.description} {ev.location} {att_s}".lower()
            if not all(t in hay for t in terms):
                continue
        matched.append((ev, inst, _bounds(ev, cal.time_zone)[0].astimezone(UTC)))

    if order == "startTimeDesc":
        matched.sort(key=lambda x: (-x[2].timestamp(), x[0].id))
    elif order == "lastModified":
        matched.sort(key=lambda x: (x[0].updated or x[0].created or "", x[0].id))
    else:
        matched.sort(key=lambda x: (x[2], x[0].id))
    page, nxt = paginate(
        matched, page_size=ps, page_token=args.get("pageToken"), default_size=100, max_size=250
    )
    upd = max(
        (
            e.updated
            for e in world.calendar.events.values()
            if e.calendar_id == cal.id and e.updated
        ),
        default=world.now_iso(),
    )
    return drop_none(
        {
            "summary": cal.summary,
            "description": cal.description or None,
            "timeZone": cal.time_zone,
            "updated": upd,
            "accessRole": cal.access_role,
            "defaultReminders": getattr(cal, "default_reminders", _DEF_REM),
            "events": [_ser_event(ev, cal, world, inst=i) for ev, i, _ in page],
            "nextPageToken": nxt,
        }
    )


def get_event(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    cal = _cal(world, args.get("calendarId"))
    ev, inst = _find(world, cal, args["eventId"])
    return _ser_event(ev, cal, world, inst=inst)


def search_events(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    q = args["query"]
    if not q.strip() or len(q.encode("utf-8")) > 10240:
        raise ToolError("query must be non-empty and at most 10240 UTF-8 bytes.")
    if (ps := args.get("pageSize")) is not None and ps <= 0:
        raise ToolError("pageSize must be positive.")
    size = 20 if ps is None else min(ps, 50)
    qh = hashlib.sha256(q.encode()).hexdigest()[:16]
    off = 0
    if tok := args.get("pageToken"):
        try:
            pad = tok + "=" * (-len(tok) % 4)
            pl = json.loads(base64.urlsafe_b64decode(pad.encode("ascii")).decode())
            if pl.get("qh") != qh or not isinstance(pl.get("o"), int) or pl["o"] < 0:
                raise ValueError
            off = pl["o"]
        except Exception as exc:
            raise ToolError("pageToken is invalid or does not match query.") from exc

    def _stem(t: str) -> str:
        for s in ("ing", "ed", "es", "s"):
            if len(t) > len(s) + 3 and t.endswith(s):
                return t[: -len(s)]
        return t

    cal = _cal(world, None)
    raw_t = _TOK_RE.findall(q.lower())
    q_toks, q_phr = [t for t in raw_t if t not in _STOP] or raw_t, q.strip().lower()
    now_u = parse_iso_dt(world.now_iso(), world.account.timezone).astimezone(UTC)
    scored: list[tuple[float, float, CalendarEvent]] = []
    for ev in world.calendar.events.values():
        if ev.calendar_id != cal.id or (ev.status or "confirmed").lower() == "cancelled":
            continue
        atts = " ".join(f"{a.get('displayName', '')} {a.get('email', '')}" for a in ev.attendees)
        files = " ".join(a.get("title", "") for a in ev.attachments)
        notes = (ev.conference_data or {}).get("joiningNotesText", "")
        flds = [
            (ev.summary or "", 4.0),
            (ev.location or "", 2.5),
            (ev.description or "", 2.0),
            (atts, 2.0),
            (files, 1.5),
            (notes, 1.0),
        ]
        full = " ".join(t for t, _ in flds).lower()
        score = 5.0 if len(q_phr) >= 3 and q_phr in full else 0.0
        hits = 0
        for qt in q_toks:
            qs, best = _stem(qt), 0.0
            for txt, w in flds:
                if not txt:
                    continue
                ftoks = _TOK_RE.findall(txt.lower())
                if qt in ftoks:
                    best = max(best, w)
                elif len(qs) >= 4 and any(_stem(ft) == qs or ft.startswith(qs) for ft in ftoks):
                    best = max(best, w * 0.7)
            if best > 0:
                hits += 1
                score += best
        if score > 0:
            score += 2.0 * (hits / len(q_toks)) if q_toks else 0.0
            prox = abs((_bounds(ev, cal.time_zone)[0].astimezone(UTC) - now_u).total_seconds())
            scored.append((score, prox, ev))

    scored.sort(key=lambda x: (-x[0], x[1], x[2].id))
    page = scored[off : off + size]
    nxt = None
    if off + len(page) < len(scored):
        raw = json.dumps({"o": off + len(page), "qh": qh}, separators=(",", ":")).encode()
        nxt = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return drop_none(
        {"events": [_ser_event(ev, cal, world) for _, _, ev in page], "nextPageToken": nxt}
    )


def create_event(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    cal = _cal(world, args.get("calendarId"), write=True)
    et, all_day = _etype(args.get("eventType")), bool(args.get("allDay", False))
    if et == "FROM_GMAIL":
        raise ToolError("Events with eventType FROM_GMAIL cannot be created.")
    _check_common(args, et, upd=False)
    if (wlp := args.get("workingLocationProperties")) is not None:
        if et != "WORKING_LOCATION":
            raise ToolError("workingLocationProperties requires eventType WORKING_LOCATION.")
        wt = wlp.get("type") or "HOME_OFFICE"
        wlp = {**wlp, "type": "HOME_OFFICE" if wt == "WORKING_LOCATION_TYPE_UNSPECIFIED" else wt}
        bad_wlp = (
            (wlp.get("customLocationLabel") and wlp.get("officeLocation"))
            or (wlp["type"] == "CUSTOM_LOCATION" and not wlp.get("customLocationLabel"))
            or (wlp["type"] == "OFFICE_LOCATION" and not wlp.get("officeLocation"))
        )
        if bad_wlp:
            raise ToolError(f"Invalid workingLocationProperties for {wlp['type']}.")
    rec = list(args.get("recurrenceData") or [])
    for ln in rec:
        if ln.upper().startswith(("RRULE:", "FREQ=")):
            _parse_rrule(ln)

    tzn = args.get("timeZone") or cal.time_zone or world.account.timezone
    s_str, e_str = _times(args, tzn, all_day)
    eid = world.id_mint.calendar_event_id(world.id_mint.next_key("cal_event"))
    now, me, desc = world.tick_iso(), world.self_person(), args.get("description") or ""
    ev = CalendarEvent(
        id=eid,
        calendar_id=cal.id,
        summary=args["summary"],
        start=s_str,
        end=e_str,
        description=desc,
        location=args.get("location") or "",
        all_day=all_day,
        time_zone=tzn,
        status="confirmed",
        event_type=et,
        organizer_email=me.email if cal.is_primary else cal.id,
        organizer_name=me.name if cal.is_primary else cal.summary,
        creator_email=me.email,
        attendees=_merge_atts(world, cal, [], args, create=True),
        recurrence=rec,
        attachments=list(args.get("attachments") or []),
        conference_data=_meet(world, eid, args),
        transparency=_transp(args.get("availability"), et),
        visibility=(args.get("visibility") or "default").lower(),
        color_id=args.get("colorId"),
        working_location_properties=wlp,
        task_id=_linked_task(world, desc) if et == "FOCUS_TIME" else None,
        created=now,
        updated=now,
        html_link=_html_link(eid, cal.id),
    )
    _apply_rem(ev, args, create=True)
    if args.get("guestPermissions"):
        ev.guest_permissions = _strip(args["guestPermissions"])
    world.calendar.events[eid] = ev
    return _ser_event(ev, cal, world)


def update_event(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    cal = _cal(world, args.get("calendarId"), write=True)
    ev, inst = _find(world, cal, args["eventId"], mat=True)
    et = _etype(ev.event_type)
    _check_common(args, et, upd=True)
    before = copy.deepcopy(ev)

    tzn = args.get("timeZone") or ev.time_zone or cal.time_zone or world.account.timezone
    os, oe = _bounds(ev, cal.time_zone)
    all_day = args.get("allDay", ev.all_day)
    if "startTime" in args or "endTime" in args:
        ev.start, ev.end = _times(args, tzn, all_day, (os, oe, ev.all_day))
        ev.all_day, ev.time_zone = all_day, tzn
    elif "timeZone" in args:
        ev.time_zone = tzn
        if not ev.all_day:
            tz = _tz(tzn)
            ev.start = os.astimezone(tz).replace(microsecond=0).isoformat()
            ev.end = oe.astimezone(tz).replace(microsecond=0).isoformat()

    for k, attr in (
        ("summary", "summary"),
        ("description", "description"),
        ("location", "location"),
        ("colorId", "color_id"),
    ):
        if k in args:
            setattr(ev, attr, args[k])
    if (
        "description" in args
        and et == "FOCUS_TIME"
        and (tid := _linked_task(world, ev.description))
    ):
        ev.task_id = tid
    if "visibility" in args:
        ev.visibility = args["visibility"].lower()
    if "availability" in args:
        ev.transparency = _transp(args["availability"], et)
    if any(args.get(k) for k in ("removedAttendeeEmails", "addedAttendees", "addedAttendeeEmails")):
        ev.attendees = _merge_atts(world, cal, ev.attendees, args, create=False)
    if drop_u := set(args.get("removedAttachmentFileUrls") or []):
        ev.attachments = [
            a for a in ev.attachments if (a.get("fileUrl") or a.get("file_url")) not in drop_u
        ]
    if added := args.get("addedAttachments"):
        by_u = {(a.get("fileUrl") or a.get("file_url")): a for a in ev.attachments}
        for att in added:
            if att["fileUrl"] in by_u:
                by_u[att["fileUrl"]].update(_strip(att))
            else:
                ev.attachments.append(_strip(att))
    if conf := _meet(world, ev.id, args):
        ev.conference_data = conf
    if "guestPermissions" in args:
        ev.guest_permissions = _strip(args["guestPermissions"])
    _apply_rem(ev, args, create=False)
    if ev != before:
        ev.updated = world.tick_iso()
    return _ser_event(ev, cal, world, inst=inst)


def delete_event(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    cal = _cal(world, args.get("calendarId"), write=True)
    ev, inst = _find(world, cal, args["eventId"], mat=True)
    if (ev.status or "confirmed").lower() != "cancelled":
        ev.status, ev.updated = "cancelled", world.tick_iso()
    return _ser_event(ev, cal, world, inst=inst)


def respond_to_event(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    if (st := args["responseStatus"]) not in _RESPS:
        raise ToolError(f"Invalid responseStatus: {st!r}.")
    cal = _cal(world, args.get("calendarId"), write=True)
    ev, inst = _find(world, cal, args["eventId"], mat=True)
    if (ev.status or "confirmed").lower() == "cancelled":
        raise ToolError("Cannot respond to a cancelled event.")
    targs = {cal.id.lower(), world.account.email.lower()}
    att = next(
        (a for a in ev.attendees if a.get("self") or (a.get("email") or "").lower() in targs), None
    )
    if att is None:
        raise ToolError(f"Current user is not an attendee of event {ev.id}.")
    before_att = copy.deepcopy(att)
    att.pop("response_status", None)
    att["responseStatus"] = st
    if "responseComment" in args:
        att["comment"] = args["responseComment"]
        if not att["comment"]:
            att.pop("comment", None)
    if att != before_att:
        ev.updated = world.tick_iso()
    return _ser_event(ev, cal, world, inst=inst)


def suggest_time(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    world = require_world(world)
    dur_min = 30 if args.get("durationMinutes") is None else args["durationMinutes"]
    if not args["attendeeEmails"] or dur_min <= 0:
        raise ToolError("attendeeEmails must be non-empty and durationMinutes positive.")
    tzn = args.get("timeZone") or world.account.timezone
    tz = _tz(tzn)
    s_dt = _dt(args["startTime"], tzn, "startTime").astimezone(tz)
    e_dt = _dt(args["endTime"], tzn, "endTime").astimezone(tz)
    if s_dt >= e_dt:
        raise ToolError("startTime must be less than endTime.")

    prefs = args.get("preferences") or {}
    ps = 5 if prefs.get("pageSize") is None else prefs["pageSize"]
    if ps <= 0:
        raise ToolError("preferences.pageSize must be positive.")

    def _hhmm(field: str, allow_24: bool) -> int:
        m = _HOUR_RE.match(prefs[field].strip())
        if not m or (int(m.group(1)) == 24 and (not allow_24 or int(m.group(2)) != 0)):
            raise ToolError(f"Invalid preferences.{field}: {prefs[field]!r}.")
        return int(m.group(1)) * 60 + int(m.group(2))

    no_wknd = bool(prefs.get("excludeWeekends", False))
    has_hrs = "startHour" in prefs or "endHour" in prefs
    s_min = _hhmm("startHour", False) if "startHour" in prefs else 0
    e_min = _hhmm("endHour", True) if "endHour" in prefs else 1440
    if s_min >= e_min:
        raise ToolError("preferences.startHour must be before preferences.endHour.")

    cals = {c.id.lower(): c for c in world.calendar.calendars.values() if c.access_role != "none"}
    seen, omitted, busy = set(), [], []
    for raw in args["attendeeEmails"]:
        if not (key := raw.strip().lower()) or key in seen:
            continue
        seen.add(key)
        if (cal := cals.get(key)) is None:
            omitted.append(raw)
            continue
        for ev, _ in _collect(world, cal, s_dt, e_dt):
            if (
                _etype(ev.event_type) in {"WORKING_LOCATION", "BIRTHDAY"}
                or _avail(ev) == "AVAILABILITY_FREE"
            ):
                continue
            att = next((a for a in ev.attendees if (a.get("email") or "").lower() == key), None)
            if att and (att.get("responseStatus") or att.get("response_status")) == "declined":
                continue
            es, ee = _bounds(ev, cal.time_zone)
            cs, ce = max(es.astimezone(tz), s_dt), min(ee.astimezone(tz), e_dt)
            if cs < ce:
                busy.append((cs, ce))

    merged: list[tuple[datetime, datetime]] = []
    for bs, be in sorted(busy):
        if merged and bs <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], be))
        else:
            merged.append((bs, be))

    wins: list[tuple[datetime, datetime]] = [] if (has_hrs or no_wknd) else [(s_dt, e_dt)]
    if has_hrs or no_wknd:
        cur = s_dt.date()
        while cur <= e_dt.date():
            if not (no_wknd and cur.weekday() >= 5):
                ws = max(datetime.combine(cur, time(*divmod(s_min, 60)), tzinfo=tz), s_dt)
                end_d = cur + timedelta(days=1) if e_min == 1440 else cur
                end_t = time.min if e_min == 1440 else time(*divmod(e_min, 60))
                we = min(datetime.combine(end_d, end_t, tzinfo=tz), e_dt)
                if ws < we:
                    if not has_hrs and wins and wins[-1][1] == ws:
                        wins[-1] = (wins[-1][0], we)
                    else:
                        wins.append((ws, we))
            cur += timedelta(days=1)

    def _slot(a: datetime, b: datetime) -> dict[str, Any]:
        return {
            "start": {"dateTime": a.replace(microsecond=0).isoformat(), "timeZone": tzn},
            "end": {"dateTime": b.replace(microsecond=0).isoformat(), "timeZone": tzn},
        }

    min_d, slots = timedelta(minutes=dur_min), []
    for ws, we in wins:
        cur_t = ws
        for bs, be in merged:
            if be <= cur_t:
                continue
            if bs >= we:
                break
            if bs - cur_t >= min_d:
                slots.append(_slot(cur_t, bs))
            cur_t = max(cur_t, be)
        if we - cur_t >= min_d:
            slots.append(_slot(cur_t, we))
        if len(slots) >= ps:
            break
    return {"timeSlots": slots[:ps], "omittedAttendees": omitted}


HANDLERS: dict[str, Handler] = {
    "list_events": list_events,
    "get_event": get_event,
    "list_calendars": list_calendars,
    "suggest_time": suggest_time,
    "create_event": create_event,
    "update_event": update_event,
    "delete_event": delete_event,
    "respond_to_event": respond_to_event,
    "search_events": search_events,
}
