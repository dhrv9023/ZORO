"""Phase 2.3: conversations, memories (FTS5 trigram), usage ledger, secret filter, retention."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from zoro.intelligence.types import Usage
from zoro.memory.conversations import ConversationStore, ToolSummary
from zoro.memory.database import MIGRATIONS, Database
from zoro.memory.memories import MemoryRejected, MemoryStore, fts_query
from zoro.memory.retention import purge_once
from zoro.memory.settings_store import SettingsPatch, SettingsStore
from zoro.memory.usage import UsageLedger
from zoro.security.secret_filter import secret_reason


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "s.db")
    database.migrate()
    yield database
    database.close()


def test_v2_schema(db: Database) -> None:
    assert db.schema_version == len(MIGRATIONS) >= 2
    names = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master")}
    assert {"conversations", "messages", "memories", "memories_fts", "usage_ledger"} <= names


# --- secret filter -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "my password is hunter22",
        "mera password abc123 hai",
        "wifi pwd: s3cret!",
        "card 4111 1111 1111 1111",
        "groq key gsk_abcdefghijklmnop1234",
        "aadhaar 1234 5678 9012",
        "-----BEGIN RSA PRIVATE KEY-----",
    ],
)
def test_secret_filter_flags(text: str) -> None:
    assert secret_reason(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "I prefer tea over coffee",
        "My pin code is in Delhi",
        "call me at 9876543210",
        "मुझे हिंदी गाने पसंद हैं",
        "order 1234567890123 shipped",  # 13 digits, fails Luhn
    ],
)
def test_secret_filter_allows(text: str) -> None:
    assert secret_reason(text) is None


# --- conversations -------------------------------------------------------------------------


def test_conversation_history_and_listing(db: Database) -> None:
    store = ConversationStore(db)
    cid = store.create("  What is   the weather like today in New Delhi and also tomorrow morning please?  ")
    store.add_message(cid, "user", "hello")
    store.add_message(cid, "assistant", "hi there", provider="ollama", model="qwen2.5:3b", location="local",
                      tools=[ToolSummary(name="get_datetime", ok=True)])
    store.add_message(cid, "notice", "Switched to local model")
    store.add_message(cid, "assistant", "", status="error")
    store.add_message(cid, "user", "my key is sk-ant-abcdefghijklmnop")

    history = store.history(cid)
    assert [m.role for m in history] == ["user", "assistant", "user"]
    assert "abcdefghijklmnop" not in history[-1].content  # keys are masked before storage
    assert history[1].tools == [ToolSummary(name="get_datetime", ok=True)]
    assert len(store.messages(cid)) == 5

    [summary] = store.page()
    assert summary.message_count == 5
    assert summary.title.startswith("What is the weather") and len(summary.title) <= 60

    assert store.delete(cid)
    assert db.fetchone("SELECT COUNT(*) AS n FROM messages")["n"] == 0  # type: ignore[index]
    assert not store.delete(cid)


def test_conversation_purge(db: Database) -> None:
    store = ConversationStore(db)
    old, new = store.create("old"), store.create("new")
    db.execute("UPDATE conversations SET updated_at = '2020-01-01T00:00:00.000Z' WHERE id = ?", (old,))
    assert store.purge_older_than(90) == 1
    assert not store.exists(old) and store.exists(new)


# --- memories ------------------------------------------------------------------------------


def test_memory_add_dedupe_and_reject(db: Database) -> None:
    store = MemoryStore(db)
    first = store.add("User prefers  tea over coffee", kind="preference")
    again = store.add("user prefers tea over coffee")
    assert again.id == first.id and store.count() == 1
    with pytest.raises(MemoryRejected):
        store.add("my password is hunter22")
    with pytest.raises(MemoryRejected):
        store.add("   ")
    with pytest.raises(MemoryRejected):
        store.add("x" * 501)


def test_memory_search_multilingual(db: Database) -> None:
    store = MemoryStore(db)
    tea = store.add("User prefers chai over coffee")
    hindi = store.add("उपयोगकर्ता को पुराने हिंदी गाने पसंद हैं")
    roman = store.add("Bhai ka birthday 12 March ko hai")

    assert [m.id for m in store.search("what about coffee?")] == [tea.id]
    assert [m.id for m in store.search("हिंदी गाने")] == [hindi.id]
    assert [m.id for m in store.search("birthday kab")] == [roman.id]
    assert {m.id for m in store.search("hai")} == {tea.id, roman.id}  # substring: c-hai, hai
    assert [m.id for m in store.search("12")] == [roman.id]  # short query: LIKE fallback
    assert store.search("   ") == []

    store.update(tea.id, "User prefers green tea")
    assert store.search("coffee") == []
    assert [m.id for m in store.search("green")] == [tea.id]
    store.delete(tea.id)
    assert store.search("green") == []

    store.touch([roman.id])
    assert store.get(roman.id).last_used_at is not None


def test_fts_query_quotes_terms() -> None:
    assert fts_query('hi "yo" ok') is None
    assert fts_query('coffee "tea"') == '"coffee" OR "tea"'
    assert fts_query("AND OR NOT coffee") == '"and" OR "not" OR "coffee"'


# --- usage + retention ---------------------------------------------------------------------


def test_usage_ledger(db: Database) -> None:
    ledger = UsageLedger(db)
    now = datetime(2026, 12, 2, tzinfo=UTC)
    ledger.record("ollama", "qwen2.5:3b", "free", Usage(100, 20), 0.0, now=now)
    ledger.record("claude", "claude-haiku-5-5", "paid", Usage(1000, 200), 0.0002, now=now)
    ledger.record("claude", "claude-haiku-5-5", "paid", Usage(10, 2, estimated=True), 0.01,
                  now=now - timedelta(days=40))
    assert ledger.paid_spend("2026-12") == pytest.approx(0.0002)
    summary = ledger.month_summary("2026-12")
    assert summary.paid_usd == pytest.approx(0.0002)
    assert {p.provider: p.requests for p in summary.providers} == {"claude": 1, "ollama": 1}
    assert ledger.month_summary("2026-10").providers[0].estimated_requests == 1


def test_retention_uses_setting(db: Database) -> None:
    conversations, usage, settings = ConversationStore(db), UsageLedger(db), SettingsStore(db)
    cid = conversations.create("x")
    db.execute(
        "UPDATE conversations SET updated_at = ? WHERE id = ?",
        ((datetime.now(UTC) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), cid),
    )
    assert purge_once(conversations, usage, settings) == (0, 0)
    settings.update(SettingsPatch(history_retention_days=7))
    assert purge_once(conversations, usage, settings) == (1, 0)
