"""Validate a small, serial Pi message subset and build a model-neutral review view."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .common import encode
from .episode import Episode


@dataclass(frozen=True)
class Step:
    position: int
    name: str
    args: dict
    output: dict


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def plain(blocks: list) -> str:
    require(isinstance(blocks, list) and len(blocks) == 1, "unsupported_blocks")
    b = blocks[0]
    require(
        isinstance(b, dict)
        and set(b) == {"type", "text"}
        and b["type"] == "text"
        and isinstance(b["text"], str)
        and bool(b["text"].strip()),
        "non_text_or_thinking",
    )
    return b["text"]


def steps(log: Episode) -> list[Step]:
    """Validate ordering, IDs, exposure, and completeness. Reject unsupported structures."""
    msgs = log.messages
    require(len(msgs) >= 3 and msgs[0]["role"] == "system", "missing_system")
    require(msgs[1]["role"] == "user", "missing_user")
    active, seen, discoveries = set(), set(), set()
    parsed = []
    for m in msgs:
        if m["role"] in {"system", "user"}:
            require(
                set(m) == {"role", "content"}
                and isinstance(m["content"], str)
                and bool(m["content"].strip()),
                "invalid_context",
            )
    i = 2
    while i < len(msgs):
        message = msgs[i]
        require(
            set(message) == {"role", "content"} and message["role"] == "assistant",
            "expected_assistant",
        )
        blocks = message["content"]
        require(isinstance(blocks, list) and len(blocks) == 1, "unsupported_blocks")
        call = blocks[0]
        if call["type"] != "toolCall":
            text = plain(blocks)
            require(
                not re.search(r"</?(?:think|analysis|reasoning)\b|<\|", text, re.IGNORECASE),
                "thinking_or_special_token",
            )
            i += 1
            if i == len(msgs):
                break
            require(msgs[i]["role"] == "user", "invalid_follow_up")
            i += 1
            continue
        require(
            set(call) == {"type", "id", "name", "arguments"}
            and isinstance(call["arguments"], dict),
            "bad_call",
        )
        cid, name, args = call["id"], call["name"], call["arguments"]
        require(isinstance(cid, str) and bool(cid) and cid not in seen, "duplicate_call_id")
        seen.add(cid)
        require(i + 1 < len(msgs), "missing_result")
        response = msgs[i + 1]
        require(
            set(response) == {"role", "toolName", "toolCallId", "isError", "content"}
            and response["role"] == "toolResult"
            and response["toolName"] == name
            and response["toolCallId"] == cid,
            "unpaired_result",
        )
        require(response["isError"] is False, "tool_error")
        text = plain(response["content"])
        if name == "tool_search":
            loaded = log.exposed.get(cid)
            require(
                bool(loaded)
                and len(loaded) == len(set(loaded))
                and not active.intersection(loaded)
                and all(t in text for t in loaded),
                "invalid_discovery",
            )
            active.update(loaded)
            discoveries.add(cid)
        else:
            require(name in active, "undiscovered_tool")
            result = json.loads(text)
            require(isinstance(result, dict), "malformed_result")
            parsed.append(Step(i, name, args, result))
        i += 2
    require(
        msgs[-1]["role"] == "assistant" and msgs[-1]["content"][0]["type"] == "text",
        "missing_final",
    )
    require(discoveries == set(log.exposed) and log.calls == len(seen), "inconsistent_call_count")
    return parsed


def project(log: Episode) -> dict:
    """Preserve actual tool context. Only assistant messages are loss candidates."""
    require(not log.issues, "ineligible_episode")
    steps(log)
    messages = []
    for m in log.messages:
        if m["role"] in {"system", "user"}:
            messages.append(dict(m))
        elif m["role"] == "toolResult":
            messages.append(
                {
                    "role": "tool",
                    "name": m["toolName"],
                    "tool_call_id": m["toolCallId"],
                    "content": plain(m["content"]),
                }
            )
        elif m["content"][0]["type"] == "toolCall":
            block = m["content"][0]
            messages.append(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "type": "function",
                            "id": block["id"],
                            "function": {
                                "name": block["name"],
                                "arguments": encode(block["arguments"]),
                            },
                        }
                    ],
                }
            )
        else:
            messages.append({"role": "assistant", "content": plain(m["content"])})
    return {
        "messages": messages,
        "loss_mask": [int(m["role"] == "assistant") for m in messages],
        "load_after_result": log.exposed,
    }


def assistant_turns(view: dict, definitions: dict[str, dict]) -> list[dict]:
    """Reconstruct each target with exactly the preceding conversation and visible tools."""
    active = {"tool_search": definitions["tool_search"]}
    messages = view["messages"]
    result = []
    activated = set()
    for i, (msg, loss) in enumerate(zip(messages, view["loss_mask"], strict=True)):
        require(type(loss) is int and loss == int(msg["role"] == "assistant"), "invalid_mask")
        if loss:
            for call in msg.get("tool_calls", []):
                require(call["function"]["name"] in active, "premature_tool_use")
            result.append({"context": messages[:i], "tools": list(active.values()), "target": msg})
        if msg["role"] == "tool" and msg["name"] == "tool_search":
            cid = msg["tool_call_id"]
            for name in view["load_after_result"][cid]:
                require(name not in active and name in definitions, "invalid_tool_declaration")
                active[name] = definitions[name]
            activated.add(cid)
    require(set(view["load_after_result"]) == activated, "unmatched_tool_activation")
    return result


def from_pi_events(system: str, events: list[dict], declarations: dict[str, dict]) -> Episode:
    """Adapter for synthetic event tests. Capture authoritative completions once, never deltas."""
    log = Episode([{"role": "system", "content": system}])
    settled = False
    pending = ["tool_search"]
    first = True
    decorative = {
        "agent_start",
        "agent_end",
        "turn_start",
        "turn_end",
        "message_start",
        "message_update",
        "tool_execution_start",
        "tool_execution_update",
        "tool_execution_end",
    }
    for event in events:
        kind = event["type"]
        if kind in decorative:
            if kind == "tool_execution_end":
                require(not event.get("isError"), "failed_execution")
            continue
        if kind == "agent_settled":
            require(
                not settled
                and not pending
                and event["aborted"] is False
                and log.messages[-1]["role"] == "assistant"
                and log.messages[-1]["content"][0]["type"] == "text",
                "aborted_or_duplicate_settlement",
            )
            settled = True
            continue
        require(kind == "message_end", "unsupported_event")
        msg = event["message"]
        role = msg["role"]
        if role == "system":
            require(
                bool(pending)
                and set(msg) <= {"role", "content", "toolsAdded", "timestamp"}
                and msg["content"] == (system if first else ""),
                "unexpected_system_change",
            )
            require(
                all(name in declarations for name in pending)
                and encode(msg["toolsAdded"]) == encode([declarations[n] for n in pending]),
                "tool_declaration_mismatch",
            )
            pending = []
            first = False
            continue
        require(not pending, "missing_tool_declaration")
        if role == "user" and len(log.messages) > 1:
            require(settled, "unsettled_follow_up")
        if settled:
            require(role == "user", "unexpected_post_settlement")
            settled = False
        require(role in {"user", "assistant", "toolResult"}, "unsupported_role")
        content = msg["content"]
        if role == "user" and not isinstance(content, str):
            content = plain(content)
        row = {"role": role, "content": content}
        if role == "assistant":
            require(
                msg["stopReason"] in {"stop", "toolUse"} and not msg.get("errorMessage"),
                "incomplete_assistant",
            )
            require(
                (msg["stopReason"] == "toolUse") == (content[0]["type"] == "toolCall"),
                "inconsistent_stop_reason",
            )
        if role == "toolResult":
            log.calls += 1
            row.update({k: msg[k] for k in ("toolName", "toolCallId", "isError")})
            if row["toolName"] == "tool_search":
                pending = msg["details"]["loaded"]
                log.exposed[row["toolCallId"]] = pending
        log.messages.append(row)
    require(settled, "unsettled")
    steps(log)
    return log
