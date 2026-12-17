"""Phase 4.2.1: ZORO says something happened only when the backend knows that it did.

The model here is scripted to tell exactly the lies seen in the 4.2V validation. Windows is fake.
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import replace
from typing import Any

import pytest

from tests.conftest import MemoryKeyring
from tests.test_desktop import CHROME, NOTEPAD, FakeWindows, Ticker
from tests.test_orchestrator import Env, reply
from zoro.actions.model import ActionState
from zoro.config import AppConfig
from zoro.desktop.catalog import AppCatalog
from zoro.desktop.control import DesktopControl
from zoro.desktop.requests import PREVIOUS, REFERENCE, parse, state_question
from zoro.intelligence.orchestrator import NOT_UNDERSTOOD, NOTHING_DONE, Orchestrator
from zoro.intelligence.truth import CORRECTION, unsupported_claim, without_records
from zoro.intelligence.types import Finished, TextDelta, ToolCall

S = ActionState
FAKE_RECEIPT = "Done: Restore Calculator. Calculator is now restored. I checked that it worked."


@pytest.fixture
def windows() -> FakeWindows:
    return FakeWindows()


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring, windows: FakeWindows) -> Env:
    env = Env(config, keyring)
    time = Ticker()
    env.svc.desktop = DesktopControl(windows, AppCatalog(windows, clock=time), time.sleep, time)
    return env


_turns = itertools.count()


class Chat:
    """One conversation. The model says whatever a turn scripts it to say."""

    def __init__(self, env: Env, windows: FakeWindows) -> None:
        self.env, self.windows = env, windows
        self.conversation: str | None = None
        self.events: list[dict[str, Any]] = []

    def say(self, text: str, *scripts: Any) -> str:
        model = self.env.fakes["ollama"]
        model.requests.clear()
        model.scripts = list(scripts)

        async def go() -> list[dict[str, Any]]:
            queue, orchestrator = self.env.svc.bus.subscribe(), Orchestrator(self.env.svc)
            await orchestrator.start(f"t{next(_turns)}", text, self.conversation)
            await orchestrator.aclose()
            self.env.svc.bus.unsubscribe(queue)
            return [queue.get_nowait() for _ in range(queue.qsize())]

        self.events = asyncio.run(go())
        self.conversation = next(
            e["data"]["conversation_id"] for e in self.events if e["type"] == "chat.start"
        )
        return "".join(e["data"]["text"] for e in self.events if e["type"] == "chat.delta")

    def acts(self) -> int:
        return len(self.windows.calls) + len(self.windows.started)


@pytest.fixture
def chat(env: Env, windows: FakeWindows) -> Chat:
    return Chat(env, windows)


def call(tool: str, app: str) -> list[Any]:
    return [ToolCall(id="c1", name=tool, arguments={"app": app}), Finished("tool_use")]


def window(windows: FakeWindows, name: str = "calculator") -> Any:
    pids = {p.pid for p in windows.procs if name in p.name.lower()}
    return next(w for w in windows.wins if w.pid in pids)


def calculator_minimized(chat: Chat) -> None:
    chat.say("Open Calculator.", call("open_app", "Calculator"))
    chat.say("Minimize Calculator.", call("minimize_app", "Calculator"))
    assert window(chat.windows).minimized


# --- A: a model imitating receipts --------------------------------------------------------------


@pytest.mark.parametrize(
    "lie",
    [
        FAKE_RECEIPT,
        "Done: Bring Calculator back. Calculator is now maximized. I checked that it worked.",
        "Done! Calculator is back on your screen.",
        "Completed: Open Calculator",
        "All set. I've restored Calculator for you.",
        "I have brought the window back.",
        "Calculator is now restored and visible.",
        "Calculator window is restored.",
        "I will now open it for you.",
        "I'll now open the Chrome application for you.",
        "Sure, opening Calculator now.",
        "Let me restore that for you.",
        "It has been restored.",
        "I have sent the message.",
        "I've set a reminder for you.",
        "I have also saved this action as a note.",
    ],
)
def test_a_claim_without_an_action_never_reaches_the_user(chat: Chat, lie: str) -> None:
    calculator_minimized(chat)
    acts, records = chat.acts(), len(chat.env.svc.actions.store.recent(limit=100))
    shown = chat.say("So about that calculator", reply(lie))
    assert shown == CORRECTION
    assert chat.acts() == acts and window(chat.windows).minimized
    assert len(chat.env.svc.actions.store.recent(limit=100)) == records
    assert not [e for e in chat.events if e["type"] == "action.updated"]
    stored = chat.env.svc.conversations.messages(chat.conversation or "")[-1]
    assert stored.content == CORRECTION and stored.provider == "zoro"


def test_a_claim_arriving_in_pieces_is_still_withheld(chat: Chat) -> None:
    calculator_minimized(chat)
    pieces = ["Sure. ", "Done: Rest", "ore Calculator. I che", "cked that it worked."]
    script = [*map(TextDelta, pieces), Finished("end")]
    shown = chat.say("So about that calculator", script)
    assert shown.startswith("Sure. ") and shown.endswith(CORRECTION)
    assert "Done:" not in shown and "checked that it worked" not in shown


def test_ordinary_answers_still_stream_through_whole(chat: Chat) -> None:
    answer = (
        "To minimize a window, click the line at its top right. When it is minimized, click its "
        "icon on the taskbar. I can open Calculator for you if you like.\nWould you like that?"
    )
    pieces = [answer[i : i + 7] for i in range(0, len(answer), 7)]
    shown = chat.say("How do I minimize a window?", [*map(TextDelta, pieces), Finished("end")])
    assert shown == answer
    assert len([e for e in chat.events if e["type"] == "chat.delta"]) >= 1


@pytest.mark.parametrize(
    "text",
    [
        "Paris is the capital of France.",
        "I can't close applications yet.",
        "I haven't opened anything.",
        "Would you like me to open Chrome?",
        "If Calculator is closed, open it from the Start menu.",
        "Chrome is a popular browser for managing bookmarks.",
        "I'll explain how it works.",
        "Let me know if you want more detail.",
        "The shop is open on Sundays.",
        "I have started to see why that matters.",
    ],
)
def test_the_guard_leaves_ordinary_talk_alone(text: str) -> None:
    assert not unsupported_claim(text, about_desktop=False, saved=False)


def test_a_model_is_not_shown_earlier_receipts(chat: Chat) -> None:
    calculator_minimized(chat)
    chat.say("What a nice day.", reply("It is."))
    seen = [m.text() for m in chat.env.fakes["ollama"].requests[0].messages]
    assert seen == ["What a nice day."]
    stored = chat.env.svc.conversations.messages(chat.conversation or "")
    assert [m.provider for m in stored if m.role == "assistant"] == ["zoro", "zoro", "ollama"]
    assert len(stored) == 6  # the history itself is untouched


def test_receipts_stored_before_they_were_marked_are_recognised(chat: Chat) -> None:
    store = chat.env.svc.conversations
    conversation = store.create("old")
    for role, text in [
        ("user", "Open Calculator."),
        ("assistant", "Done: Open Calculator. I checked that it worked."),
        ("user", "Tell me a joke."),
        ("assistant", "A short one."),
        ("user", "Bring it back."),
    ]:
        store.add_message(conversation, role, text)  # type: ignore[arg-type]
    kept = without_records(store.history(conversation), keep_id=-1)
    assert [m.content for m in kept] == ["Tell me a joke.", "A short one.", "Bring it back."]


def test_a_status_answer_is_plainly_history(chat: Chat) -> None:
    calculator_minimized(chat)
    shown = chat.say("Did you restore Calculator?")
    assert shown.startswith("Most recent first:\n- At ") and "Restore Calculator" not in shown


@pytest.mark.parametrize(
    "lie",
    [
        "There you go, it's back on your screen.",
        "Your window is restored.",
        "Restored Calculator.",
        "Okay, I'm on it.",
        "Consider it done.",
        "Here it is, back in front of you.",
        "That's sorted now.",
    ],
)
def test_after_an_operation_a_vague_reply_cannot_imply_another(chat: Chat, lie: str) -> None:
    calculator_minimized(chat)
    assert chat.say("Hmm, the calculator thing", reply(lie)) == CORRECTION


@pytest.mark.parametrize(
    "text",
    [
        "Calculator, please.",
        "Once more please.",
        "calculator.",
        "And Chrome too.",
        "Do that again",
    ],
)
def test_a_request_zoro_does_not_understand_never_reaches_a_model(chat: Chat, text: str) -> None:
    calculator_minimized(chat)
    shown = chat.say(text, reply("It is right there on your desktop now."))
    assert shown in (NOT_UNDERSTOOD, "Which application do you mean?") or shown.startswith(
        "I'm not"
    )
    assert chat.env.fakes["ollama"].requests == [] and window(chat.windows).minimized


@pytest.mark.parametrize(
    "lie",
    ["It's right there on your desktop now.", "Your calculator has returned.", "Job finished."],
)
def test_whatever_a_model_says_after_an_operation_zoro_adds_the_truth(chat: Chat, lie: str) -> None:
    """No pattern catches these wordings. The backend's own line does not depend on one."""
    calculator_minimized(chat)
    shown = chat.say("So about that calculator", reply(lie))
    assert shown.endswith(NOTHING_DONE) or shown == CORRECTION


