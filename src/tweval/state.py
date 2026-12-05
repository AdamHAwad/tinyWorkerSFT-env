"""Unified in-memory Google Workspace state model shared by all 9 mock servers.

Every service reads and mutates the same `WorkspaceState` per episode so cross-service
operations (Drive <-> Docs/Sheets/Slides, Calendar <-> Tasks, People <-> Chat/Gmail/Drive)
stay automatically consistent. `snapshot()` produces a deterministic JSON-serializable view
of all mutable state for Turn-1 guards, lookup immutability checks, and state-diff verifiers.
"""

from __future__ import annotations

import base64
import copy
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from tweval.ids import IdMint

MIME_DOC = "application/vnd.google-apps.document"
MIME_SHEET = "application/vnd.google-apps.spreadsheet"
MIME_SLIDES = "application/vnd.google-apps.presentation"
MIME_FOLDER = "application/vnd.google-apps.folder"


def _to_jsonable(value: Any) -> Any:
    """Convert dataclasses, bytes, sets, and tuples into canonical JSON-compatible structures."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, bytes):
        return {"__bytes_b64__": base64.b64encode(value).decode("ascii")}
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _to_jsonable(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {
            str(k): _to_jsonable(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, set):
        return sorted(_to_jsonable(item) for item in value)
    return str(value)


def _from_jsonable(hint: Any, value: Any) -> Any:
    """Reconstruct typed WorkspaceState dataclasses and bytes from a JSON snapshot."""
    if value is None:
        return None
    if isinstance(value, dict) and set(value.keys()) == {"__bytes_b64__"}:
        return base64.b64decode(value["__bytes_b64__"])
    origin = get_origin(hint)
    if origin is Union or str(origin) == "types.UnionType":
        for arm in get_args(hint):
            if arm is type(None):
                continue
            return _from_jsonable(arm, value)
    if origin is Literal or hint is Any:
        return copy.deepcopy(value)
    if hint is bytes:
        return base64.b64decode(value["__bytes_b64__"]) if isinstance(value, dict) else bytes(value)
    if origin is list:
        elem_hint = get_args(hint)[0] if get_args(hint) else Any
        return [_from_jsonable(elem_hint, item) for item in value]
    if origin is dict:
        val_hint = get_args(hint)[1] if len(get_args(hint)) > 1 else Any
        return {k: _from_jsonable(val_hint, v) for k, v in value.items()}
    if isinstance(hint, type) and is_dataclass(hint):
        hints = get_type_hints(hint)
        kwargs = {
            f.name: _from_jsonable(hints.get(f.name, Any), value[f.name])
            for f in fields(hint)
            if f.name in value
        }
        return hint(**kwargs)
    return copy.deepcopy(value)


BOOKKEEPING_FIELDS: frozenset[str] = frozenset(
    {
        "updated",
        "history_id",
        "etag",
        "modified_time",
        "revisionId",
        "last_active_time",
        "last_modifying_user_email",
        "last_modifying_user_name",
    }
)


def _strip_bookkeeping(value: Any, *, key_name: str = "") -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if k in BOOKKEEPING_FIELDS:
                continue
            if k == "label_ids" and isinstance(v, list):
                out[k] = sorted(set(v))
            else:
                out[k] = _strip_bookkeeping(v, key_name=k)
        return out
    if isinstance(value, list):
        return [_strip_bookkeeping(item, key_name=key_name) for item in value]
    return copy.deepcopy(value)


def user_visible_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """Return a canonical view of a snapshot with bookkeeping metadata stripped and label sets sorted."""
    return _strip_bookkeeping(snap)


def diff_snapshots(before: Any, after: Any, path: str = "") -> dict[str, dict[str, Any]]:
    """Return a flat map of changed JSON paths between two state snapshots."""
    changes: dict[str, dict[str, Any]] = {}
    if before == after:
        return changes
    if isinstance(before, dict) and isinstance(after, dict):
        all_keys = sorted(set(before.keys()) | set(after.keys()))
        for key in all_keys:
            sub_path = f"{path}.{key}" if path else key
            if key not in before:
                changes[sub_path] = {"kind": "added", "after": after[key]}
            elif key not in after:
                changes[sub_path] = {"kind": "removed", "before": before[key]}
            else:
                changes.update(diff_snapshots(before[key], after[key], sub_path))
        return changes
    changes[path or "$"] = {"kind": "changed", "before": before, "after": after}
    return changes


@dataclass
class AccountProfile:
    persona: str
    name: str
    email: str
    timezone: str
    now_iso: str
    world_seed: str
    account_type: Literal["workspace", "personal"] = "workspace"
    domain: str | None = None
    locale: str = "en-US"


@dataclass
class PersonRecord:
    email: str
    name: str
    chat_user_id: str
    user_type: Literal["HUMAN", "BOT"] = "HUMAN"
    is_self: bool = False
    directory_source: Literal["DOMAIN_PROFILE", "DOMAIN_CONTACT"] | None = None
    in_personal_contacts: bool = False
    department: str | None = None
    role: str | None = None
    phone: str | None = None


# --- Unified Drive / Docs / Sheets / Slides ---


@dataclass
class DrivePermission:
    id: str
    role: str
    type: str
    email_address: str | None = None
    display_name: str | None = None
    domain: str | None = None
    allow_file_discovery: bool | None = None


@dataclass
class DriveCommentReply:
    id: str
    author_email: str
    author_name: str
    content: str
    created_time: str
    modified_time: str
    action: str | None = None


@dataclass
class DriveCommentThread:
    id: str
    author_email: str
    author_name: str
    content: str
    created_time: str
    modified_time: str
    status: str = "OPEN"
    quoted_content: str | None = None
    anchor: str | None = None
    assignee_email: str | None = None
    replies: list[DriveCommentReply] = field(default_factory=list)


@dataclass
class DriveRevision:
    id: str
    modified_time: str
    modifier_email: str
    modifier_name: str
    mime_type: str
    file_size: int = 0
    keep_forever: bool = False
    blob_bytes: bytes | None = None
    doc_snapshot: dict[str, Any] | None = None
    sheet_snapshot: dict[str, Any] | None = None
    slides_snapshot: dict[str, Any] | None = None


@dataclass
class WorkspaceFile:
    id: str
    title: str
    mime_type: str
    owner_email: str
    created_time: str
    modified_time: str
    last_modifying_user_email: str
    last_modifying_user_name: str
    etag: str
    parent_ids: list[str] = field(default_factory=list)
    trashed: bool = False
    starred: bool = False
    shared_with_me: bool = False
    read_only: bool = False
    read_only_reason: str | None = None
    shared_drive_id: str | None = None
    description: str = ""
    is_accessible: bool = True
    published: bool = False
    published_auto: bool = False
    published_outside_domain: bool = False
    published_url: str | None = None
    permissions: list[DrivePermission] = field(default_factory=list)
    revisions: list[DriveRevision] = field(default_factory=list)
    comment_threads: list[DriveCommentThread] = field(default_factory=list)
    blob_bytes: bytes | None = None
    doc_state: dict[str, Any] | None = None
    sheet_state: dict[str, Any] | None = None
    slides_state: dict[str, Any] | None = None


@dataclass
class AccessRequestRecord:
    file_id: str
    requester_email: str
    role: str
    requested_time: str
    message: str | None = None


@dataclass
class DriveState:
    root_folder_id: str
    files: dict[str, WorkspaceFile] = field(default_factory=dict)
    access_requests: list[AccessRequestRecord] = field(default_factory=list)
    shared_drives: dict[str, Any] = field(default_factory=dict)


# --- Gmail ---


@dataclass
class GmailLabel:
    id: str
    name: str
    type: Literal["SYSTEM", "USER"] = "USER"
    message_list_visibility: str = "SHOW"
    label_list_visibility: str = "LABEL_SHOW"
    color_text: str | None = None
    color_bg: str | None = None


@dataclass
class GmailAttachment:
    attachment_id: str
    filename: str
    mime_type: str
    size: int
    data_b64: str = ""
    drive_file_id: str | None = None


@dataclass
class GmailMessage:
    id: str
    thread_id: str
    sender: str
    to: list[str]
    subject: str
    date: str
    internal_date_ms: int
    body_text: str
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    body_html: str | None = None
    label_ids: list[str] = field(default_factory=list)
    attachments: list[GmailAttachment] = field(default_factory=list)
    snippet: str = ""
    message_id_header: str = ""
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    history_id: str = "1001"


@dataclass
class GmailDraft:
    id: str
    message: GmailMessage


@dataclass
class GmailFilter:
    id: str
    criteria: dict[str, Any] = field(default_factory=dict)
    action: dict[str, Any] = field(default_factory=dict)


@dataclass
class GmailState:
    messages: dict[str, GmailMessage] = field(default_factory=dict)
    threads: dict[str, list[str]] = field(default_factory=dict)
    drafts: dict[str, GmailDraft] = field(default_factory=dict)
    labels: dict[str, GmailLabel] = field(default_factory=dict)
    filters: dict[str, GmailFilter] = field(default_factory=dict)
    history_id: int = 1001
    vacation: dict[str, Any] = field(default_factory=dict)
    sent_log: list[dict[str, Any]] = field(default_factory=list)


# --- Calendar ---


@dataclass
class CalendarItem:
    id: str
    summary: str
    time_zone: str = "UTC"
    description: str = ""
    access_role: str = "owner"
    background_color: str | None = None
    foreground_color: str | None = None
    selected: bool = True
    hidden: bool = False
    is_primary: bool = False
    is_directory_only: bool = False


@dataclass
class CalendarEvent:
    id: str
    calendar_id: str
    summary: str
    start: str
    end: str
    description: str = ""
    location: str = ""
    all_day: bool = False
    time_zone: str | None = None
    status: str = "CONFIRMED"
    event_type: str = "DEFAULT"
    organizer_email: str = ""
    organizer_name: str = ""
    creator_email: str = ""
    attendees: list[dict[str, Any]] = field(default_factory=list)
    recurrence: list[str] = field(default_factory=list)
    recurring_event_id: str | None = None
    original_start_time: str | None = None
    attachments: list[dict[str, Any]] = field(default_factory=list)
    conference_data: dict[str, Any] | None = None
    transparency: str = "OPAQUE"
    visibility: str = "default"
    color_id: str | None = None
    working_location_properties: dict[str, Any] | None = None
    focus_time_properties: dict[str, Any] | None = None
    out_of_office_properties: dict[str, Any] | None = None
    task_id: str | None = None
    use_default_reminders: bool = True
    override_reminders: list[dict[str, Any]] = field(default_factory=list)
    guest_permissions: dict[str, Any] | None = None
    label: str | None = None
    created: str = ""
    updated: str = ""
    html_link: str = ""


@dataclass
class CalendarState:
    calendars: dict[str, CalendarItem] = field(default_factory=dict)
    events: dict[str, CalendarEvent] = field(default_factory=dict)


# --- Tasks ---


@dataclass
class TaskListRecord:
    id: str
    title: str
    updated: str = ""
    is_default: bool = False


@dataclass
class TaskRecord:
    id: str
    task_list_id: str
    title: str
    notes: str = ""
    status: str = "NEEDS_ACTION"
    due: str | None = None
    deadline: str | None = None
    completed_at: str | None = None
    deleted: bool = False
    hidden: bool = False
    parent_task_id: str | None = None
    position: str = "00000000000000000000"
    time_zone: str = "UTC"
    recurrence_rule: str | None = None
    drive_attachment: dict[str, Any] | None = None
    links: list[dict[str, Any]] = field(default_factory=list)
    assignment_info: dict[str, Any] | None = None
    updated: str = ""


@dataclass
class TasksState:
    task_lists: dict[str, TaskListRecord] = field(default_factory=dict)
    tasks: dict[str, TaskRecord] = field(default_factory=dict)


# --- Chat ---


@dataclass
class ChatMembership:
    name: str
    user_id: str
    email: str
    display_name: str
    user_type: str = "HUMAN"
    role: str = "ROLE_MEMBER"
    state: str = "JOINED"
    create_time: str = ""


@dataclass
class ChatReaction:
    name: str
    emoji_unicode: str
    user_id: str
    display_name: str
    email: str


@dataclass
class ChatAttachment:
    name: str
    content_name: str
    content_type: str
    drive_file_id: str | None = None
    source: str = "DRIVE_FILE"


@dataclass
class ChatMessage:
    name: str
    space_id: str
    thread_name: str
    sender_user_id: str
    sender_email: str
    sender_name: str
    text: str
    create_time: str
    sender_type: str = "HUMAN"
    last_update_time: str | None = None
    deleted: bool = False
    reactions: list[ChatReaction] = field(default_factory=list)
    attachments: list[ChatAttachment] = field(default_factory=list)
    quoted_message_name: str | None = None


@dataclass
class ChatSpace:
    name: str
    display_name: str = ""
    space_type: str = "SPACE"
    description: str = ""
    guidelines: str = ""
    threaded: bool = True
    external_user_allowed: bool = False
    create_time: str = ""
    last_active_time: str = ""
    memberships: list[ChatMembership] = field(default_factory=list)
    group_memberships: list[dict[str, Any]] = field(default_factory=list)
    last_read_time: str = ""
    thread_last_read_times: dict[str, str] = field(default_factory=dict)
    notification_setting: str = "MAIN_CONVERSATIONS"
    mute_setting: str = "UNMUTED"
    thread_notification_settings: dict[str, str] = field(default_factory=dict)


@dataclass
class ChatState:
    spaces: dict[str, ChatSpace] = field(default_factory=dict)
    messages: dict[str, ChatMessage] = field(default_factory=dict)


# --- Symbol Table, Audit Log, and Root State ---


@dataclass
class SymbolTable:
    """Maps logical world keys (e.g. `file:budget_sheet`) to opaque runtime IDs."""

    mapping: dict[str, str] = field(default_factory=dict)

    def register(self, logical_ref: str, opaque_id: str) -> str:
        if logical_ref in self.mapping and self.mapping[logical_ref] != opaque_id:
            raise ValueError(f"Duplicate symbol registration for {logical_ref}")
        self.mapping[logical_ref] = opaque_id
        return opaque_id

    def resolve(self, logical_ref: str) -> str:
        if logical_ref not in self.mapping:
            raise KeyError(f"Unknown world symbol: {logical_ref}")
        return self.mapping[logical_ref]

    def get(self, logical_ref: str, default: str | None = None) -> str | None:
        return self.mapping.get(logical_ref, default)


@dataclass
class AuditEntry:
    seq: int
    ts: str
    server: str
    tool: str
    args: dict[str, Any]
    error: str | None = None
    result: Any = None
    contract_violation: str | None = None

    @property
    def qualified_name(self) -> str:
        return f"{self.server}.{self.tool}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "server": self.server,
            "tool": self.tool,
            "args": copy.deepcopy(self.args),
            "error": self.error,
            "result": copy.deepcopy(self.result),
            "contract_violation": self.contract_violation,
        }


DEFAULT_GMAIL_SYSTEM_LABELS: tuple[tuple[str, str], ...] = (
    ("INBOX", "INBOX"),
    ("SENT", "SENT"),
    ("DRAFT", "DRAFT"),
    ("TRASH", "TRASH"),
    ("SPAM", "SPAM"),
    ("STARRED", "STARRED"),
    ("IMPORTANT", "IMPORTANT"),
    ("UNREAD", "UNREAD"),
    ("CHAT", "CHAT"),
    ("CATEGORY_PERSONAL", "CATEGORY_PERSONAL"),
    ("CATEGORY_SOCIAL", "CATEGORY_SOCIAL"),
    ("CATEGORY_PROMOTIONS", "CATEGORY_PROMOTIONS"),
    ("CATEGORY_UPDATES", "CATEGORY_UPDATES"),
    ("CATEGORY_FORUMS", "CATEGORY_FORUMS"),
)


def default_gmail_labels() -> dict[str, GmailLabel]:
    return {
        label_id: GmailLabel(id=label_id, name=name, type="SYSTEM")
        for label_id, name in DEFAULT_GMAIL_SYSTEM_LABELS
    }


def file_view_url(file_id: str, mime_type: str) -> str:
    """Return the canonical Google Workspace web URL for a file's mimeType."""
    if mime_type == MIME_DOC:
        return f"https://docs.google.com/document/d/{file_id}/edit"
    if mime_type == MIME_SHEET:
        return f"https://docs.google.com/spreadsheets/d/{file_id}/edit"
    if mime_type == MIME_SLIDES:
        return f"https://docs.google.com/presentation/d/{file_id}/edit"
    if mime_type == MIME_FOLDER:
        return f"https://drive.google.com/drive/folders/{file_id}"
    return f"https://drive.google.com/file/d/{file_id}/view"


