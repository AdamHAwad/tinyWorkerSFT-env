"""Mock MCP handlers for the official Google Tasks MCP server (9 tools)."""

from __future__ import annotations

import base64
import calendar
import copy
import hashlib
import json
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tweval.mock._helpers import drop_none, format_iso_utc, parse_iso_dt, require_world
from tweval.mock.core import Handler, ToolError
from tweval.state import MIME_FOLDER, TaskRecord, WorkspaceState, file_view_url

DEFAULT_TASK_LIST_ID = "~default"
_MAX_TITLE_UTF16, _MAX_DESC_UTF16, _MAX_ATTACHMENTS, _MAX_PAGE_SIZE = 1024, 8192, 25, 100
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UTC_MIDNIGHT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T00:00:00(?:\.0+)?Z$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_DRIVE_HOSTS = frozenset({"docs.google.com", "drive.google.com"})
_DRIVE_PATH_RE = re.compile(
    r"/(?:file|document|spreadsheets|presentation|forms|drawings)/d/([A-Za-z0-9_-]+)"
    r"|/folders/([A-Za-z0-9_-]+)"
)
_SCHEDULE_KEYS = ("dailySchedule", "weeklySchedule", "monthlySchedule", "yearlySchedule")
_DOW = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
_DOW_TO_PY = {name: idx for idx, name in enumerate(_DOW)}
_VALID_WEEK_NUMS = frozenset({1, 2, 3, 4, -1})
_ATT_KEYS = frozenset({"driveAttachment", "fileUrl", "file_url", "fileId", "file_id"})


def _require_task(world: WorkspaceState, task_id: str) -> TaskRecord:
    record = world.tasks.tasks.get(task_id)
    if record is None:
        raise ToolError(f"Task not found: {task_id}")
    return record


