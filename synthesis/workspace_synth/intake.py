"""A narrow, in-memory gate for future author submissions. Never read a file or start a run."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .common import digest


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    source: str = Field(pattern=r"^author-[a-z0-9-]{1,48}$")
    revision: int = Field(ge=1)
    family: str = Field(pattern=r"^[a-z][a-z0-9-]{1,48}$")
    kind: Literal["one-step", "multi-step"]
    request: str = Field(min_length=8, max_length=2048)
    follow_up: str | None = Field(default=None, min_length=2, max_length=1024)


@dataclass(frozen=True)
class Review:
    """Supplied separately by the curator, never trusted from inside a submission."""

    sha256: str
    independent_origin: bool
    synthetic_only: bool
    rights_cleared: bool
    separation_reviewed: bool
    quality_reviewed: bool
    split: Literal["train", "validation"]


def normalized(text: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def unsafe_text(text: str) -> bool:
    # Red flags for a human review. This is not a personal-data classifier.
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "date", text)
    return any(unicodedata.category(c) in {"Cc", "Cf"} for c in text) or bool(
        re.search(
            r"@|https?://|www\.|[/\\]Users[/\\]|\{\{|\}\}|<\||<think|\bBearer\b|"
            r"\b(?:api[_ -]?key|password|token|world_seed|verifier|held[- ]?out)\b|"
            r"\bmcp__|\b(?:sk-|ghp_|AKIA)[a-z0-9_-]{8,}|\b\d[\d ().+-]{8,}\d\b",
            text,
            re.IGNORECASE,
        )
    )


class Inbox:
    """No submissions, reviews or exceptions are loaded by default."""

    def __init__(self, trusted_reviews: tuple[Review, ...] = ()) -> None:
        self.reviews = {r.sha256: r for r in trusted_reviews}
        if len(self.reviews) != len(trusted_reviews):
            raise ValueError("Conflicting intake records.")
        self.families: dict[str, str] = {}
        self.seen: set[str] = set()

    def screen(self, raw: dict) -> str:
        try:
            item = Submission.model_validate(raw)
        except ValidationError:
            return "hold:shape"
        turns = [item.request] + ([item.follow_up] if item.follow_up else [])
        if any(unsafe_text(t) or not normalized(t) for t in turns):
            return "hold:content"
        if item.kind == "one-step" and item.follow_up:
            return "hold:scope"
        review = self.reviews.get(digest(item.model_dump()))
        if (
            not review
            or review.split not in {"train", "validation"}
            or not all(
                v is True
                for v in (
                    review.independent_origin,
                    review.synthetic_only,
                    review.rights_cleared,
                    review.separation_reviewed,
                    review.quality_reviewed,
                )
            )
        ):
            return "hold:provenance"
        if self.families.get(item.family, review.split) != review.split:
            return "hold:split"
        opening = normalized(item.request)
        if any(
            SequenceMatcher(None, opening, old, autojunk=False).ratio() >= 0.9 for old in self.seen
        ):
            return "hold:duplicate"
        self.seen.add(opening)
        self.families[item.family] = review.split
        return "needs-world-and-intent-review"
