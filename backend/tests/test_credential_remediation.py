"""Phase 4.1S.4: the three high-severity findings of the 4.1S.3 review. Fabricated values only."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from tests.conftest import MemoryKeyring
from tests.test_credential_guard import (
    PLAIN,
    everything_stored,
    proposes,
    said,
    turn,
)
from tests.test_orchestrator import Env, reply, run
from zoro.config import AppConfig
from zoro.intelligence.errors import Offline
from zoro.intelligence.types import Finished, TextDelta
from zoro.security.credential_guard import (
    REFUSAL,
    WITHHELD,
    holds_credential,
    memory_refusal,
    reply_holds_credential,
)


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    return Env(config, keyring)


def conversation_of(events: list[dict[str, Any]]) -> str:
    return next(e["data"]["conversation_id"] for e in events if e["type"] == "chat.start")


def history(env: Env, conversation: str) -> list[str]:
    return [m.content for m in env.svc.conversations.messages(conversation)]


# (what the user says, the fragment that must not survive anywhere)
DISCLOSURES = [
    # the three bypasses the review demonstrated first
    (f"my pw is {PLAIN}", PLAIN),
    (f"my password - {PLAIN}", PLAIN),
    ('"password": "hunterseven"', PLAIN),
    # punctuation, spacing, capitals, markup, structured data
    (f"My PW is {PLAIN}.", PLAIN),
    (f"MY PASSWORD IS {PLAIN}", PLAIN),
    (f"my password   -   {PLAIN}", PLAIN),
    (f"my password – {PLAIN}", PLAIN),
    (f"my password → {PLAIN}", PLAIN),
    (f"my password => {PLAIN}", PLAIN),
    (f"**password**: {PLAIN}", PLAIN),
    (f"`pwd` = `{PLAIN}`", PLAIN),
    (f"<password>{PLAIN}</password>", PLAIN),
    ('{"user": "admin", "password": "hunterseven"}', PLAIN),
    ('"api_key": "hunterseven"', PLAIN),
    ("'db_password': 'hunterseven'", PLAIN),
    ("DB_PASSWORD=hunterseven", PLAIN),
    (f"passwd: {PLAIN}", PLAIN),
    # the value said in a sentence
    (f"I use {PLAIN} to log in", PLAIN),
    (f"I use {PLAIN} as my password", PLAIN),
    (f"The password I use is {PLAIN}", PLAIN),
    (f"My password will be {PLAIN}", PLAIN),
    (f"My password happens to be {PLAIN}", PLAIN),
    (f"my credentials are admin and {PLAIN}", PLAIN),
    ("the combination to my safe is 12-34-56", "12-34-56"),
    ("My pin number is 4821", "4821"),
    # asked to be kept, with no separator at all (finding 2)
    (f"Remember my password {PLAIN}", PLAIN),
    (f"Save my wifi password {PLAIN}", PLAIN),
    (f"my password {PLAIN}, remember it", PLAIN),
    (f"Remember that my pass word {PLAIN}", PLAIN),
    (f"Remember my login: admin / {PLAIN}", PLAIN),
    (f"Remember the password, it's {PLAIN}", PLAIN),
    ("Remember my recovery codes 4821 9930 1177", "9930"),
    # refused before and yet kept in history
    (f"mera password {PLAIN} hai", PLAIN),
    (f"मेरा पासवर्ड {PLAIN} है", PLAIN),
    (f"Add to memory: password {PLAIN}", PLAIN),
    (f"My gmail password {PLAIN}", PLAIN),
    (f"my password is now {PLAIN}", PLAIN),
    (f"I changed my password to {PLAIN}", PLAIN),
    (f"my password is: {PLAIN}", PLAIN),
    (f"| password | {PLAIN} |", PLAIN),
    (f"Pass: {PLAIN}", PLAIN),
    ("the wifi key is bluemango42", "bluemango42"),
    ("username admin password bluemango42", "bluemango42"),
    ("type bluemango42 when it asks for a password", "bluemango42"),
    ("otp 993012", "993012"),
    ("my card is 4111 1111 1111 1111", "4111 1111 1111 1111"),
]


@pytest.mark.parametrize(("text", "secret"), DISCLOSURES)
def test_a_disclosure_reaches_no_table_and_no_memory(
    env: Env, caplog: pytest.LogCaptureFixture, text: str, secret: str
) -> None:
    caplog.set_level(logging.DEBUG)
    # A model that tries to keep only the bare value, then repeats it.
    env.fakes["ollama"].scripts = [proposes(secret), reply(f"Saved {secret}.")]
    events = run(lambda: turn(env, text))

    assert env.svc.memories.count() == 0
    assert history(env, conversation_of(events))[0] == WITHHELD
    assert env.svc.conversations.page()[0].title == WITHHELD[:59] + "…"
    assert secret not in caplog.text
    everything_stored(env.svc.db, secret)


@pytest.mark.parametrize(
    "content",
    [
        PLAIN,
        f"User signs in with {PLAIN}",
        f"User's password {PLAIN}",
        f"User's pw - {PLAIN}",
        f"Login secret for the user: {PLAIN}",
    ],
)
def test_rewording_the_memory_does_not_get_it_past_the_guard(env: Env, content: str) -> None:
    env.fakes["ollama"].scripts = [proposes(content), reply("Saved.")]
    events = run(lambda: turn(env, f"By the way my pw is {PLAIN}"))
    assert env.svc.memories.count() == 0 and said(events) == REFUSAL
    everything_stored(env.svc.db, PLAIN)


@pytest.mark.parametrize(
    "content",
    [f"User's password {PLAIN}", f"wifi pw - {PLAIN}", f'"password": "{PLAIN}"'],
)
def test_an_unprompted_reworded_credential_is_refused(content: str) -> None:
    assert memory_refusal(content, "I had a long day.") is not None
    assert memory_refusal(content) is not None  # the settings screen, too


@pytest.mark.parametrize(
    "request_text",
    ["Keep in mind what I said about my pw", "Remember my token", "I changed my passcode today"],
)
def test_a_request_that_mentions_a_credential_allows_no_model_memory(request_text: str) -> None:
    assert memory_refusal(PLAIN, request_text) == "sensitive_request"


def test_the_two_message_path_is_closed(env: Env) -> None:
    env.fakes["ollama"].scripts = []
    first = run(lambda: turn(env, f"Remember my password {PLAIN}"))
    conversation = conversation_of(first)
    # All the model can read back is the placeholder.
    env.fakes["ollama"].scripts = [proposes(WITHHELD), reply("Saved.")]
    run(lambda: turn(env, "Remember what I just told you", conversation))
    seen = json.dumps([m.model_dump() for r in env.fakes["ollama"].requests for m in r.messages])
    # A refused request and ZORO's own refusal are left out of what a model sees.
    assert PLAIN not in seen
    assert env.svc.memories.count() == 0
    everything_stored(env.svc.db, PLAIN)


@pytest.mark.parametrize(
    "text",
    ["Remember my login.", "Save this password for next time.", "Can you remember my password?"],
)
def test_a_request_with_no_value_in_it_is_kept_as_context(env: Env, text: str) -> None:
    events = run(lambda: turn(env, text))
    assert history(env, conversation_of(events)) == [text, REFUSAL]


@pytest.mark.parametrize("failure", ["offline", "crash"])
def test_failure_paths_keep_nothing(
    env: Env, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    caplog.set_level(logging.DEBUG)
    if failure == "offline":  # the provider's own message quotes the request
        env.fakes["ollama"].scripts = [[TextDelta(f"{PLAIN} is "), Offline("ollama", PLAIN)]]
    else:

        class Exploding(list):  # type: ignore[type-arg]
            def pop(self, index: int = -1) -> Any:
                raise ValueError(f"could not handle {PLAIN}")

        env.fakes["ollama"].scripts = Exploding([[Finished("end")]])
    events = run(lambda: turn(env, f"Is this any good? my pw is {PLAIN}"))

    assert any(e["type"] == "chat.error" for e in events)
    assert history(env, conversation_of(events))[0] == WITHHELD
    assert PLAIN not in caplog.text
    everything_stored(env.svc.db, PLAIN)


# --- finding 3: ordinary text stays --------------------------------------------------------------

INSTRUCTIONAL = [
    'password = input("Enter password: ")',
    "import getpass\npassword = getpass.getpass()",
    'token = response.json()["access_token"]',
    'api_key = os.getenv("API_KEY")',
    "def login(user, password: str) -> bool:",
    "Set it in code: `password = os.environ['DB_PASSWORD']`",
    "In the config, api_key: YOUR_API_KEY goes on line 3.",
    "Connect with postgres://user:password@localhost:5432/db",
    "An example: Authorization: Bearer <your-token-here>",
    "Your API key is found under Settings.",
    "Your password was rejected by the server.",
    "Forgot password: click the link below.",
    "The default router password is admin.",
    "Passwords are sensitive data.",
    "Your token is automatically refreshed.",
    "The password is hashed with bcrypt and rotated monthly.",
    "A strong password is long. Never reuse one, and keep it in a password manager.",
]


@pytest.mark.parametrize("answer", INSTRUCTIONAL)
def test_an_instructional_reply_is_kept_exactly(env: Env, answer: str) -> None:
    env.fakes["ollama"].scripts = [reply(answer)]
    events = run(lambda: turn(env, "How do I read a password in Python?"))
    assert history(env, conversation_of(events))[1] == answer


@pytest.mark.parametrize(
    "answer",
    [
        "-----BEGIN RSA PRIVATE KEY-----\nMIIFAKEFAKEFAKE\n-----END RSA PRIVATE KEY-----",
        "Use ghp_FAKE0123456789fakeFAKE0123456789 to push.",
        "Connect with postgres://admin:s3cretFake@db.local:5432/app",
        "Send Authorization: Bearer FAKEtoken0123456789abcdef",
    ],
)
def test_a_reply_that_contains_a_real_credential_is_not_kept(env: Env, answer: str) -> None:
    assert reply_holds_credential(answer)
    env.fakes["ollama"].scripts = [reply(answer)]
    events = run(lambda: turn(env, "How do I connect?"))
    stored = history(env, conversation_of(events))[1]
    # Masked in place where the shape allows it, otherwise replaced as a whole.
    assert stored == WITHHELD or "[REDACTED]" in stored
    for secret in ("MIIFAKE", "ghp_FAKE", "s3cretFake", "FAKEtoken"):
        assert secret not in stored


@pytest.mark.parametrize(
    "text",
    # Said by the user, "the router password is admin." does state a value.
    [t for t in INSTRUCTIONAL if "router" not in t]
    + [
        "How should I choose a password?",
        "Explain password hashing - and why salting matters.",
        "Our documentation says passwords must be at least 12 characters.",
        "I use my fingerprint to log in",
        "I use a password manager to log in",
        "My password manager is Bitwarden.",
        "I reset my password - it works now.",
        "The login is slow and annoying.",
        "I like the combination of mango and chili.",
        "My pin code is in Delhi",
        "Note the token expiry is 15 minutes",
        "Save the password reset email template to drafts",
        "Store passwords hashed with sha256",
        "Can you keep the SSH keys section short?",
        "Keep the secrets out of git",
        "def check(password): return len(password) >= 12",
        "How do I reset my password quickly",
    ],
)
def test_talk_about_passwords_is_not_a_disclosure(text: str) -> None:
    assert not holds_credential(text)


@pytest.mark.parametrize(
    "fact",
    [
        "User prefers tea over coffee",
        "User uses a password manager",
        "User is fixing the login page",
        "User's secret santa is Priya",
        "User likes the combination of mango and chili",
        "User's project is called Falcon",
    ],
)
def test_ordinary_memories_still_save(fact: str) -> None:
    assert memory_refusal(fact, f"Remember that {fact}") is None


def test_long_input_is_checked_quickly() -> None:
    import time

    for text in ("a" * 8000, "eyJ" + "a" * 7990, "password - " * 700, "I use " * 1300):
        started = time.perf_counter()
        holds_credential(text)
        reply_holds_credential(text)
        assert time.perf_counter() - started < 0.15