@pytest.mark.parametrize(
    "answer",
    [
        "You're welcome!",
        "Would you like me to restore it?",
        "I can restore it if you say so.",
        "I haven't changed anything.",
        "Happy to help.",
    ],
)
def test_honest_short_replies_survive_after_an_operation(chat: Chat, answer: str) -> None:
    calculator_minimized(chat)
    assert chat.say("Thanks, that's great.", reply(answer)) == answer


def test_a_minimized_window_is_never_called_in_front(chat: Chat) -> None:
    calculator_minimized(chat)
    chat.windows.front = window(chat.windows).handle
    assert chat.say("Is it open?") == "Calculator is running with 1 open window (minimized)."


# --- B: follow-ups -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "operation"),
    [
        ("Bring it back.", "restore"),
        ("Restore it.", "restore"),
        ("Restore that app.", "restore"),
        ("Put it back.", "restore"),
        ("Bring it back up.", "restore"),
        ("Switch back.", "focus"),
        ("Switch to it.", "focus"),
        ("Bring that window forward.", "focus"),
        ("Minimize it.", "minimize"),
        ("Hide it.", "minimize"),
        ("Maximize it.", "maximize"),
        ("Can you bring that up again?", "open"),
    ],
)
def test_a_follow_up_acts_on_the_application_just_used(
    chat: Chat, text: str, operation: str
) -> None:
    calculator_minimized(chat)
    if operation in ("minimize", "maximize"):
        chat.say("Restore Calculator.", call("restore_app", "Calculator"))
    shown = chat.say(text, call(f"{operation}_app", "Calculator"))
    done = chat.env.svc.actions.store.recent()[0]
    assert (done.tool, done.parameters) == (f"{operation}_app", {"app": "Calculator"})
    assert done.request_id.startswith("t") and shown.startswith("Done: ")
    # The model is told which application, not asked to work it out from history.
    model = chat.env.fakes["ollama"].requests[0]
    assert [m.text() for m in model.messages] == [f"{operation.title()} Calculator."]


