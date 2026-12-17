"""Conversation history. API-key-shaped strings are masked, and a message that carries a password or
other credential is replaced by a fixed placeholder."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel

from zoro.memory.database import Database
from zoro.security.credential_guard import WITHHELD, holds_credential, reply_holds_credential
from zoro.security.secret_filter import mask_keys

Role = Literal["user", "assistant", "notice"]
Status = Literal["complete", "partial", "error", "cancelled"]

_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
TITLE_LENGTH = 60


class ToolSummary(BaseModel):
    name: str
    ok: bool


class StoredMessage(BaseModel):
    id: int
    conversation_id: str
    role: Role
    content: str
    status: Status
    provider: str | None
    model: str | None
    location: Literal["local", "cloud"] | None
    language: str | None
    tools: list[ToolSummary]
    created_at: str


class ConversationSummary(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int


def _storable(text: str, role: str = "user") -> str:
    masked = mask_keys(text)
    holds = holds_credential if role == "user" else reply_holds_credential
    return WITHHELD if holds(masked) else masked


def _title_from(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 1].rstrip() + "…"


def _message(row: sqlite3.Row) -> StoredMessage:
    tools = json.loads(row["tools_json"]) if row["tools_json"] else []
    return StoredMessage(
        id=row["id"],
        conversation_id=row["conversation_id"],
        role=row["role"],
        content=row["content"],
        status=row["status"],
        provider=row["provider"],
        model=row["model"],
        location=row["location"],
        language=row["language"],
        tools=[ToolSummary(**t) for t in tools],
        created_at=row["created_at"],
    )


class ConversationStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def exists(self, conversation_id: str) -> bool:
        return self._db.fetchone("SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)) is not None

    def create(self, first_text: str = "") -> str:
        conversation_id = uuid.uuid4().hex
        self._db.execute(
            "INSERT INTO conversations (id, title) VALUES (?, ?)",
            (conversation_id, _title_from(_storable(first_text))),
        )
        return conversation_id

    def add_message(
        self,
        conversation_id: str,
        role: Role,
        content: str,
        status: Status = "complete",
        *,
        provider: str | None = None,
        model: str | None = None,
        location: Literal["local", "cloud"] | None = None,
        language: str | None = None,
        tools: list[ToolSummary] | None = None,
    ) -> int:
        tools_json = json.dumps([t.model_dump() for t in tools]) if tools else None
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO messages (conversation_id, role, content, status, provider, model, "
                "location, language, tools_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation_id,
                    role,
                    _storable(content, role),
                    status,
                    provider,
                    model,
                    location,
                    language,
                    tools_json,
                ),
            )
            conn.execute(f"UPDATE conversations SET updated_at = {_NOW} WHERE id = ?", (conversation_id,))
            return int(cursor.lastrowid or 0)

    def history(self, conversation_id: str, limit: int = 40) -> list[StoredMessage]:
        """Recent user/assistant turns, oldest first, for building model context."""
        rows = self._db.fetchall(
            "SELECT * FROM messages WHERE conversation_id = ? AND role IN ('user', 'assistant') "
            "AND status IN ('complete', 'partial', 'cancelled') AND content != '' "
            "ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        )
        return [_message(r) for r in reversed(rows)]

    def messages(self, conversation_id: str, limit: int = 500) -> list[StoredMessage]:
        rows = self._db.fetchall(
            "SELECT * FROM (SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?) "
            "ORDER BY id",
            (conversation_id, limit),
        )
        return [_message(r) for r in rows]

    def page(self, limit: int = 50, offset: int = 0) -> list[ConversationSummary]:
        rows = self._db.fetchall(
            "SELECT c.id, c.title, c.created_at, c.updated_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count "
            "FROM conversations c ORDER BY c.updated_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return [ConversationSummary(**dict(r)) for r in rows]

    def delete(self, conversation_id: str) -> bool:
        return self._db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,)) > 0

    def purge_older_than(self, days: int, now: datetime | None = None) -> int:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
        stamp = cutoff.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return self._db.execute("DELETE FROM conversations WHERE updated_at < ?", (stamp,))

    @staticmethod
    def summarize_tools(results: list[dict[str, Any]]) -> list[ToolSummary]:
        return [ToolSummary(name=str(r["name"]), ok=bool(r["ok"])) for r in results]
