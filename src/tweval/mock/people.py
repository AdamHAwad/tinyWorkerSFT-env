"""Mock MCP handlers for the official Google People MCP server (3 tools)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tweval.mock._helpers import drop_none, paginate, require_world
from tweval.mock.core import Handler, ToolError
from tweval.state import PersonRecord, WorkspaceState

_DEFAULT_SOURCES = frozenset({"DOMAIN_PROFILE"})


def _validate_limit(raw: int | None, *, field: str, default: int, maximum: int) -> int:
    if raw is not None and raw < 0:
        raise ToolError(f"INVALID_ARGUMENT: {field} must be non-negative.")
    return default if not raw else min(raw, maximum)


def _search_people(
    world: WorkspaceState,
    query: str,
    predicate: Callable[[PersonRecord], bool],
) -> list[dict[str, str]]:
    tokens = query.strip().lower().split()
    if not tokens:
        return []
    matches: list[PersonRecord] = []
    for person in world.people.values():
        if person.user_type != "HUMAN" or not person.email or not predicate(person):
            continue
        haystack = " ".join(
            part
            for part in (person.name, person.email, person.department, person.role, person.phone)
            if part
        ).lower()
        if all(token in haystack for token in tokens):
            matches.append(person)
    matches.sort(key=lambda p: (p.name.lower(), p.email.lower()))
    return [{"name": p.name, "email": p.email} for p in matches]


def get_user_profile(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Return the authenticated user's display name and emailAddress."""
    ws = require_world(world)
    try:
        me = ws.self_person()
        return {"name": me.name, "emailAddress": me.email}
    except RuntimeError:
        return {"name": ws.account.name, "emailAddress": ws.account.email}


def search_directory_people(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Search organization directory profiles and shared domain contacts."""
    ws = require_world(world)
    page_size = _validate_limit(args.get("pageSize"), field="pageSize", default=10, maximum=500)
    page_token = args.get("pageToken")
    if ws.account.account_type == "personal":
        if page_token:
            paginate([], page_size=page_size, page_token=page_token, max_size=500)
        return {"results": []}

    allowed_sources = set(args.get("sources") or _DEFAULT_SOURCES)
    matches = _search_people(
        ws,
        args.get("query") or "",
        lambda p: p.directory_source in allowed_sources,
    )
    page, next_token = paginate(
        matches,
        page_size=page_size,
        page_token=page_token,
        default_size=10,
        max_size=500,
    )
    return drop_none({"results": page, "nextPageToken": next_token})


def search_contacts(world: WorkspaceState, args: dict[str, Any]) -> dict[str, Any]:
    """Search the authenticated user's personal saved Google Contacts."""
    ws = require_world(world)
    max_results = _validate_limit(
        args.get("maxResults"), field="maxResults", default=10, maximum=30
    )
    matches = _search_people(ws, args.get("query") or "", lambda p: p.in_personal_contacts)
    return {"results": matches[:max_results]}


HANDLERS: dict[str, Handler] = {
    "search_directory_people": search_directory_people,
    "search_contacts": search_contacts,
    "get_user_profile": get_user_profile,
}
