from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

log = logging.getLogger(__name__)

P = ParamSpec("P")
T = TypeVar("T")

# A migration is either a script split on ";" (only safe without triggers) or an explicit
# sequence of statements. Append-only: never edit a shipped migration.
Migration = str | Sequence[str]

MIGRATIONS: list[Migration] = [
    # v1 (Phase 1)
    """
    CREATE TABLE settings (
        key        TEXT PRIMARY KEY,
        value      TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    """,
    # v2 (Phase 2): conversations, memories with full-text search, usage ledger
    [
        """
        CREATE TABLE conversations (
            id         TEXT PRIMARY KEY,
            title      TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """,
        "CREATE INDEX idx_conversations_updated ON conversations(updated_at)",
        """
        CREATE TABLE messages (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'notice')),
            content         TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'complete'
                            CHECK (status IN ('complete', 'partial', 'error', 'cancelled')),
            provider        TEXT,
            model           TEXT,
            location        TEXT CHECK (location IS NULL OR location IN ('local', 'cloud')),
            language        TEXT,
            tools_json      TEXT,
            created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        )
        """,
        "CREATE INDEX idx_messages_conversation ON messages(conversation_id, id)",
        """
        CREATE TABLE memories (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            content      TEXT NOT NULL,
            kind         TEXT NOT NULL DEFAULT 'fact' CHECK (kind IN ('fact', 'preference', 'note')),
            source       TEXT NOT NULL DEFAULT 'assistant' CHECK (source IN ('assistant', 'user')),
            created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            last_used_at TEXT
        )
        """,
        """
        CREATE VIRTUAL TABLE memories_fts USING fts5(
            content, content='memories', content_rowid='id', tokenize='trigram'
        )
        """,
        """
        CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
        END
        """,
        """
        CREATE TRIGGER memories_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.id, old.content);
        END
        """,
        """
        CREATE TRIGGER memories_au AFTER UPDATE OF content ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.id, old.content);
            INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
        END
        """,
        """
        CREATE TABLE usage_ledger (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            month              TEXT NOT NULL,
            provider           TEXT NOT NULL,
            model              TEXT NOT NULL,
            cost_class         TEXT NOT NULL CHECK (cost_class IN ('free', 'paid', 'unknown')),
            input_tokens       INTEGER NOT NULL DEFAULT 0,
            output_tokens      INTEGER NOT NULL DEFAULT 0,
            cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0,
            estimated          INTEGER NOT NULL DEFAULT 0,
            cost_usd           REAL NOT NULL DEFAULT 0,
            conversation_id    TEXT
        )
        """,
        "CREATE INDEX idx_usage_month ON usage_ledger(month, provider)",
    ],
    # v3: reserved, deliberately empty. An unreleased build already used this number on the
    # developer's own database, so anything placed here would silently be skipped there.
    [],
    # v4 (Phase 4.1): actions, their approvals and an append-only history
    [
        """
        CREATE TABLE actions (
            id                  TEXT PRIMARY KEY,
            request_id          TEXT NOT NULL,
            call_id             TEXT,
            conversation_id     TEXT,
            user_request        TEXT NOT NULL DEFAULT '',
            intent              TEXT NOT NULL,
            intent_confidence   REAL NOT NULL,
            intent_reason       TEXT NOT NULL,
            description         TEXT NOT NULL,
            tool                TEXT,
            parameters_json     TEXT,
            operation_key       TEXT,
            permission          TEXT CHECK (permission IN ('read_only', 'reversible', 'sensitive')),
            idempotent          INTEGER NOT NULL DEFAULT 0,
            state               TEXT NOT NULL CHECK (state IN (
                                    'created', 'planning', 'awaiting_approval', 'ready', 'running',
                                    'verifying', 'completed', 'partially_completed', 'failed',
                                    'cancelled', 'unknown')),
            result              TEXT,
            verification        TEXT NOT NULL DEFAULT 'pending' CHECK (verification IN (
                                    'pending', 'verified', 'contradicted', 'partial',
                                    'inconclusive', 'unavailable')),
            verification_detail TEXT NOT NULL DEFAULT '',
            error_code          TEXT,
            error_message       TEXT,
            cancel_requested_at TEXT,
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_actions_conversation ON actions(conversation_id, created_at)",
        "CREATE INDEX idx_actions_operation ON actions(operation_key, created_at)",
        # One request never creates the same side-effecting operation twice.
        """
        CREATE UNIQUE INDEX idx_actions_once ON actions(request_id, operation_key)
        WHERE operation_key IS NOT NULL AND permission != 'read_only'
        """,
        """
        CREATE TABLE action_events (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            action_id  TEXT NOT NULL REFERENCES actions(id),
            kind       TEXT NOT NULL CHECK (kind IN (
                           'created', 'state', 'approval', 'execution', 'verification', 'cancel')),
            from_state TEXT,
            to_state   TEXT,
            detail     TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_action_events_action ON action_events(action_id, id)",
        """
        CREATE TRIGGER action_events_no_update BEFORE UPDATE ON action_events BEGIN
            SELECT RAISE(ABORT, 'action history is append-only');
        END
        """,
        """
        CREATE TRIGGER action_events_no_delete BEFORE DELETE ON action_events BEGIN
            SELECT RAISE(ABORT, 'action history is append-only');
        END
        """,
        """
        CREATE TABLE action_approvals (
            id            TEXT PRIMARY KEY,
            action_id     TEXT NOT NULL UNIQUE REFERENCES actions(id),
            operation_key TEXT NOT NULL,
            status        TEXT NOT NULL CHECK (status IN (
                              'pending', 'approved', 'denied', 'expired', 'used')),
            requested_at  TEXT NOT NULL,
            expires_at    TEXT NOT NULL,
            decided_at    TEXT,
            used_at       TEXT
        )
        """,
        # Deleting a conversation also removes what the user said from the action log.
        """
        CREATE TRIGGER actions_forget_conversation AFTER DELETE ON conversations BEGIN
            UPDATE actions SET user_request = '',
                description = COALESCE(tool, 'Requested operation'), parameters_json = NULL, result = NULL, conversation_id = NULL
            WHERE conversation_id = old.id;
        END
        """,
    ],
]


class Database:
    """Thread-safe wrapper around a single SQLite connection.

    Methods are synchronous; async code must call them through `run()` so the event loop
    never blocks on disk I/O.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self, migrations: Sequence[Migration] | None = None) -> None:
        steps = MIGRATIONS if migrations is None else migrations
        with self._lock:
            current = self.schema_version
            for version, migration in enumerate(steps[current:], start=current + 1):
                log.info("Applying database migration %d", version)
                self._conn.execute("BEGIN")
                try:
                    for statement in _statements(migration):
                        self._conn.execute(statement)
                    self._conn.execute(f"PRAGMA user_version = {version}")
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
            return row

    async def run(self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run a blocking database function on a worker thread."""
        return await asyncio.to_thread(fn, *args, **kwargs)

    def ping(self) -> bool:
        try:
            with self._lock:
                self._conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            log.exception("Database ping failed")
            return False

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _statements(migration: Migration) -> list[str]:
    if isinstance(migration, str):
        return [s.strip() for s in migration.split(";") if s.strip()]
    return [s.strip() for s in migration if s.strip()]
