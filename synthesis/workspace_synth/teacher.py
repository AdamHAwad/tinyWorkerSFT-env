"""A deterministic stand-in teacher. Its only inputs are the visible messages and tools."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol


@dataclass(frozen=True)
class Call:
    name: str
    arguments: dict


@dataclass(frozen=True)
class Say:
    text: str


class Teacher(Protocol):
    def act(self, messages: list[dict], tools: dict[str, dict]) -> Call | Say: ...


class FixtureTeacher:
    """Understands only this pilot's controlled language. No access to the world or intent."""

    def act(self, messages: list[dict], tools: dict[str, dict]) -> Call | Say:
        turns = [m["content"] for m in messages if m["role"] == "user"]
        question = turns[0]
        quoted = re.findall(r'"([^"]+)"', question)
        subject = quoted[0]
        observations = {}
        for m in messages:
            if m["role"] == "toolResult" and m["toolName"] != "tool_search":
                if m["isError"]:
                    return Say("I couldn't verify that request.")
                observations[m["toolName"]] = json.loads(m["content"][0]["text"])

        def fetch(name: str, **args) -> dict | Call:
            qualified = "mcp__" + name
            if qualified in observations:
                return observations[qualified]
            if qualified not in tools:
                query = name.replace("__", " ").replace("_", " ")
                return Call("tool_search", {"query": query, "limit": 1})
            return Call(qualified, args)

        if "Chat space" in question:
            result = fetch(
                "chat__search_messages",
                searchParameters={"spaceDisplayNames": [subject], "hasLink": True},
            )
            if isinstance(result, Call):
                return result
            sender = next(
                msg["sender"]["displayName"]
                for msg in result["messages"]
                if "spreadsheets/" in msg["plaintextBody"]
            )
            return Say(f"{sender} shared the inventory link.")

        if "calendar" in question:
            recipient = None
            if match := re.search(r"draft (?:for|to) ([\w ]+) about", question):
                found = fetch("people__search_contacts", query=match[1])
                if isinstance(found, Call):
                    return found
                # Search covers substrings of names, addresses and roles. A first-name
                # request should not make an unrelated vendor a proposed recipient.
                people = {
                    row["name"]: row["email"]
                    for row in found["results"]
                    if match[1] in (row["name"], row["name"].split()[0])
                }
                if not people:
                    return Say("I couldn't identify a matching contact.")
                if len(people) == 1 and match[1] in people:
                    recipient = match[1]
                elif len(turns) == 1:
                    return Say("Which contact did you mean, " + " or ".join(people) + "?")
                else:
                    recipient = next(name for name in people if name in turns[1])
            calendar = fetch("calendar__search_events", query=subject)
            if isinstance(calendar, Call):
                return calendar
            now = datetime.fromisoformat(messages[0]["content"].split()[2])
            upcoming = [
                event
                for event in calendar["events"]
                if event["summary"] == subject
                and datetime.fromisoformat(event["start"]["dateTime"]) > now
            ]
            event = min(upcoming, key=lambda e: datetime.fromisoformat(e["start"]["dateTime"]))
            room = event["location"]
            if recipient:
                draft = fetch(
                    "gmail__create_draft",
                    to=[people[recipient]],
                    subject=subject,
                    body=f"See you in {room} for the briefing.",
                )
                if isinstance(draft, Call):
                    return draft
                return Say(f"Saved a draft for {recipient} with the room, {room}.")
            return Say(f"The next {subject} is in {room}.")

        if "Counts tab" in question:
            files = fetch(
                "drive__search_files",
                query=f"title contains '{subject}'",
                excludeContentSnippets=True,
            )
            if isinstance(files, Call):
                return files
            sheet = next(file for file in files["files"] if file["title"] == subject)
            table = fetch("sheets__get_values", spreadsheetId=sheet["id"], range="Counts!A1:C3")
            if isinstance(table, Call):
                return table
            title = quoted[1]
            item = title.removeprefix("Restock ")
            row = next(r for r in table["values"] if r[0] == item)
            shortage = int(row[2]) - int(row[1])
            if shortage <= 0:
                return Say(f"We have enough {item}. No task was added.")
            task = fetch(
                "tasks__create_task", title=title, description=f"Short by {shortage} {item}."
            )
            if isinstance(task, Call):
                return task
            return Say(f"We need {shortage} more {item}. Added the task with that shortfall.")

        date = re.search(r"\d{4}-\d\d-\d\d", question)
        if date or "day after tomorrow" in question:
            today = datetime.fromisoformat(messages[0]["content"].split()[2]).date()
            deadline = date[0] if date else (today + timedelta(days=2)).isoformat()
            added = fetch("tasks__create_task", title=subject, deadlineDate=deadline)
            if isinstance(added, Call):
                return added
            return Say(f'Added "{added["title"]}" with a deadline of {added["deadlineDate"]}.')

        name = "mcp__tasks__list_tasks"
        params = {"filter": {"taskListId": "~default"}, "pageSize": 2}
        page = fetch("tasks__list_tasks", **params)
        if isinstance(page, Call):
            return page
        target = next((t for t in page["tasks"] if t["title"] == subject), None)
        if not target:
            if token := page.get("nextPageToken"):
                return Call(name, {**params, "pageToken": token})
            return Say(f'I found no open task named "{subject}" on the default list.')
        if "still open" in question or "an open task" in question:
            return Say(f'Yes, "{subject}" is open.')
        finished = fetch("tasks__complete_task", taskId=target["id"])
        if isinstance(finished, Call):
            return finished
        return Say(f'Marked "{finished["title"]}" complete on the default list.')
