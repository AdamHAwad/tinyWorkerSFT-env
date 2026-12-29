"""Stable JSON, for reproducible fixtures and byte-level replay."""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any


def encode(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def digest(value: Any) -> str:
    return sha256(encode(value).encode()).hexdigest()
