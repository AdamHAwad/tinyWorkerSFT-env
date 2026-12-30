"""Desktop OAuth. No browser token, credential store, offline grant or refresh loop."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

import httpx

from .common import Problem

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
PREFIX = "https://www.googleapis.com/auth/"
# Each option is the entire scope set for that service. A read-only selection
# is also enforced by the gateway, even if the account has wider prior grants.
SCOPES = {
    "tasks": {"read": ["tasks.readonly"], "edit": ["tasks"]},
    "calendar": {
        "read": [
            "calendar.calendarlist.readonly",
            "calendar.events.readonly",
            "calendar.events.freebusy",
        ],
        "edit": ["calendar.calendarlist.readonly", "calendar.events", "calendar.events.freebusy"],
    },
    "gmail": {"read": ["gmail.readonly"], "draft": ["gmail.readonly", "gmail.compose"]},
    "drive": {"read": ["drive.readonly"], "edit": ["drive.readonly", "drive.file"]},
    "docs": {"read": ["documents.readonly"], "edit": ["documents"]},
    "sheets": {"read": ["spreadsheets.readonly"], "edit": ["spreadsheets"]},
    "slides": {"read": ["presentations.readonly"], "edit": ["presentations"]},
    "chat": {
        "read": [
            "chat.spaces.readonly",
            "chat.memberships.readonly",
            "chat.messages.readonly",
            "chat.users.readstate.readonly",
        ],
        "edit": [
            "chat.spaces.readonly",
            "chat.memberships.readonly",
            "chat.messages.readonly",
            "chat.messages.create",
            "chat.users.readstate",
            "chat.users.spacesettings",
        ],
    },
    "people": {
        "read": ["contacts.readonly", "userinfo.profile"],
        "directory": ["contacts.readonly", "userinfo.profile", "directory.readonly"],
    },
}


def scope_set(services: dict[str, str]) -> set[str]:
    if (
        not isinstance(services, dict)
        or not services
        or not all(
            key in SCOPES and isinstance(level, str) and level in SCOPES[key]
            for key, level in services.items()
        )
    ):
        raise Problem("Select a supported access level for at least one service.")
    return {PREFIX + scope for key, level in services.items() for scope in SCOPES[key][level]}


@dataclass(repr=False)
class Grant:
    services: dict[str, str]
    token: str
    expires: float
    verified: set[str] = field(default_factory=set)

    def bearer(self):
        if not self.token or self.expires <= time.monotonic():
            self.clear()
            raise Problem("Google authorization expired. Disconnect and reconnect.")
        return "Bearer " + self.token

    def clear(self):
        self.token = ""
        self.verified.clear()


@dataclass(repr=False)
class Consent:
    redirect: str
    services: dict[str, str]
    client_id: str
    client_secret: str
    state: str = field(default_factory=lambda: secrets.token_urlsafe(36))
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(64))
    ticket: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    binding: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    expires: float = field(default_factory=lambda: time.monotonic() + 300)
    started: bool = False
    spent: bool = False

    @classmethod
    def load(cls, path: Path | None, redirect: str, services: dict[str, str]):
        scope_set(services)
        if path is None:
            raise Problem("Start with --google-client pointing to your Desktop client JSON.")
        try:
            config = json.loads(path.read_text())["installed"]
            client_id, secret = config["client_id"], config["client_secret"]
            if not all(isinstance(s, str) and s for s in (client_id, secret)):
                raise ValueError
        except (OSError, KeyError, ValueError, TypeError):
            raise Problem("Check the Desktop OAuth client JSON supplied at startup.") from None
        return cls(redirect, dict(services), client_id, secret)

    def start(self, ticket):
        if (
            self.started
            or self.spent
            or time.monotonic() >= self.expires
            or not secrets.compare_digest(self.ticket, ticket)
        ):
            raise Problem("Sign-in link is invalid or expired. Start again.")
        self.started = True
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
        return (
            AUTH_URL
            + "?"
            + urlencode(
                {
                    "client_id": self.client_id,
                    "redirect_uri": self.redirect,
                    "response_type": "code",
                    "scope": " ".join(sorted(scope_set(self.services))),
                    "state": self.state,
                    "code_challenge": challenge.decode().rstrip("="),
                    "code_challenge_method": "S256",
                    "access_type": "online",
                    "prompt": "select_account",
                }
            )
        )

    async def exchange(self, client: httpx.AsyncClient, state: str, binding: str, code: str):
        if (
            self.spent
            or not self.started
            or time.monotonic() >= self.expires
            or not secrets.compare_digest(self.state, state)
            or not secrets.compare_digest(self.binding, binding)
        ):
            raise Problem("This sign-in request is invalid or expired.")
        self.spent = True  # single use, including denied requests and token endpoint failures
        if not code:
            raise Problem("Google authorization was cancelled. No account connected.")
        try:
            response = await client.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.redirect,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code_verifier": self.verifier,
                },
                follow_redirects=False,
            )
            response.raise_for_status()
            data = response.json()
            token = data["access_token"]
            ttl = int(data["expires_in"]) - 30
            if (
                data["token_type"].lower() != "bearer"
                or not isinstance(token, str)
                or not token
                or ttl <= 0
            ):
                raise ValueError
            if "scope" in data and not scope_set(self.services).issubset(data["scope"].split()):
                raise Problem("Some requested permissions were declined. Select fewer services.")
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
            raise Problem(
                "Google token exchange failed. Check client type, access and expiry."
            ) from None
        return Grant(self.services, token, time.monotonic() + ttl)
