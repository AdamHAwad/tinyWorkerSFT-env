"""Small shared helpers for all mock server handler modules.

Centralizes pagination, opaque-cursor encoding, null-stripping, timestamp parsing,
and common WorkspaceFile / Drive access checks so handler modules stay compact and DRY.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

from tweval.mock.core import ToolError
from tweval.state import MIME_DOC, MIME_SHEET, MIME_SLIDES, WorkspaceFile, WorkspaceState

T = TypeVar("T")


def drop_none(mapping: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow dict copy without None values (ProtoJSON omits unset fields)."""
    return {k: v for k, v in mapping.items() if v is not None}


def encode_page_token(offset: int) -> str:
    raw = json.dumps({"o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_page_token(token: str | None) -> int:
    if not token:
        return 0
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode())
        offset = int(payload["o"])
        if offset < 0:
            raise ValueError("negative offset")
        return offset
    except Exception as exc:
        raise ToolError(f"Invalid pageToken: {token}") from exc


def paginate(
    items: Sequence[T],
    *,
    page_size: int | None,
    page_token: str | None,
    default_size: int = 50,
    max_size: int = 500,
) -> tuple[list[T], str | None]:
    """Slice `items` deterministically and return `(page, next_page_token)`."""
    size = default_size if page_size is None else max(1, min(int(page_size), max_size))
    offset = decode_page_token(page_token)
    page = list(items[offset : offset + size])
    next_offset = offset + len(page)
    next_token = encode_page_token(next_offset) if next_offset < len(items) else None
    return page, next_token


def parse_iso_dt(value: str, default_tz: str = "UTC") -> datetime:
    """Parse an ISO-8601 datetime or date string into a timezone-aware datetime."""
    text = value.strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        dt = datetime.fromisoformat(f"{text}T00:00:00")
    else:
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ZoneInfo(default_tz))
    return dt


def format_iso_utc(dt: datetime) -> str:
    """Format an aware datetime as RFC3339 UTC with trailing `Z`."""
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def require_world(world: Any) -> WorkspaceState:
    if not isinstance(world, WorkspaceState):
        raise ToolError("No active episode workspace bound to this request.")
    return world


def require_file(
    world: WorkspaceState,
    file_id: str,
    *,
    expected_mime: str | None = None,
    require_accessible: bool = True,
) -> WorkspaceFile:
    """Fetch a WorkspaceFile or raise a faithful ToolError."""
    record = world.drive.files.get(file_id)
    if record is None or (require_accessible and not record.is_accessible):
        raise ToolError(f"File not found: {file_id}")
    if expected_mime is not None and record.mime_type != expected_mime:
        raise ToolError(
            f"File {file_id} has mimeType {record.mime_type!r}, expected {expected_mime!r}"
        )
    return record


def require_writable_file(
    world: WorkspaceState,
    file_id: str,
    *,
    expected_mime: str | None = None,
) -> WorkspaceFile:
    record = require_file(world, file_id, expected_mime=expected_mime)
    if record.read_only:
        reason = f" ({record.read_only_reason})" if record.read_only_reason else ""
        raise ToolError(f"File {file_id} is locked read-only{reason}.")
    return record


def touch_file(world: WorkspaceState, record: WorkspaceFile) -> str:
    """Update modification metadata and etag on a mutated WorkspaceFile."""
    now = world.tick_iso()
    me = world.self_person()
    record.modified_time = now
    record.last_modifying_user_email = me.email
    record.last_modifying_user_name = me.name
    record.etag = world.id_mint.etag(f"{record.id}:{now}:{world.clock_seq}")
    return now


def init_native_payload(
    world: WorkspaceState,
    *,
    file_id: str,
    title: str,
    mime_type: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Initialize minimal valid doc_state, sheet_state, or slides_state for a new native file."""
    rev_id = world.id_mint.drive_revision_id(f"init:{file_id}")
    if mime_type == MIME_DOC:
        tab_id = world.id_mint.docs_tab_id(f"main:{file_id}")
        doc_state: dict[str, Any] = {
            "title": title,
            "revisionId": rev_id,
            "tabs": [
                {
                    "tabId": tab_id,
                    "title": "Tab 1",
                    "body": [
                        {"startIndex": 0, "endIndex": 1, "sectionBreak": {"sectionStyle": {}}},
                        {
                            "startIndex": 1,
                            "endIndex": 2,
                            "paragraph": {
                                "elements": [
                                    {"startIndex": 1, "endIndex": 2, "textRun": {"content": "\n"}}
                                ],
                                "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                            },
                        },
                    ],
                    "headers": {},
                    "footers": {},
                    "footnotes": {},
                    "lists": {},
                    "namedRanges": {},
                    "documentStyle": {},
                }
            ],
        }
        return doc_state, None, None
    if mime_type == MIME_SHEET:
        sheet_state: dict[str, Any] = {
            "properties": {
                "title": title,
                "locale": world.account.locale.replace("-", "_"),
                "timeZone": world.account.timezone,
            },
            "sheets": [
                {
                    "properties": {
                        "sheetId": world.id_mint.sheet_id(f"sheet1:{file_id}"),
                        "title": "Sheet1",
                        "index": 0,
                        "sheetType": "GRID",
                        "gridProperties": {"rowCount": 1000, "columnCount": 26},
                    },
                    "cells": {},
                    "merges": [],
                    "bandedRanges": [],
                    "basicFilter": None,
                    "conditionalFormatRules": [],
                    "protectedRanges": [],
                }
            ],
            "namedRanges": [],
        }
        return None, sheet_state, None
    if mime_type == MIME_SLIDES:
        slide_id = world.id_mint.slides_object_id(f"slide0:{file_id}")
        notes_id = world.id_mint.slides_object_id(f"notes0:{file_id}")
        speaker_id = world.id_mint.slides_object_id(f"speaker0:{file_id}")
        slides_state: dict[str, Any] = {
            "title": title,
            "revisionId": rev_id,
            "pageSize": {
                "width": {"magnitude": 9144000, "unit": "EMU"},
                "height": {"magnitude": 5143500, "unit": "EMU"},
            },
            "slides": [
                {
                    "objectId": slide_id,
                    "isSkipped": False,
                    "pageElements": [],
                    "notesPage": {
                        "objectId": notes_id,
                        "speakerNotesObjectId": speaker_id,
                        "pageElements": [
                            {
                                "objectId": speaker_id,
                                "shape": {
                                    "shapeType": "TEXT_BOX",
                                    "text": {"textElements": [{"textRun": {"content": "\n"}}]},
                                },
                            }
                        ],
                    },
                }
            ],
            "layouts": [],
            "masters": [],
        }
        return None, None, slides_state
    return None, None, None
