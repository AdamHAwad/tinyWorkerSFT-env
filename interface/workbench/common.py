"""Types shared by the Pi process, Workspace bridge and chat connection."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

Emit = Callable[[dict[str, Any]], Awaitable[None]]
Ask = Callable[[dict[str, Any]], Awaitable[bool]]


class Problem(Exception):
    """Only app-authored, content-free messages may cross the UI error boundary."""


@dataclass(frozen=True)
class Model:
    provider: str
    model_id: str

    def public(self) -> dict[str, str]:
        return {"provider": self.provider, "id": self.model_id}


SAMPLE = Model("tinyworker-sample", "scripted")
