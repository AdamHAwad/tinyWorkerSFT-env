"""Record canonical, ordered assistant calls and actual tool responses in a fresh world."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from tweval.mock.core import MockContractError
from tweval.state import WorkspaceState

from .catalog import Catalog
from .common import encode
from .discovery import Discovery
from .requests import Request
from .teacher import Call, Say, Teacher

READS = {
    "mcp__calendar__search_events",
    "mcp__people__search_contacts",
    "mcp__tasks__list_tasks",
    "mcp__drive__search_files",
    "mcp__sheets__get_values",
    "mcp__chat__search_messages",
}
WRITES = {"mcp__gmail__create_draft", "mcp__tasks__complete_task", "mcp__tasks__create_task"}
MAIL_DENY = {"mcp__gmail__" + action for action in ("send_message", "reply", "forward")}


@dataclass
class Episode:
    messages: list[dict]
    exposed: dict[str, list[str]] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    calls: int = 0

    def stop(self, issue: str) -> Episode:
        self.issues.append(issue)
        return self


def text_message(text: str) -> list[dict]:
    return [{"type": "text", "text": text}]


async def run_episode(
    catalog: Catalog,
    search: Discovery,
    world: WorkspaceState,
    request: Request,
    system: str,
    actor: Teacher,
    *,
    budget: int = 16,
) -> Episode:
    """The actor receives no review metadata, expected effects, user script, or workspace."""
    log = Episode(
        [{"role": "system", "content": system}, {"role": "user", "content": request.opening}]
    )
    active = ()
    seen = set()
    clarified = False
    while True:
        visible = {
            "tool_search": search.definition,
            **{name: catalog.declaration(name) for name in active},
        }
        action = actor.act(copy.deepcopy(log.messages), copy.deepcopy(visible))
        if isinstance(action, Say):
            if not isinstance(action.text, str) or not action.text.strip():
                return log.stop("empty_assistant")
            log.messages.append({"role": "assistant", "content": text_message(action.text)})
            reply = request.reply(action.text) if not clarified else None
            if reply is None:
                return log
            log.messages.append({"role": "user", "content": reply})
            clarified = True
            continue
        if (
            not isinstance(action, Call)
            or not isinstance(action.name, str)
            or not isinstance(action.arguments, dict)
        ):
            return log.stop("malformed_action")
        if log.calls >= budget:
            return log.stop("call_budget")
        name, args = action.name, copy.deepcopy(action.arguments)
        log.calls += 1
        cid = f"call-{log.calls}"
        log.messages.append(
            {
                "role": "assistant",
                "content": [{"type": "toolCall", "id": cid, "name": name, "arguments": args}],
            }
        )
        if name in MAIL_DENY:
            return log.stop("email_send_attempt")
        if name not in visible:
            return log.stop("undiscovered_tool")
        try:
            signature = (name, encode(args))
        except (TypeError, ValueError, RecursionError):
            return log.stop("malformed_arguments")
        if signature in seen:
            return log.stop("repeated_call")
        seen.add(signature)
        if name == "tool_search":
            result = search.search(args, active)
            if not result.loaded:
                return log.stop("discovery_failed")
            if any(t not in catalog.tools or t in active for t in result.loaded):
                return log.stop("invalid_discovery")
            active += result.loaded
            log.exposed[cid] = list(result.loaded)
        elif name in READS | WRITES:
            try:
                result = await catalog.call(name, args, world)
            except MockContractError:
                return log.stop("mock_output_invalid")
        else:
            return log.stop("outside_pilot")
        log.messages.append(
            {
                "role": "toolResult",
                "toolName": name,
                "toolCallId": cid,
                "content": text_message(result.text),
                "isError": result.error,
            }
        )
        if result.error:
            return log.stop("tool_error")
