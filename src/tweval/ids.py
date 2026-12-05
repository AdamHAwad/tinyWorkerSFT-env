"""Deterministic HMAC-SHA256 ID minting with realistic Google Workspace opaque ID shapes.

Every world gets its own `world_seed`, so logical refs in YAML worlds and runtime-created
entities mint realistic, unguessable, per-account IDs that match Google's real formats
instead of sequential or human-readable strings.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

_BASE32HEX = "0123456789abcdefghijklmnopqrstuv"
_ALNUM_LOWER = "0123456789abcdefghijklmnopqrstuvwxyz"


class IdMint:
    """Deterministic generator for realistic Google Workspace opaque IDs."""

    def __init__(self, world_seed: str) -> None:
        if not world_seed:
            raise ValueError("world_seed must be non-empty")
        self.world_seed = world_seed
        self._key = world_seed.encode("utf-8")
        self._runtime_counter = 0

    def _digest(self, namespace: str, logical_key: str) -> bytes:
        msg = f"{namespace}\x00{logical_key}".encode()
        return hmac.new(self._key, msg, hashlib.sha256).digest()

    def _hex(self, namespace: str, logical_key: str, length: int) -> str:
        out: list[str] = []
        block = 0
        while sum(len(chunk) for chunk in out) < length:
            out.append(self._digest(namespace, f"{logical_key}:{block}").hex())
            block += 1
        return "".join(out)[:length]

    def _urlsafe(self, namespace: str, logical_key: str, length: int) -> str:
        out: list[str] = []
        block = 0
        while sum(len(chunk) for chunk in out) < length:
            raw = self._digest(namespace, f"{logical_key}:{block}")
            out.append(base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="))
            block += 1
        return "".join(out)[:length]

    def _digits(self, namespace: str, logical_key: str, length: int, prefix: str = "") -> str:
        raw_int = int.from_bytes(self._digest(namespace, logical_key), "big")
        need = max(0, length - len(prefix))
        if need == 0:
            return prefix[:length]
        mod = 10**need
        return f"{prefix}{raw_int % mod:0{need}d}"

    def _alphabet(self, namespace: str, logical_key: str, alphabet: str, length: int) -> str:
        base = len(alphabet)
        raw_int = int.from_bytes(
            self._digest(namespace, logical_key) + self._digest(namespace, f"{logical_key}:2"),
            "big",
        )
        chars: list[str] = []
        for _ in range(length):
            raw_int, rem = divmod(raw_int, base)
            chars.append(alphabet[rem])
        return "".join(chars)

    def next_key(self, prefix: str) -> str:
        """Advance the per-episode counter and return a deterministic runtime logical key."""
        self._runtime_counter += 1
        return f"runtime:{prefix}:{self._runtime_counter}"

    # --- Gmail ---

    def gmail_message_id(self, key: str) -> str:
        return "19" + self._hex("gmail.message", key, 14)

    def gmail_thread_id(self, key: str) -> str:
        return "19" + self._hex("gmail.thread", key, 14)

    def gmail_draft_id(self, key: str) -> str:
        return "r-" + self._digits("gmail.draft", key, 19)

    def gmail_label_id(self, key: str) -> str:
        return "Label_" + self._digits("gmail.label", key, 9, prefix="4")

    def gmail_filter_id(self, key: str) -> str:
        return "ANe1Bm" + self._urlsafe("gmail.filter", key, 34)

    def gmail_attachment_id(self, key: str) -> str:
        return "ANGjdJ" + self._urlsafe("gmail.attachment", key, 44)

    # --- Drive / Docs / Sheets / Slides ---

    def drive_file_id(self, key: str) -> str:
        return "1" + self._urlsafe("drive.file", key, 32)

    def drive_folder_id(self, key: str) -> str:
        return "1" + self._urlsafe("drive.folder", key, 32)

    def drive_shared_drive_id(self, key: str) -> str:
        return "0A" + self._urlsafe("drive.shared", key, 17)

    def drive_revision_id(self, key: str) -> str:
        return "0B" + self._urlsafe("drive.revision", key, 30)

    def drive_permission_id(self, key: str) -> str:
        return self._digits("drive.permission", key, 20, prefix="1")

    def drive_comment_id(self, key: str) -> str:
        return "AAAB" + self._urlsafe("drive.comment", key, 12)

    def drive_reply_id(self, key: str) -> str:
        return "AAAB" + self._urlsafe("drive.reply", key, 12)

    def docs_tab_id(self, key: str) -> str:
        return "t." + self._hex("docs.tab", key, 12)

    def docs_object_id(self, key: str) -> str:
        return "kix." + self._alphabet("docs.obj", key, _ALNUM_LOWER, 12)

    def sheet_id(self, key: str) -> int:
        raw = int.from_bytes(self._digest("sheets.sheet", key)[:4], "big")
        return 10_000_000 + (raw % 1_900_000_000)

    def named_range_id(self, key: str) -> str:
        return self._alphabet("sheets.named_range", key, _ALNUM_LOWER, 10)

    def slides_object_id(self, key: str) -> str:
        h = self._hex("slides.obj", key, 14)
        return f"g{h[:12]}_0_{h[12:14]}"

    def slide_thumbnail_url(
        self,
        presentation_id: str,
        page_id: str,
        width_px: int,
        revision_id: str,
    ) -> str:
        token = self._urlsafe(
            "slides.thumbnail",
            f"{presentation_id}:{page_id}:{width_px}:{revision_id}",
            48,
        )
        return f"https://lh7-rt.googleusercontent.com/slidesz/{token}=s{width_px}"

    # --- Calendar ---

    def calendar_event_id(self, key: str) -> str:
        return self._alphabet("calendar.event", key, _BASE32HEX, 26)

    def calendar_id(self, key: str) -> str:
        return f"c_{self._hex('calendar.id', key, 64)}@group.calendar.google.com"

    # --- Tasks ---

    def task_list_id(self, key: str) -> str:
        return self._urlsafe("tasks.list", key, 22)

    def task_id(self, key: str) -> str:
        return self._urlsafe("tasks.task", key, 22)

    # --- Chat & People ---

    def gaia_id(self, key: str) -> str:
        return self._digits("people.gaia", key, 21, prefix="10")

    def chat_user_id(self, key: str) -> str:
        return f"users/{self.gaia_id(key)}"

    def chat_space_id(self, key: str, *, space_type: str = "SPACE") -> str:
        if space_type == "SPACE":
            return "spaces/AAQA" + self._urlsafe("chat.space", key, 7)
        return "spaces/" + self._urlsafe("chat.dm", key, 11)

    def chat_message_id(self, space_id: str, key: str) -> str:
        part_a = self._urlsafe("chat.msg.a", f"{space_id}:{key}", 11)
        part_b = self._urlsafe("chat.msg.b", f"{space_id}:{key}", 11)
        return f"{space_id}/messages/{part_a}.{part_b}"

    def chat_thread_id(self, space_id: str, key: str) -> str:
        return f"{space_id}/threads/{self._urlsafe('chat.thread', f'{space_id}:{key}', 11)}"

    def chat_membership_id(self, space_id: str, user_id: str) -> str:
        uid = user_id.removeprefix("users/")
        return f"{space_id}/members/{uid}"

    def chat_reaction_id(self, message_id: str, key: str) -> str:
        return f"{message_id}/reactions/{self._urlsafe('chat.reaction', f'{message_id}:{key}', 16)}"

    def chat_attachment_id(self, message_id: str, key: str) -> str:
        return f"{message_id}/attachments/{self._urlsafe('chat.att', f'{message_id}:{key}', 16)}"

    # --- Generic etag ---

    def etag(self, key: str) -> str:
        return self._urlsafe("etag", key, 24)