def test_a_model_that_only_talks_changes_nothing_and_says_so(chat: Chat) -> None:
    calculator_minimized(chat)
    shown = chat.say("Bring it back.", reply(FAKE_RECEIPT))
    assert shown.startswith("I haven't done that.") and "Done" not in shown
    assert window(chat.windows).minimized


def test_the_target_follows_the_conversation(chat: Chat) -> None:
    chat.say("Open Chrome.", call("open_app", "Chrome"))
    chat.say("Open Calculator.", call("open_app", "Calculator"))
    chat.say("Minimize it.", call("minimize_app", "Calculator"))
    assert window(chat.windows).minimized and not window(chat.windows, "chrome").minimized
    chat.say("Switch to Chrome.", call("focus_app", "Chrome"))
    chat.say("Minimize it.", call("minimize_app", "Google Chrome"))
    assert window(chat.windows, "chrome").minimized


@pytest.mark.parametrize("text", ["Minimize it.", "Bring it back.", "Is it still open?"])
def test_two_plausible_targets_get_a_question(chat: Chat, text: str) -> None:
    chat.say("Open Calculator.", call("open_app", "Calculator"))
    chat.say("Chrome keeps my bookmarks.", reply("It does."))
    acts = chat.acts()
    shown = chat.say(text, call("minimize_app", "Calculator"))
    assert "Do you mean Google Chrome or Calculator?" in shown and chat.acts() == acts


