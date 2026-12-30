"""An invented practice account and a tiny, explicitly scripted Pi provider."""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta

from starlette.responses import Response

from tweval.state import CalendarEvent, GmailMessage, TaskRecord, WorkspaceState

from .common import SAMPLE


def practice_account(now: datetime, zone: str):
    world = WorkspaceState.empty(
        persona="local-practice",
        name="Practice account",
        email="studio@example.invalid",
        domain="example.invalid",
        timezone=zone,
        now_iso=now.isoformat(),
        world_seed=secrets.token_hex(16),
    )
    for n, title in enumerate(
        ("Reserve a kiln shelf", "Pick up cobalt glaze", "Print class cards")
    ):
        task_id = world.id_mint.task_id(str(n))
        world.tasks.tasks[task_id] = TaskRecord(task_id, "~default", title, position=str(n))
    start = (now + timedelta(days=1)).replace(hour=14, minute=30, second=0, microsecond=0)
    eid = world.id_mint.calendar_event_id("wheel")
    world.calendar.events[eid] = CalendarEvent(
        eid,
        world.account.email,
        "Wheel throwing class",
        start.isoformat(),
        (start + timedelta(minutes=90)).isoformat(),
        time_zone=zone,
        location="Studio 4",
        organizer_email=world.account.email,
        creator_email=world.account.email,
        created=now.isoformat(),
        updated=now.isoformat(),
    )
    mid = world.id_mint.gmail_message_id("clay")
    tid = world.id_mint.gmail_thread_id("clay")
    body = "Our white stoneware is back in stock. Pickup is at the blue door until 5 pm."
    world.gmail.messages[mid] = GmailMessage(
        mid,
        tid,
        "supply@example.invalid",
        [world.account.email],
        "Stoneware pickup",
        now.isoformat(),
        int(now.timestamp() * 1000),
        body,
        label_ids=["INBOX"],
        snippet=body,
    )
    world.gmail.threads[tid] = [mid]
    return world


def model_config(base: str, capability: str):
    return {
        "providers": {
            SAMPLE.provider: {
                "baseUrl": base + "/sample/v1",
                "api": "openai-completions",
                "apiKey": capability,
                "authHeader": True,
                "models": [
                    {
                        "id": SAMPLE.model_id,
                        "name": "Scripted sample",
                        "reasoning": False,
                        "contextWindow": 65536,
                        "maxTokens": 2048,
                    }
                ],
            }
        }
    }


def plan(text):
    create = re.match(r"(?:add|create) (?:a )?task(?: called| to)?[ :]+(.+)", text, re.I)
    if create:
        return "tasks", "create_task", {"title": create[1].strip().strip('"')}
    if re.search(r"calendar|event|class|schedule", text, re.I):
        return "calendar", "list_events", {}
    if re.search(r"tasks?|to.do", text, re.I):
        return "tasks", "list_tasks", {}
    return None


def response_text(name, raw):
    try:
        result = json.loads(raw)
        if name == "list_tasks":
            return "Your open tasks\n\n" + "\n".join("• " + t["title"] for t in result["tasks"])
        if name == "create_task":
            item = result.get("task", result)
            return f"Added “{item['title']}” to the mock task list."
        if name == "list_events":
            item = result["events"][0]
            start = datetime.fromisoformat(item["start"]["dateTime"])
            return f"{item['summary']} · {start:%a, %b %d at %H:%M} · {item['location']}"
    except (ValueError, KeyError, TypeError, IndexError):
        pass
    return "The sample couldn't read the tool result. Check the tool status above."


def step(request):
    messages = request["messages"]
    last = max(i for i, m in enumerate(messages) if m["role"] == "user")
    text = messages[last]["content"]
    if isinstance(text, list):
        text = " ".join(p.get("text", "") for p in text)
    target = plan(text)
    if not target:
        return "I’m a scripted sample. Try listing tasks, adding a task or checking your calendar."
    service, name, args = target
    tool = f"mcp__{service}__{name}"
    sent = [c["function"]["name"] for m in messages[last:] for c in m.get("tool_calls", [])]
    if tool in sent:
        return response_text(name, messages[-1]["content"])
    available = {entry["function"]["name"] for entry in request.get("tools", [])}
    if tool in available:
        return tool, args
    if "tool_search" in available and "tool_search" not in sent:
        return "tool_search", {"query": service + " " + name.replace("_", " ")}
    return "Pi could not find the sample tool. Check the Workspace connection."


def complete(request):
    """OpenAI-compatible loopback fixture. It never sees live messages."""
    action = step(request)
    if isinstance(action, str):
        delta, reason = {"content": action}, "stop"
    else:
        name, args = action
        delta = {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call_" + secrets.token_hex(8),
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ]
        }
        reason = "tool_calls"
    chunks = [
        {"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None},
        {"index": 0, "delta": {}, "finish_reason": reason},
    ]
    body = "".join(
        "data: "
        + json.dumps(
            {
                "id": "sample",
                "object": "chat.completion.chunk",
                "model": SAMPLE.model_id,
                "choices": [choice],
            }
        )
        + "\n\n"
        for choice in chunks
    )
    return Response(body + "data: [DONE]\n\n", media_type="text/event-stream")
