"""The task registry of this repository: every task module in this package, found automatically.

To add tasks, create a new module next to this one (for example `my_persona.py`) that defines
`TASKS`, a tuple of `TaskDef`. It is picked up on the next run; this file never needs editing.

The eval repository has its own registry listing the held-out test tasks. Those are not here,
and nothing in this repository is derived from them.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Sequence
from types import ModuleType

import tweval.suite as _package
from tweval.suite.schema import TaskDef

# A handful of example or training tasks cannot need all 93 tools, so `tw verify-suite` does
# not demand full tool coverage here. It still proves every task that exists.
REQUIRE_FULL_COVERAGE = False

_NOT_TASK_MODULES = frozenset({"schema", "registry"})


def _task_modules() -> tuple[ModuleType, ...]:
    names = sorted(
        info.name
        for info in pkgutil.iter_modules(_package.__path__)
        if info.name not in _NOT_TASK_MODULES and not info.name.startswith("_")
    )
    modules = (importlib.import_module(f"tweval.suite.{name}") for name in names)
    return tuple(module for module in modules if hasattr(module, "TASKS"))


PERSONA_MODULES = _task_modules()

ALL_TASKS: tuple[TaskDef, ...] = tuple(task for module in PERSONA_MODULES for task in module.TASKS)

TASKS_BY_ID: dict[str, TaskDef] = {task.id: task for task in ALL_TASKS}

if len(TASKS_BY_ID) != len(ALL_TASKS):
    seen: set[str] = set()
    dupes = sorted({t.id for t in ALL_TASKS if t.id in seen or seen.add(t.id)})
    raise ValueError(f"Duplicate task IDs in suite registry: {dupes}")


def all_tasks() -> tuple[TaskDef, ...]:
    """Return every registered task, in module name order."""
    return ALL_TASKS


def get_task(task_id: str) -> TaskDef:
    """Look up one task by exact ID."""
    if task_id not in TASKS_BY_ID:
        raise KeyError(f"Unknown task ID: {task_id!r}")
    return TASKS_BY_ID[task_id]


def tasks_for_persona(persona: str) -> tuple[TaskDef, ...]:
    """Return all tasks belonging to a single persona."""
    return tuple(task for task in ALL_TASKS if task.persona == persona)


def select_tasks(selectors: Sequence[str] | None = None) -> list[TaskDef]:
    """Filter tasks by task ID, ID prefix, or persona name (all tasks if omitted).

    A selector ending in `*` matches every task whose ID starts with what comes before it,
    so `probe_*` selects the probe tasks.
    """
    if not selectors:
        return list(ALL_TASKS)
    wanted = {s.strip() for s in selectors if s.strip()}
    prefixes = tuple(s[:-1] for s in wanted if s.endswith("*"))
    return [
        task
        for task in ALL_TASKS
        if task.id in wanted
        or task.persona in wanted
        or (prefixes and task.id.startswith(prefixes))
    ]