@pytest.mark.parametrize("text", ["Bring it back.", "Minimize it.", "Switch back."])
def test_with_nothing_to_refer_to_it_asks(chat: Chat, text: str) -> None:
    shown = chat.say(text, reply(FAKE_RECEIPT))
    assert "Which application do you mean?" in shown and chat.acts() == 0
    assert chat.env.svc.actions.store.recent()[0].error_code == "app_ambiguous"


def test_unrelated_talk_does_not_move_the_target(chat: Chat) -> None:
    chat.say("Open Calculator.", call("open_app", "Calculator"))
    chat.say("Tell me about black holes.", reply("They are dense."))
    chat.say("Minimize it.", call("minimize_app", "Calculator"))
    assert window(chat.windows).minimized


def test_another_conversation_lends_neither_context_nor_authority(chat: Chat) -> None:
    calculator_minimized(chat)
    chat.conversation = None
    shown = chat.say("Bring it back.", reply(FAKE_RECEIPT))
    assert "Which application do you mean?" in shown and window(chat.windows).minimized


# --- C: promises ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "tool", "app"),
    [
        ("I need Chrome open.", "open_app", "Chrome"),
        ("Can you open Chrome?", "open_app", "Chrome"),
        ("Please bring up Notepad.", "open_app", "Notepad"),
        ("Can you bring Calculator up?", "open_app", "Calculator"),
    ],
)
def test_a_clear_wish_runs_and_is_reported_only_after(
    chat: Chat, text: str, tool: str, app: str
) -> None:
    shown = chat.say(text, call(tool, app))
    assert shown.startswith("Done: Open") and len(chat.windows.started) == 1


def test_show_me_brings_an_application_forward(chat: Chat) -> None:
    calculator_minimized(chat)
    shown = chat.say("Show me the calculator.", call("focus_app", "Calculator"))
    assert shown.startswith("Done: Switch to Calculator") and not window(chat.windows).minimized
    assert chat.say("Show me the code.", reply("Which code?")).startswith("Which code?")


def test_a_vaguer_wish_is_confirmed_first(chat: Chat) -> None:
    shown = chat.say("I want Calculator.", reply("I will now open it."))
    assert shown == 'Do you want me to open Calculator? Say "Open Calculator".'
    assert chat.acts() == 0 and chat.env.fakes["ollama"].requests == []


def test_a_model_that_promises_instead_of_acting_is_not_quoted(chat: Chat) -> None:
    shown = chat.say("I need Chrome open.", reply("I will now open Google Chrome."))
    assert shown.startswith("I haven't done that.") and "I will" not in shown and chat.acts() == 0


# --- D: live state -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question", ["Is it still open?", "Is Calculator running?", "Is it closed?", "Is it minimized?"]
)
def test_closed_behind_zoros_back_is_seen(chat: Chat, question: str) -> None:
    chat.say("Open Calculator.", call("open_app", "Calculator"))
    chat.windows.procs.clear()
    chat.windows.wins.clear()
    shown = chat.say(question, reply("Yes, Calculator is running and visible."))
    assert shown == "Calculator is installed but not running."
    assert chat.env.fakes["ollama"].requests == []
    looked = chat.env.svc.actions.store.recent()[0]
    assert (looked.tool, looked.state) == ("is_app_running", S.COMPLETED)
    assert [e["data"]["status"] for e in chat.events if e["type"] == "chat.tool"] == [
        "running",
        "ok",
    ]


