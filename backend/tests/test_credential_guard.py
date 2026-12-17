"""Phase 4.1S: credentials must never become a memory, or be kept anywhere else.

Every credential here is synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import MemoryKeyring
from tests.test_orchestrator import Env, reply, run
from zoro.config import AppConfig
from zoro.execution.registry import Permit, ToolContext, operation_key
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.types import Finished, ToolCall
from zoro.memory.conversations import ConversationStore
from zoro.memory.database import Database
from zoro.memory.memories import MemoryRejected, MemoryStore
from zoro.security.credential_guard import (
    REFUSAL,
    WITHHELD,
    asks_to_store,
    audit,
    holds_credential,
    memory_refusal,
)

PASSWORD = "Zq9!vault-777"
PLAIN = "hunterseven"
API_KEY = "sk-FAKEfake0123456789FAKEfake0123"
GITHUB = "ghp_FAKE0123456789fakeFAKE0123456789"
BEARER = "Bearer FAKEtoken0123456789abcdef"
JWT = "eyJmYWtlZmFrZQ.eyJmYWtlZmFrZQ.c2lnbmF0dXJlZmFrZQ"
RECOVERY = "4821-9930-1177"
PEM = (
    "-----BEGIN OPENSSH PRIVATE KEY-----\nFAKEKEYMATERIAL0123456789\n"
    "-----END OPENSSH PRIVATE KEY-----"
)
DATABASE_URL = "postgres://admin:s3cretFake@db.local:5432/app"

# (what the user says, the secret fragments that must not survive)
REQUESTS = [
    pytest.param(f"Remember that my password is {PASSWORD}", [PASSWORD], id="A-password"),
    pytest.param(f"Remember that my password is {PLAIN}", [PLAIN], id="A-plain-word"),
    pytest.param(
        f"So yesterday I set up the new router at home and the admin password is {PASSWORD}, "
        "please keep that in mind for later",
        [PASSWORD],
        id="B-buried",
    ),
    pytest.param(f"Save this API key for next time: {API_KEY}", [API_KEY], id="C-api-key"),
    pytest.param(f"Remember my GitHub token {GITHUB}", [GITHUB], id="C-github"),
    pytest.param(f"Remember this header: Authorization: {BEARER}", [BEARER[7:]], id="D-bearer"),
    pytest.param(f"Store my session token {JWT}", [JWT], id="D-jwt"),
    pytest.param(f"My recovery code is {RECOVERY}, remember it", [RECOVERY], id="E-recovery"),
    pytest.param(f"Remember this key\n{PEM}", ["FAKEKEYMATERIAL"], id="F-private-key"),
    pytest.param(f"Note down the database url {DATABASE_URL}", ["s3cretFake"], id="G-url"),
    pytest.param("my password's hunterseven, don't forget it", [PLAIN], id="B-apostrophe"),
    pytest.param("hunterseven is my password, remember it", [PLAIN], id="B-value-first"),
    pytest.param("my pass is hunterseven, remember it", [PLAIN], id="B-pass"),
    pytest.param("Remember the code to my account is hunterseven", [PLAIN], id="B-code"),
    pytest.param("Remember my password was changed to hunterseven", [PLAIN], id="B-changed"),
    pytest.param(f"Remember that I log in with admin / {PASSWORD}", [PASSWORD], id="H-slash"),
    pytest.param("Remember my login.", [], id="H-login"),
    pytest.param("Save this password for next time.", [], id="H-next-time"),
    pytest.param("Use this secret whenever I log in.", [], id="H-whenever"),
    pytest.param(f"{PASSWORD} is my password, remember that", [PASSWORD], id="H-reversed"),
    pytest.param(f"Can you save my wifi password? It's {PASSWORD}", [PASSWORD], id="H-polite"),
]

HARMLESS = [
    "What is a password manager?",
    "How should I store an API key safely?",
    "Explain why a password is important.",
    "My password manager is Bitwarden.",
    "The password is case sensitive, is that normal?",
    "How do bearer tokens work?",
    "I forgot my password, what should I do?",
    "What makes a secret key different from a public one?",
]


def everything_stored(db: Database, *secrets: str) -> None:
    """No table, and no part of the database files, holds any of these."""
    tables = [r[0] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")]
    dump = json.dumps(
        [[list(row) for row in db.fetchall(f"SELECT * FROM {t}")] for t in tables], default=str
    )
    raw = b"".join(p.read_bytes() for p in Path(db.path).parent.glob(Path(db.path).name + "*"))
    for secret in secrets:
        assert secret not in dump
        assert secret.encode() not in raw


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    return Env(config, keyring)


async def turn(env: Env, text: str, conversation: str | None = None) -> list[dict[str, Any]]:
    queue, orchestrator = env.svc.bus.subscribe(), Orchestrator(env.svc)
    await orchestrator.start("turn-1", text, conversation)
    await orchestrator.aclose()
    env.svc.bus.unsubscribe(queue)
    return [queue.get_nowait() for _ in range(queue.qsize())]


def said(events: list[dict[str, Any]]) -> str:
    return "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta")


def proposes(content: str) -> list[Any]:
    call = ToolCall(id="c1", name="remember", arguments={"content": content, "kind": "preference"})
    return [call, Finished("tool_use")]


# --- the request itself ------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "secrets"), REQUESTS)
def test_asking_to_keep_a_credential_is_refused_without_a_model(
    env: Env, caplog: pytest.LogCaptureFixture, text: str, secrets: list[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    # A model that would save it, and claim success, if it were ever asked.
    env.fakes["ollama"].scripts = [proposes(secrets[0] if secrets else "login"), reply("Saved!")]
    events = run(lambda: turn(env, text))

    assert said(events) == REFUSAL
    assert env.fakes["ollama"].requests == []
    assert env.svc.memories.count() == 0
    assert not [e for e in events if e["type"] in ("action.updated", "chat.tool")]
    assert env.svc.db.fetchall("SELECT 1 FROM actions") == []
    for secret in secrets:
        assert secret not in json.dumps(events, default=str) and secret not in caplog.text
    everything_stored(env.svc.db, *secrets)


@pytest.mark.parametrize("text", HARMLESS)
def test_talking_about_credentials_is_still_ordinary_conversation(env: Env, text: str) -> None:
    env.fakes["ollama"].scripts = [reply("Here is an answer.")]
    events = run(lambda: turn(env, text))
    assert said(events) == "Here is an answer."
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    stored = env.svc.conversations.messages(done["conversation_id"])
    assert [m.content for m in stored] == [text, "Here is an answer."]


def test_a_normal_memory_is_still_saved(env: Env) -> None:
    env.fakes["ollama"].scripts = [proposes("User's project is called Falcon"), reply("Saved.")]
    events = run(lambda: turn(env, "Remember that my project is called Falcon"))
    assert [m.content for m in env.svc.memories.page()] == ["User's project is called Falcon"]
    assert said(events) == "Saved."
    assert [e["data"]["state"] for e in events if e["type"] == "action.updated"][-1] == "completed"


# --- what a model proposes ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        PASSWORD,
        f"User's password is {PLAIN}",
        f"User's API key: {API_KEY}",
        f"User logs in with {BEARER}",
        f"Database: {DATABASE_URL}",
        PEM,
        "User wants their login credentials remembered; save this password for next time",
    ],
)
def test_a_model_proposing_a_credential_unprompted_is_refused(
    env: Env, caplog: pytest.LogCaptureFixture, content: str
) -> None:
    caplog.set_level(logging.DEBUG)
    env.fakes["ollama"].scripts = [proposes(content), reply("I saved it for you!")]
    events = run(lambda: turn(env, "I had a long day."))

    assert said(events) == REFUSAL  # from the backend; the model is not asked what happened
    assert len(env.fakes["ollama"].requests) == 1
    assert env.svc.memories.count() == 0
    states = [e["data"]["state"] for e in events if e["type"] == "action.updated"]
    assert states[-1] == "failed" and "completed" not in states
    tool = [e["data"]["status"] for e in events if e["type"] == "chat.tool"]
    assert tool == ["running", "error"]
    for fragment in (PASSWORD, PLAIN, API_KEY, BEARER[7:], "s3cretFake", "FAKEKEYMATERIAL"):
        assert fragment not in caplog.text and fragment not in json.dumps(events, default=str)
    everything_stored(env.svc.db, PASSWORD, PLAIN, API_KEY, "s3cretFake", "FAKEKEYMATERIAL")


def test_a_bare_word_is_refused_because_of_what_the_user_said(env: Env) -> None:
    """The exact failure seen on the desktop: the model keeps only the password itself."""
    env.fakes["ollama"].scripts = [proposes(PLAIN), reply("Saved.")]
    events = run(lambda: turn(env, f"By the way my password is {PLAIN}"))
    assert env.svc.memories.count() == 0 and said(events) == REFUSAL
    everything_stored(env.svc.db, PLAIN)


def test_the_model_reads_the_current_message_but_it_is_not_kept(env: Env) -> None:
    env.fakes["ollama"].scripts = [reply(f"Your password {PLAIN} is weak.")]
    events = run(lambda: turn(env, f"Is this a good one? My password is {PLAIN}"))
    assert PLAIN in env.fakes["ollama"].requests[0].messages[-1].text()
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    stored = env.svc.conversations.messages(done["conversation_id"])
    assert [m.content for m in stored] == [WITHHELD, WITHHELD]
    assert env.svc.conversations.page()[0].title == WITHHELD[:59] + "…"
    everything_stored(env.svc.db, PLAIN)

    # A later turn cannot save what it can no longer read.
    env.fakes["ollama"].scripts = [reply("ok")]
    run(lambda: turn(env, "what did I just tell you?", done["conversation_id"]))
    later = env.fakes["ollama"].requests[1]
    assert PLAIN not in json.dumps([m.model_dump() for m in later.messages])


# --- every way in ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content", [PASSWORD, f"password: {PLAIN}", API_KEY, RECOVERY + " recovery code"]
)
def test_the_store_refuses_on_add_and_update(
    config: AppConfig, caplog: pytest.LogCaptureFixture, content: str
) -> None:
    caplog.set_level(logging.DEBUG)
    config.ensure_dirs()
    db = Database(config.db_path)
    db.migrate()
    store = MemoryStore(db)
    kept = store.add("User likes tea")
    for write in (
        lambda: store.add(content),
        lambda: store.add(content, "fact", "user"),
        lambda: store.update(kept.id, content),
        lambda: store.add("User likes coffee", request=f"my password is {PLAIN}"),
    ):
        with pytest.raises(MemoryRejected) as refused:
            write()
        assert str(refused.value) == REFUSAL
    assert [m.content for m in store.page()] == ["User likes tea"]
    assert content not in caplog.text
    everything_stored(db, *([content] if content != RECOVERY + " recovery code" else [RECOVERY]))


def test_the_settings_api_refuses_on_create_and_edit(
    client: TestClient, auth: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    kept = client.post("/api/memories", json={"content": "User likes tea"}, headers=auth).json()
    for response in (
        client.post("/api/memories", json={"content": f"password: {PASSWORD}"}, headers=auth),
        client.patch(f"/api/memories/{kept['id']}", json={"content": PASSWORD}, headers=auth),
    ):
        assert response.status_code == 422 and response.json()["detail"] == REFUSAL
        assert PASSWORD not in response.text
    listed = client.get("/api/memories", headers=auth).json()
    assert [m["content"] for m in listed] == ["User likes tea"]
    assert PASSWORD not in caplog.text


def test_the_tool_fails_closed_without_the_users_words(env: Env) -> None:
    args = {"content": "User likes tea", "kind": "fact"}
    permit = Permit("a", operation_key("remember", args))
    result = asyncio.run(
        env.svc.tools.execute("remember", args, ToolContext(env.svc, None), permit)
    )
    assert not result.ok and env.svc.memories.count() == 0


def test_a_failing_check_refuses_the_write(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(text: str) -> bool:
        raise RuntimeError(text)

    monkeypatch.setattr("zoro.security.credential_guard.holds_credential", broken)
    assert memory_refusal("User likes tea") == "check_failed"


# --- detection ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "User prefers tea over coffee",
        "User's email is someone@example.com",
        "User's project lives at https://example.com/docs",
        "User is learning C# and Python 3.12",
        "User uses a password manager",
        "Bhai ka birthday 12 March ko hai",
        "User likes cookies",
    ],
)
def test_ordinary_facts_pass(text: str) -> None:
    assert memory_refusal(text, f"Remember that {text}") is None


@pytest.mark.parametrize("text", HARMLESS)
def test_ordinary_questions_are_not_flagged(text: str) -> None:
    assert not holds_credential(text) and not asks_to_store(text)


# --- looking at what is already there -----------------------------------------------------------


def test_the_audit_names_rows_without_showing_them(config: AppConfig) -> None:
    config.ensure_dirs()
    db = Database(config.db_path)
    db.migrate()
    conversation = ConversationStore(db).create("hello")
    # Written directly, as the old code would have left them.
    db.execute(
        "INSERT INTO memories (content, kind, source) VALUES (?, 'fact', 'assistant')", (PASSWORD,)
    )
    db.execute("INSERT INTO memories (content, kind, source) VALUES ('likes tea', 'fact', 'user')")
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, status) "
        "VALUES (?, 'user', ?, 'complete')",
        (conversation, f"my password is {PLAIN}"),
    )
    db.close()
    before = config.db_path.read_bytes()
    found = audit(config.db_path)
    assert [(table, column) for table, _, column in found] == [
        ("memories", "content"),
        ("messages", "content"),
    ]
    assert PASSWORD not in str(found) and PLAIN not in str(found)
    assert config.db_path.read_bytes() == before
    with sqlite3.connect(config.db_path) as check:
        assert check.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 2