def _parse_date(value: str, field: str) -> date:
    if not _DATE_RE.match(value):
        raise ToolError(f"Invalid {field}: expected YYYY-MM-DD, got {value!r}.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(f"Invalid {field}: {value!r}.") from exc


def _validate_tz(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ToolError(f"Invalid timeZone: {tz_name!r}.") from exc


def _validate_core_fields(
    *,
    title: str | None = None,
    description: str | None = None,
    sched_date: str | None = None,
    sched_time: str | None = None,
    deadline: str | None = None,
    tz_name: str | None = None,
    is_recurring: bool = False,
) -> None:
    if title is not None and len(title.encode("utf-16-le")) // 2 > _MAX_TITLE_UTF16:
        raise ToolError(f"title exceeds {_MAX_TITLE_UTF16} UTF-16 code units.")
    if description is not None and len(description.encode("utf-16-le")) // 2 > _MAX_DESC_UTF16:
        raise ToolError(f"description exceeds {_MAX_DESC_UTF16} UTF-16 code units.")
    if tz_name:
        _validate_tz(tz_name)
    if sched_date:
        _parse_date(sched_date, "scheduledDate")
    if sched_time:
        if not sched_date:
            raise ToolError("scheduledTime requires scheduledDate.")
        if not _TIME_RE.match(sched_time):
            raise ToolError(f"Invalid scheduledTime: expected HH:MM:SS, got {sched_time!r}.")
        try:
            time.fromisoformat(sched_time)
        except ValueError as exc:
            raise ToolError(f"Invalid scheduledTime: {sched_time!r}.") from exc
    if deadline:
        if is_recurring:
            raise ToolError("Recurring tasks cannot have a deadlineDate.")
        _parse_date(deadline, "deadlineDate")


def _split_due(record: TaskRecord) -> tuple[str | None, str | None]:
    if not record.due:
        return None, None
    raw = record.due.strip()
    if _DATE_RE.match(raw) or "T" not in raw or _UTC_MIDNIGHT_RE.match(raw):
        return raw[:10], None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is not None:
        dt = dt.astimezone(ZoneInfo(record.time_zone or "UTC"))
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")


def _load_rule(record: TaskRecord) -> dict[str, Any] | None:
    raw = record.recurrence_rule
    if not raw:
        return None
    if isinstance(raw, dict):
        return copy.deepcopy(raw)
    text = raw.strip()
    if text.startswith("{"):
        return json.loads(text)
    parts = dict(p.split("=", 1) for p in text.removeprefix("RRULE:").split(";") if "=" in p)
    rule: dict[str, Any] = {}
    if "INTERVAL" in parts:
        rule["interval"] = int(parts["INTERVAL"])
    if "COUNT" in parts:
        rule["countLimit"] = int(parts["COUNT"])
    elif "UNTIL" in parts:
        u = parts["UNTIL"][:8]
        rule["endDate"] = f"{u[:4]}-{u[4:6]}-{u[6:8]}"
    freq = parts.get("FREQ", "DAILY").upper()
    if freq == "WEEKLY":
        byday = {d[:2]: d for d in _DOW}
        days = [byday[d[-2:]] for d in parts.get("BYDAY", "MO").split(",") if d[-2:] in byday]
        rule["weeklySchedule"] = {"daysOfWeek": days or ["MONDAY"]}
    elif freq == "MONTHLY":
        rule["monthlySchedule"] = {"dayOfMonth": int(parts.get("BYMONTHDAY", "1"))}
    elif freq == "YEARLY":
        rule["yearlySchedule"] = {}
    else:
        rule["dailySchedule"] = {}
    return rule


def _validate_rule(raw: dict[str, Any]) -> dict[str, Any]:
    rule = copy.deepcopy(raw)
    if sum(k in rule for k in _SCHEDULE_KEYS) != 1:
        raise ToolError("recurrenceRule must specify exactly one schedule type.")
    if "countLimit" in rule and "endDate" in rule:
        raise ToolError("recurrenceRule cannot specify both countLimit and endDate.")
    for key in ("interval", "countLimit"):
        if key in rule and rule[key] < 1:
            raise ToolError(f"recurrenceRule.{key} must be >= 1.")
    if "endDate" in rule:
        _parse_date(rule["endDate"], "recurrenceRule.endDate")
    if "weeklySchedule" in rule:
        days = rule["weeklySchedule"].get("daysOfWeek") or []
        if not days or any(d not in _DOW_TO_PY for d in days):
            raise ToolError("weeklySchedule.daysOfWeek must contain valid weekdays.")
    elif "monthlySchedule" in rule:
        ms = rule["monthlySchedule"]
        if ("dayOfMonth" in ms) == ("monthlyDayOfWeek" in ms):
            raise ToolError("monthlySchedule must set dayOfMonth or monthlyDayOfWeek, not both.")
        if "dayOfMonth" in ms:
            if ms["dayOfMonth"] != -1 and not 1 <= ms["dayOfMonth"] <= 31:
                raise ToolError("monthlySchedule.dayOfMonth must be 1..31 or -1.")
        else:
            mdow = ms["monthlyDayOfWeek"]
            if (
                mdow.get("dayOfWeek") not in _DOW_TO_PY
                or mdow.get("weekNumber") not in _VALID_WEEK_NUMS
            ):
                raise ToolError("Invalid monthlyDayOfWeek specification.")
    return rule


def _next_occurrence(cur: date, rule: dict[str, Any]) -> date | None:
    if rule.get("countLimit") == 1:
        return None
    iv = rule.get("interval", 1)
    if "dailySchedule" in rule:
        cand = cur + timedelta(days=iv)
    elif "weeklySchedule" in rule:
        days = sorted({_DOW_TO_PY[d] for d in rule["weeklySchedule"]["daysOfWeek"]})
        later = [d for d in days if d > cur.weekday()]
        cand = cur + timedelta(days=(later[0] if later else 7 * iv + days[0]) - cur.weekday())
    elif "monthlySchedule" in rule:
        y, m0 = divmod(cur.year * 12 + cur.month - 1 + iv, 12)
        m, last = m0 + 1, calendar.monthrange(y, m0 + 1)[1]
        ms = rule["monthlySchedule"]
        if "dayOfMonth" in ms:
            day = last if ms["dayOfMonth"] == -1 else min(ms["dayOfMonth"], last)
        else:
            wd = _DOW_TO_PY[ms["monthlyDayOfWeek"]["dayOfWeek"]]
            hits = [d for d in range(1, last + 1) if date(y, m, d).weekday() == wd]
            wn = ms["monthlyDayOfWeek"]["weekNumber"]
            day = hits[-1] if wn == -1 else hits[wn - 1]
        cand = date(y, m, day)
    else:
        y = cur.year + iv
        cand = date(y, cur.month, min(cur.day, calendar.monthrange(y, cur.month)[1]))
    return None if ("endDate" in rule and cand > date.fromisoformat(rule["endDate"])) else cand


def _lookup_drive_file(world: WorkspaceState, file_url: str) -> Any:
    parsed = urlparse(file_url)
    m = _DRIVE_PATH_RE.search(parsed.path)
    fid = (m.group(1) or m.group(2)) if m else (parse_qs(parsed.query).get("id") or [None])[0]
    if fid and fid in world.drive.files:
        return world.drive.files[fid]
    return next(
        (f for f in world.drive.files.values() if file_view_url(f.id, f.mime_type) == file_url),
        None,
    )


def _resolve_attachment(
    world: WorkspaceState, task_id: str, raw: dict[str, Any], key: str
) -> dict[str, Any]:
    da = raw.get("driveAttachment")
    if not isinstance(da, dict) or not da.get("fileUrl"):
        raise ToolError("Attachment must include driveAttachment.fileUrl.")
    url = str(da["fileUrl"]).strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in _DRIVE_HOSTS:
        raise ToolError(f"Attachment URL must be docs.google.com or drive.google.com: {url}")
    if "/folders/" in parsed.path:
        raise ToolError(f"Drive folders are not supported as task attachments: {url}")
    df = _lookup_drive_file(world, url)
    if df is None or not df.is_accessible or df.trashed:
        raise ToolError(f"Drive file not found for attachment URL: {url}")
    if df.mime_type == MIME_FOLDER:
        raise ToolError(f"Drive folders are not supported as task attachments: {url}")
    return {
        "attachmentId": world.id_mint.etag(f"task_att:{task_id}:{key}")[:16],
        "driveAttachment": drop_none({"fileUrl": url, "mimeType": df.mime_type or None}),
    }


def _get_attachments(world: WorkspaceState, record: TaskRecord) -> list[dict[str, Any]]:
    items = [e for e in record.links if isinstance(e, dict) and e.keys() & _ATT_KEYS] or (
        [record.drive_attachment] if record.drive_attachment else []
    )
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        inner = item.get("driveAttachment", item)
        url = inner.get("fileUrl") or inner.get("file_url") or ""
        mime = inner.get("mimeType") or inner.get("mime_type")
        if not url and (fid := inner.get("fileId") or inner.get("file_id")):
            found = world.drive.files.get(fid)
            if found is not None:
                url = file_view_url(found.id, found.mime_type)
                mime = mime or found.mime_type
        if not mime and url:
            found = _lookup_drive_file(world, url)
            mime = found.mime_type if found is not None else None
        aid = item.get("attachmentId") or world.id_mint.etag(f"task_att:{record.id}:s:{idx}")[:16]
        out.append(
            {
                "attachmentId": aid,
                "driveAttachment": drop_none({"fileUrl": url, "mimeType": mime or None}),
            }
        )
    return out


def _set_attachments(record: TaskRecord, attachments: list[dict[str, Any]]) -> None:
    record.links = [
        e for e in record.links if not (isinstance(e, dict) and e.keys() & _ATT_KEYS)
    ] + copy.deepcopy(attachments)
    record.drive_attachment = (
        copy.deepcopy(attachments[0]["driveAttachment"]) if attachments else None
    )


def _open_positions(world: WorkspaceState) -> dict[str, int]:
    groups: dict[tuple[str, str | None], list[tuple[tuple[int, Any], int, str]]] = {}
    for idx, t in enumerate(world.tasks.tasks.values()):
        if t.deleted or t.status.upper() == "COMPLETED":
            continue
        p = str(t.position).strip()
        groups.setdefault((t.task_list_id, t.parent_task_id), []).append(
            ((0, int(p)) if p.isdigit() else (1, p), idx, t.id)
        )
    return {
        tid: rank for items in groups.values() for rank, (_, _, tid) in enumerate(sorted(items))
    }


def _serialize_task(
    world: WorkspaceState,
    record: TaskRecord,
    *,
    include_order: bool = False,
    position: int | None = None,
) -> dict[str, Any]:
    completed = record.status.upper() == "COMPLETED"
    sd, st = _split_due(record)
    surface = (record.assignment_info or {}).get("surfaceType") or (
        record.assignment_info or {}
    ).get("surface_type")
    out: dict[str, Any] = {
        "id": record.id,
        "taskListId": record.task_list_id,
        "title": record.title or None,
        "description": record.notes or None,
        "completed": completed,
        "deleted": bool(record.deleted),
        "scheduledDate": sd,
        "scheduledTime": st if sd else None,
        "deadlineDate": record.deadline.strip()[:10] if record.deadline else None,
        "timeZone": record.time_zone or "UTC",
        "recurrenceRule": _load_rule(record),
        "attachments": _get_attachments(world, record) or None,
        "assignmentInfo": {"surfaceType": surface} if surface else None,
        "link": f"https://tasks.google.com/task/{record.id}",
        "lastModified": format_iso_utc(parse_iso_dt(record.updated or world.now_iso(), "UTC")),
    }
    if include_order and not completed and not record.deleted:
        out["parentTaskId"], out["position"] = record.parent_task_id, position
    return drop_none(out)


def _cursor(
    filt: dict[str, Any], page_size: int, token: str | None = None, next_offset: int | None = None
) -> tuple[int, str | None]:
    fp = hashlib.sha256(
        json.dumps({"f": filt, "s": page_size}, sort_keys=True).encode()
    ).hexdigest()[:12]
    if next_offset is not None:
        raw = json.dumps({"o": next_offset, "fp": fp}, separators=(",", ":")).encode()
        return 0, base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if not token:
        return 0, None
    try:
        payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode())
        offset = int(payload["o"])
        if offset < 0:
            raise ValueError("negative")
    except Exception as exc:
        raise ToolError(f"Invalid pageToken: {token!r}") from exc
    if payload.get("fp") != fp:
        raise ToolError("pageToken does not match the request parameters.")
    return offset, None


def list_task_lists(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    page_size = _MAX_PAGE_SIZE if args.get("pageSize") is None else int(args["pageSize"])
    if page_size < 1:
        raise ToolError("pageSize must be at least 1.")
    ordered = sorted(
        w.tasks.task_lists.values(),
        key=lambda tl: 0 if tl.id == DEFAULT_TASK_LIST_ID or tl.is_default else 1,
    )
    return {
        "taskLists": [
            {
                "id": tl.id,
                "title": tl.title,
                "lastModified": format_iso_utc(parse_iso_dt(tl.updated or w.now_iso(), "UTC")),
            }
            for tl in ordered[:page_size]
        ],
        "hasMoreItems": len(ordered) > page_size,
    }


def list_tasks(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    page_size = _MAX_PAGE_SIZE if args.get("pageSize") is None else int(args["pageSize"])
    if not 1 <= page_size <= _MAX_PAGE_SIZE:
        raise ToolError(f"pageSize must be between 1 and {_MAX_PAGE_SIZE}.")
    filt = args.get("filter") or {}
    list_id = filt.get("taskListId") or None
    if list_id and list_id not in w.tasks.task_lists:
        raise ToolError(f"Task list not found: {list_id}")

    tf = filt.get("timeFilter")
    tf_prop = tf_start = tf_end = tf_tz = None
    if tf is not None:
        tf_prop = tf.get("property")
        if tf_prop not in {"SCHEDULED_TIME", "COMPLETED_TIME"}:
            raise ToolError(f"Invalid timeFilter.property: {tf_prop!r}.")
        tf_start = (
            _parse_date(tf["startDate"], "timeFilter.startDate") if tf.get("startDate") else None
        )
        tf_end = _parse_date(tf["endDate"], "timeFilter.endDate") if tf.get("endDate") else None
        if tf_start and tf_end and tf_start > tf_end:
            raise ToolError("timeFilter.startDate cannot be after endDate.")
        if tf_prop == "COMPLETED_TIME":
            tf_tz = _validate_tz(tf.get("timeZone") or w.account.timezone or "UTC")

    raw_state = filt.get("state")
    if raw_state == "STATE_UNSPECIFIED":
        raise ToolError("filter.state cannot be STATE_UNSPECIFIED.")
    state = raw_state or ("COMPLETED" if tf_prop == "COMPLETED_TIME" else "UNCOMPLETED")
    if state == "UNCOMPLETED" and tf_prop == "COMPLETED_TIME":
        raise ToolError("filter.state UNCOMPLETED cannot be combined with COMPLETED_TIME.")

    include_deleted = bool(filt.get("includeDeleted", False))
    offset, _ = _cursor(filt, page_size, token=args.get("pageToken"))
    positions = _open_positions(w)
    matched: list[TaskRecord] = []
    for task in w.tasks.tasks.values():
        comp = task.status.upper() == "COMPLETED"
        if (
            (list_id and task.task_list_id != list_id)
            or (task.deleted and not include_deleted)
            or (state == "UNCOMPLETED" and comp)
            or (state == "COMPLETED" and not comp)
        ):
            continue
        if tf_prop:
            if tf_prop == "SCHEDULED_TIME":
                sd, _ = _split_due(task)
                day = date.fromisoformat(sd) if sd else None
            else:
                day = (
                    parse_iso_dt(task.completed_at, "UTC").astimezone(tf_tz).date()
                    if (comp and task.completed_at and tf_tz)
                    else None
                )
            if day is None or (tf_start and day < tf_start) or (tf_end and day > tf_end):
                continue
        matched.append(task)

    page = matched[offset : offset + page_size]
    next_token = (
        _cursor(filt, page_size, next_offset=offset + len(page))[1]
        if offset + len(page) < len(matched)
        else None
    )
    return drop_none(
        {
            "tasks": [
                _serialize_task(w, t, include_order=True, position=positions.get(t.id))
                for t in page
            ],
            "nextPageToken": next_token,
        }
    )


def get_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    return _serialize_task(w, _require_task(w, args["taskId"]))


def create_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    list_id = args.get("taskListId") or DEFAULT_TASK_LIST_ID
    if list_id not in w.tasks.task_lists:
        raise ToolError(f"Task list not found: {list_id}")
    title, desc = args.get("title") or "", args.get("description") or ""
    sd, st = args.get("scheduledDate") or None, args.get("scheduledTime") or None
    dd, raw_atts, raw_rule = (
        args.get("deadlineDate") or None,
        args.get("attachments") or [],
        args.get("recurrenceRule"),
    )
    if not (title or desc or sd or dd or raw_atts):
        raise ToolError(
            "At least one of title, description, scheduledDate, deadlineDate, or attachments must be set."
        )
    tz_name = args.get("timeZone") or "UTC"
    _validate_core_fields(
        title=title,
        description=desc,
        sched_date=sd,
        sched_time=st,
        deadline=dd,
        tz_name=tz_name,
        is_recurring=raw_rule is not None,
    )
    rule = None
    if raw_rule is not None:
        if not sd:
            raise ToolError("Recurring tasks require a scheduledDate.")
        rule = _validate_rule(raw_rule)
    if len(raw_atts) > _MAX_ATTACHMENTS:
        raise ToolError(f"At most {_MAX_ATTACHMENTS} attachments are allowed.")

    task_id = w.id_mint.task_id(w.id_mint.next_key("task"))
    attachments = [_resolve_attachment(w, task_id, a, f"c{i}") for i, a in enumerate(raw_atts)]
    sibs = [
        t
        for t in w.tasks.tasks.values()
        if not t.deleted
        and t.status.upper() != "COMPLETED"
        and t.task_list_id == list_id
        and not t.parent_task_id
    ]
    next_pos = max((int(str(t.position)) + 1 for t in sibs if str(t.position).isdigit()), default=0)
    now = w.tick_iso()
    record = TaskRecord(
        id=task_id,
        task_list_id=list_id,
        title=title,
        notes=desc,
        due=f"{sd}T{st}" if (sd and st) else sd,
        deadline=dd,
        position=f"{max(next_pos, len(sibs)):020d}",
        time_zone=tz_name,
        recurrence_rule=json.dumps(rule, separators=(",", ":"), sort_keys=True) if rule else None,
        updated=now,
    )
    if attachments:
        _set_attachments(record, attachments)
    w.tasks.tasks[task_id] = record
    w.tasks.task_lists[list_id].updated = now
    return _serialize_task(w, record)


def update_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    record = _require_task(w, args["taskId"])
    existing_rule = _load_rule(record)
    is_rec, update_series = existing_rule is not None, bool(args.get("updateSeries", False))
    if update_series:
        if record.status.upper() == "COMPLETED":
            raise ToolError("updateSeries cannot be true for a completed task.")
        if {"deadlineDate", "addedAttachments", "removedAttachmentIds"} & args.keys():
            raise ToolError(
                "deadlineDate and attachments cannot be updated when updateSeries is true."
            )
    new_rule = existing_rule
    if "recurrenceRule" in args:
        if not is_rec:
            raise ToolError("An existing non-recurring task cannot be made recurring.")
        if not update_series:
            raise ToolError("Updating recurrenceRule requires updateSeries=true.")
        new_rule = _validate_rule(args["recurrenceRule"])

    new_date, new_time = _split_due(record)
    if "scheduledDate" in args:
        if args["scheduledDate"] == "":
            if is_rec:
                raise ToolError("Cannot clear scheduledDate on a recurring task.")
            new_date, new_time = None, None
        else:
            parsed_sd = _parse_date(args["scheduledDate"], "scheduledDate")
            if update_series and new_rule and "weeklySchedule" in new_rule:
                days = new_rule["weeklySchedule"]["daysOfWeek"]
                if len(days) > 1 and _DOW[parsed_sd.weekday()] not in days:
                    raise ToolError(
                        f"scheduledDate {args['scheduledDate']} must fall on one of the recurrence days."
                    )
            new_date = args["scheduledDate"]
    if "scheduledTime" in args:
        new_time = None if args["scheduledTime"] == "" else args["scheduledTime"]
    new_deadline = record.deadline.strip()[:10] if record.deadline else None
    if "deadlineDate" in args:
        new_deadline = None if args["deadlineDate"] == "" else args["deadlineDate"]
    new_tz = args["timeZone"] if args.get("timeZone") else (record.time_zone or "UTC")
    _validate_core_fields(
        title=args.get("title"),
        description=args.get("description"),
        sched_date=new_date,
        sched_time=new_time,
        deadline=new_deadline,
        tz_name=new_tz,
        is_recurring=is_rec,
    )

    atts_changed = "addedAttachments" in args or "removedAttachmentIds" in args
    final_atts: list[dict[str, Any]] = []
    if atts_changed:
        drop_ids = set(args.get("removedAttachmentIds") or [])
        kept = [a for a in _get_attachments(w, record) if a["attachmentId"] not in drop_ids]
        added = [
            _resolve_attachment(w, record.id, a, w.id_mint.next_key("task_att"))
            for a in (args.get("addedAttachments") or [])
        ]
        final_atts = kept + added
        if len(final_atts) > _MAX_ATTACHMENTS:
            raise ToolError(f"At most {_MAX_ATTACHMENTS} attachments are allowed.")

    before = (
        record.title,
        record.notes,
        record.due,
        record.deadline,
        record.time_zone,
        record.recurrence_rule,
        copy.deepcopy(record.links),
        copy.deepcopy(record.drive_attachment),
    )
    if "title" in args:
        record.title = args["title"]
    if "description" in args:
        record.notes = args["description"]
    record.due = f"{new_date}T{new_time}" if (new_date and new_time) else new_date
    record.deadline, record.time_zone = new_deadline, new_tz
    if "recurrenceRule" in args and new_rule is not None:
        record.recurrence_rule = json.dumps(new_rule, separators=(",", ":"), sort_keys=True)
    if atts_changed:
        _set_attachments(record, final_atts)
    after = (
        record.title,
        record.notes,
        record.due,
        record.deadline,
        record.time_zone,
        record.recurrence_rule,
        record.links,
        record.drive_attachment,
    )
    if after != before:
        now = w.tick_iso()
        record.updated = now
        if record.task_list_id in w.tasks.task_lists:
            w.tasks.task_lists[record.task_list_id].updated = now
    return _serialize_task(w, record)


def delete_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    record = _require_task(w, args["taskId"])
    del_series, is_rec = bool(args.get("deleteSeries", False)), _load_rule(record) is not None
    if record.deleted:
        if del_series and is_rec and not record.hidden:
            record.hidden, record.updated = True, w.tick_iso()
        return _serialize_task(w, record)
    record.deleted, record.updated = True, w.tick_iso()
    if del_series and is_rec:
        record.hidden = True
    return _serialize_task(w, record)


def undelete_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    record = _require_task(w, args["taskId"])
    if not record.deleted:
        return _serialize_task(w, record)
    if record.assignment_info:
        raise ToolError("Shared tasks cannot be restored.")
    if record.hidden and _load_rule(record) is not None:
        raise ToolError("Cannot restore a task whose recurrence series was deleted.")
    if record.task_list_id not in w.tasks.task_lists:
        raise ToolError("Cannot restore a task belonging to a deleted task list.")
    record.deleted, record.updated = False, w.tick_iso()
    return _serialize_task(w, record)


def complete_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    record = _require_task(w, args["taskId"])
    if record.status.upper() == "COMPLETED":
        return _serialize_task(w, record)
    now = w.tick_iso()
    record.status, record.completed_at, record.updated = "COMPLETED", now, now
    rule, (sd, st) = _load_rule(record), _split_due(record)
    if rule is not None and sd:
        next_day = _next_occurrence(date.fromisoformat(sd), rule)
        if next_day is not None:
            next_rule = copy.deepcopy(rule)
            if "countLimit" in next_rule:
                next_rule["countLimit"] -= 1
            nid = w.id_mint.task_id(w.id_mint.next_key("task"))
            nxt = copy.deepcopy(record)
            nxt.id, nxt.status, nxt.completed_at, nxt.updated = nid, "NEEDS_ACTION", None, now
            nxt.due = f"{next_day.isoformat()}T{st}" if st else next_day.isoformat()
            nxt.recurrence_rule = json.dumps(next_rule, separators=(",", ":"), sort_keys=True)
            atts = _get_attachments(w, record)
            if atts:
                _set_attachments(
                    nxt,
                    [
                        {
                            "attachmentId": w.id_mint.etag(f"task_att:{nid}:r{i}")[:16],
                            "driveAttachment": a["driveAttachment"],
                        }
                        for i, a in enumerate(atts)
                    ],
                )
            w.tasks.tasks[nid] = nxt
    return _serialize_task(w, record)


def uncomplete_task(world: Any, args: dict[str, Any]) -> dict[str, Any]:
    w = require_world(world)
    record = _require_task(w, args["taskId"])
    if record.status.upper() != "COMPLETED":
        return _serialize_task(w, record)
    record.status, record.completed_at, record.updated = "NEEDS_ACTION", None, w.tick_iso()
    return _serialize_task(w, record)


HANDLERS: dict[str, Handler] = {
    "list_task_lists": list_task_lists,
    "list_tasks": list_tasks,
    "get_task": get_task,
    "create_task": create_task,
    "update_task": update_task,
    "delete_task": delete_task,
    "undelete_task": undelete_task,
    "complete_task": complete_task,
    "uncomplete_task": uncomplete_task,
}