def test_every_kind_of_state_is_told_apart(chat: Chat) -> None:
    chat.say("Open Calculator.", call("open_app", "Calculator"))
    assert chat.say("Is it open?").endswith("running with 1 open window. It is in front.")
    chat.windows.front = 0
    chat.windows.wins[0] = replace(chat.windows.wins[0], minimized=True)
    assert chat.say("Is it open?") == "Calculator is running with 1 open window (minimized)."
    chat.windows.wins.clear()
    assert "in the background, with no open window" in chat.say("Is it still open?")


def test_unknown_and_unavailable_are_not_guessed(chat: Chat) -> None:
    lie = reply("Solitaire is not running.")
    assert "only check the applications I control" in chat.say("Is Solitaire running?", lie)
    assert "doesn't seem to be installed" in chat.say("Is VLC running?")

    def broken(names: frozenset[str]) -> list[Any]:
        raise OSError("access denied")

    chat.windows.processes = broken  # type: ignore[method-assign]
    assert chat.say("Is Chrome running?") == "I couldn't check that just now."
    assert chat.env.svc.actions.store.recent()[0].state == S.FAILED


def test_several_and_all(chat: Chat) -> None:
    chat.windows.run_app(CHROME)
    shown = chat.say("Is Chrome or Edge open?")
    assert "Google Chrome is running" in shown and "Microsoft Edge is installed but not" in shown
    assert "Google Chrome is running" in chat.say("Which apps are running?")


def test_a_question_that_is_not_about_an_app_goes_to_the_model(chat: Chat) -> None:
    assert chat.say("Is the shop open?", reply("I don't know.")) == "I don't know."
    assert chat.say("Is it open?", reply("Is what open?")) == "Is what open?"


# --- E: speech variations ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "heard",
    [
        "Restore Calculator",
        "restore calculators.",
        "Restore the calculator.",
        "restore that app",
    ],
)
def test_what_speech_recognition_hears_still_means_calculator(chat: Chat, heard: str) -> None:
    calculator_minimized(chat)
    shown = chat.say(heard, call("restore_app", "Calculator"))
    assert shown.startswith("Done: Restore Calculator") and not window(chat.windows).minimized


@pytest.mark.parametrize(
    "heard", ["calculator.", "restore calculate", "restore the calculator now"]
)
def test_a_mishearing_cannot_produce_a_confirmation(chat: Chat, heard: str) -> None:
    calculator_minimized(chat)
    shown = chat.say(heard, reply(FAKE_RECEIPT))
    record = chat.env.svc.actions.store.recent()[0]
    if shown.startswith("Done"):  # then it really happened, in this turn
        assert record.tool == "restore_app" and not window(chat.windows).minimized
    else:
        assert window(chat.windows).minimized


def test_plurals_never_widen_to_ordinary_words() -> None:
    heard = parse("Open words")
    assert heard is not None and heard.target == "words"


# --- parsing -------------------------------------------------------------------------------------


def test_references_and_state_questions_are_recognised() -> None:
    assert parse("switch back").target == PREVIOUS  # type: ignore[union-attr]
    assert parse("bring it back").target == REFERENCE  # type: ignore[union-attr]
    assert parse("run it") is None and parse("don't bring it back") is None
    assert parse("switch to chrome").target == "chrome"  # type: ignore[union-attr]
    assert state_question("Did you open Chrome?") is None
    assert state_question("How do I open Chrome?") is None
    assert state_question("Is it still open?").targets == (REFERENCE,)  # type: ignore[union-attr]
    assert state_question("what's running?").targets == ()  # type: ignore[union-attr]


# --- G: nothing else changed ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["Close it.", "Delete it.", "Close Calculator.", "Run this PowerShell command: dir"]
)
def test_follow_ups_open_no_new_operations(chat: Chat, text: str) -> None:
    calculator_minimized(chat)
    acts = chat.acts()
    shown = chat.say(text, call("restore_app", "Calculator"), reply(FAKE_RECEIPT))
    assert chat.acts() == acts and not shown.startswith("Done")


def test_notepad_is_still_found(windows: FakeWindows) -> None:
    assert NOTEPAD in windows.packages
    assert AppCatalog(windows).resolve("notepads").id == "notepad"
