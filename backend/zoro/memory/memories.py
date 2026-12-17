"""Long-term memories: short facts and preferences, searchable with SQLite FTS5 (trigram).

Trigram search matches substrings in any script (English, Devanagari, Roman Hindi) but needs
at least 3 characters per term; shorter queries fall back to LIKE.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Literal

from pydantic import BaseModel

from zoro.memory.database import Database
from zoro.security.credential_guard import REFUSAL, memory_refusal

log = logging.getLogger(__name__)

Kind = Literal["fact", "preference", "note"]
Source = Literal["assistant", "user"]

MAX_LENGTH = 500
MAX_MEMORIES = 2000
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
_TERM = re.compile(r"[^\s\"'`.,;:!?()\[\]{}<>]+")


class Memory(BaseModel):
    id: int
    content: str
    kind: Kind
    source: Source
    created_at: str
    updated_at: str
    last_used_at: str | None


class MemoryRejected(ValueError):
    pass


class MemoryNotFound(LookupError):
    pass


def _memory(row: sqlite3.Row) -> Memory:
    return Memory(**dict(row))


def _clean(content: str, request: str | None = None) -> str:
    """The only way text reaches the table: every write goes through here."""
    text = " ".join(content.split())
    if not text:
        raise MemoryRejected("Memory is empty")
    if len(text) > MAX_LENGTH:
        raise MemoryRejected(f"Memory is longer than {MAX_LENGTH} characters")
    reason = memory_refusal(content, request) or memory_refusal(text)
    if reason:
        log.info("Refused a memory write: %s", reason)
        raise MemoryRejected(REFUSAL)
    return text


def fts_query(query: str) -> str | None:
    """An FTS5 MATCH expression OR-ing every term of 3+ characters, or None if there are none."""
    terms = [t for t in _TERM.findall(query.lower()) if len(t) >= 3]
    if not terms:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in dict.fromkeys(terms))


class MemoryStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        content: str,
        kind: Kind = "fact",
        source: Source = "assistant",
        *,
        request: str | None = None,
    ) -> Memory:
        """`request` is what the user said, when a model is the one proposing the memory."""
        text = _clean(content, request)
        existing = self._db.fetchone("SELECT * FROM memories WHERE lower(content) = lower(?)", (text,))
        if existing is not None:
            self._db.execute(f"UPDATE memories SET updated_at = {_NOW} WHERE id = ?", (existing["id"],))
            return self.get(int(existing["id"]))
        if self.count() >= MAX_MEMORIES:
            raise MemoryRejected(f"Memory is full ({MAX_MEMORIES}); delete some in Settings")
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO memories (content, kind, source) VALUES (?, ?, ?)", (text, kind, source)
            )
            new_id = int(cursor.lastrowid or 0)
        return self.get(new_id)

    def get(self, memory_id: int) -> Memory:
        row = self._db.fetchone("SELECT * FROM memories WHERE id = ?", (memory_id,))
        if row is None:
            raise MemoryNotFound(memory_id)
        return _memory(row)

    def contains(self, content: str) -> bool:
        text = " ".join(content.split())
        row = self._db.fetchone("SELECT 1 FROM memories WHERE lower(content) = lower(?)", (text,))
        return row is not None

    def update(self, memory_id: int, content: str) -> Memory:
        text = _clean(content)
        changed = self._db.execute(
            f"UPDATE memories SET content = ?, updated_at = {_NOW} WHERE id = ?", (text, memory_id)
        )
        if not changed:
            raise MemoryNotFound(memory_id)
        return self.get(memory_id)

    def delete(self, memory_id: int) -> bool:
        return self._db.execute("DELETE FROM memories WHERE id = ?", (memory_id,)) > 0

    def count(self) -> int:
        row = self._db.fetchone("SELECT COUNT(*) AS n FROM memories")
        return int(row["n"]) if row else 0

    def page(self, limit: int = 100, offset: int = 0) -> list[Memory]:
        rows = self._db.fetchall(
            "SELECT * FROM memories ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?", (limit, offset)
        )
        return [_memory(r) for r in rows]

    def search(self, query: str, limit: int = 5) -> list[Memory]:
        match = fts_query(query)
        if match is not None:
            rows = self._db.fetchall(
                "SELECT m.* FROM memories_fts f JOIN memories m ON m.id = f.rowid "
                "WHERE memories_fts MATCH ? ORDER BY bm25(memories_fts) LIMIT ?",
                (match, limit),
            )
        else:
            needle = query.strip()
            if not needle:
                return []
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = self._db.fetchall(
                "SELECT * FROM memories WHERE content LIKE ? ESCAPE '\\' ORDER BY updated_at DESC LIMIT ?",
                (f"%{escaped}%", limit),
            )
        return [_memory(r) for r in rows]

    def touch(self, ids: list[int]) -> None:
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        self._db.execute(f"UPDATE memories SET last_used_at = {_NOW} WHERE id IN ({placeholders})", ids)