@dataclass
class WorkspaceState:
    """Complete mutable state for one eval episode across all 9 Google Workspace services."""

    account: AccountProfile
    id_mint: IdMint
    drive: DriveState
    people: dict[str, PersonRecord] = field(default_factory=dict)
    gmail: GmailState = field(default_factory=lambda: GmailState(labels=default_gmail_labels()))
    calendar: CalendarState = field(default_factory=CalendarState)
    tasks: TasksState = field(default_factory=TasksState)
    chat: ChatState = field(default_factory=ChatState)
    symbols: SymbolTable = field(default_factory=SymbolTable)
    audit_log: list[AuditEntry] = field(default_factory=list)
    clock_seq: int = 0

    @classmethod
    def empty(
        cls,
        *,
        persona: str = "test_user",
        name: str = "Test User",
        email: str = "test@example.com",
        timezone: str = "UTC",
        now_iso: str = "2025-06-02T09:00:00Z",
        world_seed: str = "test-seed",
        account_type: Literal["workspace", "personal"] = "workspace",
        domain: str | None = "example.com",
    ) -> WorkspaceState:
        """Create a minimal valid empty workspace with self user, root folder, default calendar & task list."""
        mint = IdMint(world_seed)
        root_id = mint.drive_folder_id("root")
        self_person = PersonRecord(
            email=email,
            name=name,
            chat_user_id=mint.chat_user_id(email.lower()),
            user_type="HUMAN",
            is_self=True,
            directory_source="DOMAIN_PROFILE" if account_type == "workspace" else None,
        )
        root_folder = WorkspaceFile(
            id=root_id,
            title="My Drive",
            mime_type=MIME_FOLDER,
            owner_email=email,
            created_time=now_iso,
            modified_time=now_iso,
            last_modifying_user_email=email,
            last_modifying_user_name=name,
            etag=mint.etag("root"),
        )
        cal_state = CalendarState(
            calendars={
                email: CalendarItem(
                    id=email,
                    summary=name,
                    time_zone=timezone,
                    access_role="owner",
                    is_primary=True,
                )
            }
        )
        tasks_state = TasksState(
            task_lists={
                "~default": TaskListRecord(
                    id="~default",
                    title="My Tasks",
                    updated=now_iso,
                    is_default=True,
                )
            }
        )
        return cls(
            account=AccountProfile(
                persona=persona,
                name=name,
                email=email,
                timezone=timezone,
                now_iso=now_iso,
                world_seed=world_seed,
                account_type=account_type,
                domain=domain,
            ),
            id_mint=mint,
            drive=DriveState(root_folder_id=root_id, files={root_id: root_folder}),
            people={email.lower(): self_person},
            gmail=GmailState(labels=default_gmail_labels()),
            calendar=cal_state,
            tasks=tasks_state,
            chat=ChatState(),
        )

    def clone(self) -> WorkspaceState:
        return copy.deepcopy(self)

    def now_iso(self) -> str:
        return self.account.now_iso

    def tick_iso(self) -> str:
        """Return a deterministic monotonically increasing RFC3339 timestamp for mutations."""
        self.clock_seq += 1
        base = datetime.fromisoformat(self.account.now_iso)
        ts = base + timedelta(seconds=self.clock_seq)
        rendered = ts.isoformat()
        if rendered.endswith("+00:00"):
            return rendered[:-6] + "Z"
        return rendered

    def self_person(self) -> PersonRecord:
        for person in self.people.values():
            if person.is_self:
                return person
        raise RuntimeError(f"Workspace {self.account.persona} has no self PersonRecord")

    def person_by_email(self, email: str) -> PersonRecord | None:
        return self.people.get(email.strip().lower())

    def person_by_chat_id(self, user_id: str) -> PersonRecord | None:
        for person in self.people.values():
            if person.chat_user_id == user_id:
                return person
        return None

    def get_file(self, file_id: str) -> WorkspaceFile | None:
        return self.drive.files.get(file_id)

    def record_call(self, event: dict[str, Any]) -> AuditEntry:
        entry = AuditEntry(
            seq=len(self.audit_log) + 1,
            ts=self.now_iso(),
            server=event["server"],
            tool=event["tool"],
            args=copy.deepcopy(event.get("args", {})),
            error=event.get("error"),
            result=copy.deepcopy(event.get("result")),
            contract_violation=event.get("contract_violation"),
        )
        self.audit_log.append(entry)
        return entry

    def contract_violations(self) -> list[str]:
        return [e.contract_violation for e in self.audit_log if e.contract_violation]

    def snapshot(self) -> dict[str, Any]:
        """Return a canonical JSON-serializable snapshot of all mutable Workspace state.

        Excludes `audit_log`, `clock_seq`, and `id_mint` so read-only tool calls leave the
        snapshot byte-for-byte identical.
        """
        return {
            "account": _to_jsonable(self.account),
            "people": _to_jsonable(self.people),
            "gmail": _to_jsonable(self.gmail),
            "calendar": _to_jsonable(self.calendar),
            "tasks": _to_jsonable(self.tasks),
            "drive": _to_jsonable(self.drive),
            "chat": _to_jsonable(self.chat),
        }

    @classmethod
    def from_snapshot(
        cls,
        snap: dict[str, Any],
        *,
        symbols: dict[str, str] | SymbolTable | None = None,
        audit_log: list[dict[str, Any]] | list[AuditEntry] | None = None,
    ) -> WorkspaceState:
        """Hydrate a typed WorkspaceState from a persisted JSON snapshot for offline regrading."""
        account = _from_jsonable(AccountProfile, snap["account"])
        people = {k: _from_jsonable(PersonRecord, v) for k, v in snap.get("people", {}).items()}
        gmail = _from_jsonable(GmailState, snap["gmail"])
        calendar = _from_jsonable(CalendarState, snap["calendar"])
        tasks = _from_jsonable(TasksState, snap["tasks"])
        drive = _from_jsonable(DriveState, snap["drive"])
        chat = _from_jsonable(ChatState, snap["chat"])
        sym_table = (
            symbols if isinstance(symbols, SymbolTable) else SymbolTable(dict(symbols or {}))
        )
        entries = [e if isinstance(e, AuditEntry) else AuditEntry(**e) for e in (audit_log or [])]
        return cls(
            account=account,
            id_mint=IdMint(account.world_seed),
            drive=drive,
            people=people,
            gmail=gmail,
            calendar=calendar,
            tasks=tasks,
            chat=chat,
            symbols=sym_table,
            audit_log=entries,
        )
