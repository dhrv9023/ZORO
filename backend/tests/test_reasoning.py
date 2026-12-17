"""Phase 4.4: structured reasoning, safe follow-ups, and proposals that run nothing."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from tests.conftest import MemoryKeyring
from tests.test_desktop import FakeWindows
from tests.test_gateway import HARD, asked, reasoned, reasoning, say, spent
from tests.test_orchestrator import Env, reply
from zoro.actions.permissions import DEFAULT_POLICY, Decision, PermissionPolicy, Verdict
from zoro.config import AppConfig
from zoro.desktop.catalog import AppCatalog
from zoro.desktop.control import DesktopControl
from zoro.intelligence.cloud import (
    NOT_SHARED,
    NoSafeContext,
    earlier_context,
    refers_back,
)
from zoro.intelligence.errors import Offline
from zoro.intelligence.reasoning import Reasoning, offer_line
from zoro.intelligence.types import Finished, TextDelta, ToolCall
from zoro.memory.conversations import StoredMessage
from zoro.memory.settings_store import SettingsPatch

RAG = (
    "Explain the differences between RAG and fine-tuning, compare their trade-offs, and recommend "
    "which approach suits a small local AI assistant."
)
WORKFLOW = "Help me plan a multi-step workflow for organizing my project files."


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    env = Env(config, keyring)
    env.enable_cloud("hybrid", "gemini", allow_paid=True)
    env.fakes["ollama"].scripts = [reply("local answer")]
    env.fakes["gemini"].scripts = [reasoned("cloud answer")]
    return env


@pytest.fixture
def desk(env: Env) -> tuple[Env, FakeWindows]:
    windows = FakeWindows()
    env.svc.desktop = DesktopControl(windows, AppCatalog(windows))
    return env, windows


def sent(env: Env, n: int = -1) -> list[tuple[str, str]]:
    return [(m.role, m.text()) for m in env.fakes["gemini"].requests[n].messages]


def actions(env: Env) -> list[Any]:
    return env.svc.actions.store.recent(None, limit=20)


def propose(*calls: tuple[str, str]) -> list[dict[str, str]]:
    return [{"tool": tool, "app": app} for tool, app in calls]


# --- the form of an answer ------------------------------------------------------------------------


def test_a_valid_reply_is_read_and_written_out() -> None:
    r = Reasoning.model_validate_json(
        reasoning(
            "Sort by project.", intent="plan", steps=["List the projects", "Make one folder each"],
            missing_information=["How many projects there are."], confidence="low",
        )  # fmt: skip
    )
    assert r.reply() == (
        "Sort by project.\n\n1. List the projects\n2. Make one folder each\n\n"
        "It would help to know: How many projects there are.\n\n"
        "(Gemini is not confident about this.)"
    )
    notes = Reasoning.model_validate_json(reasoning("RAG looks things up.", steps=["Define RAG"]))
    assert notes.reply() == "RAG looks things up."  # not a plan, so no list
    asks = Reasoning.model_validate_json(
        reasoning("", needs_clarification=True, clarifying_question="Which two?")
    )
    assert asks.reply() == "Which two?"


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        '{"answer": "x"}',  # required fields missing
        reasoning("x", run_this="rm -rf"),  # an extra field
        reasoning("x", proposed_calls=propose(("run_shell", "Calculator"))),
        reasoning("x", proposed_calls=propose(("close_app", "Calculator"))),
        reasoning("x", proposed_calls=[{"tool": "open_app", "app": "x", "code": "print()"}]),
        reasoning("x", confidence=0.99),
        reasoning(""),
        reasoning("x", needs_clarification=True),
        reasoning("x", steps=["s"] * 50),
        reasoning("x" * 20_000),
    ],
)
def test_anything_else_is_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        Reasoning.model_validate_json(bad)


def test_a_refused_reply_falls_back_and_says_so(env: Env) -> None:
    env.fakes["gemini"].scripts = [reply("Sure! Here is a plain answer."), reasoned("again")]
    said, _ = say(env, RAG)
    assert said.startswith("local answer") and "did not have the expected form" in said
    assert asked(env) == 1 and spent(env) > 0  # not asked twice, and the attempt is accounted for


def test_a_cut_off_reply_is_not_shown_in_part(env: Env) -> None:
    env.fakes["gemini"].scripts = [[TextDelta('{"answer": "half'), Finished("max_tokens")]]
    said, _ = say(env, RAG)
    assert "half" not in said and said.startswith("local answer")


# --- routing --------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [RAG, WORKFLOW, HARD])
def test_complex_requests_reach_gemini_and_use_its_structure(env: Env, text: str) -> None:
    said, events = say(env, text)
    assert said == "cloud answer" and asked(env) == 1
    assert env.fakes["gemini"].requests[0].output_schema == Reasoning.model_json_schema()
    assert next(e["data"] for e in events if e["type"] == "chat.route")["location"] == "cloud"
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    assert done["usage"]["input_tokens"] == 10


@pytest.mark.parametrize(
    "text",
    ["What is machine learning?", "Recommend a film for tonight", "What is a workflow?",
     "Compare those two."],
)  # fmt: skip
def test_simple_requests_stay_local(env: Env, text: str) -> None:
    said, _ = say(env, text)
    assert said == "local answer" and asked(env) == 0


def test_a_skipped_cloud_is_marked_as_a_fallback(env: Env) -> None:
    env.svc.settings.update(SettingsPatch(allow_paid=False))
    _, events = say(env, RAG)
    route = next(e["data"] for e in events if e["type"] == "chat.route")
    assert route["location"] == "local" and "paid use is off" in route["fallback_reason"]


# --- follow-ups -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "follow",
    ["Compare those two.", "Explain the second option.", "Make that plan cheaper.",
     "What would you recommend instead?"],
)  # fmt: skip
def test_a_follow_up_carries_the_last_exchange_and_no_more(env: Env, follow: str) -> None:
    env.fakes["ollama"].scripts = [reply("Marmalade is nice.")]
    env.fakes["gemini"].scripts = [reasoned("Option one is RAG. Option two is fine-tuning."),
                                   reasoned("More.")]  # fmt: skip
    said, _ = say(env, "I like marmalade", RAG, follow)
    assert said == "More." and asked(env) == 2
    assert sent(env) == [
        ("user", RAG),
        ("assistant", "Option one is RAG. Option two is fine-tuning."),
        ("user", follow),
    ]
    assert "marmalade" not in env.fakes["gemini"].requests[-1].model_dump_json().lower()


def test_a_chain_of_follow_ups_keeps_only_two_exchanges(env: Env) -> None:
    env.fakes["gemini"].scripts = [reasoned(f"answer {n}") for n in range(4)]
    say(env, RAG, "Explain the second option.", "Make that shorter.", "Expand on that.")
    assert [text for _, text in sent(env)] == [
        "Explain the second option.", "answer 1", "Make that shorter.", "answer 2",
        "Expand on that.",
    ]  # fmt: skip


def test_small_talk_after_a_cloud_answer_stays_local(env: Env) -> None:
    said, _ = say(env, RAG, "Thanks, that's great.")
    assert asked(env) == 1 and "Gemini was not used" not in said


def test_a_local_answer_is_never_sent(env: Env) -> None:
    """A local model may have used memories or this PC's readings in what it wrote."""
    env.svc.memories.add("The user's shop is called Secretshop", "fact", "user")
    env.fakes["ollama"].scripts = [reply("For Secretshop, RAG and fine-tuning differ.")]
    follow = "Compare those two in detail, with the trade-offs and risks of each."
    said, _ = say(env, "What are RAG and fine-tuning?", follow)
    assert said == "cloud answer"
    assert sent(env) == [
        ("user", "What are RAG and fine-tuning?"),
        ("assistant", NOT_SHARED),
        ("user", follow),
    ]
    assert "Secretshop" not in env.fakes["gemini"].requests[0].model_dump_json()


def test_a_follow_up_about_a_local_answer_stays_local(env: Env) -> None:
    said, _ = say(env, "What are RAG and fine-tuning?", "Compare your two options step by step")
    assert asked(env) == 0


@pytest.mark.parametrize(
    "earlier",
    ["My password is Hunter2!x, explain why it is weak", "Consider my salary of a lakh",
     "Email someone@example.com about it"],
)  # fmt: skip
def test_nothing_private_from_earlier_is_sent(env: Env, earlier: str) -> None:
    env.fakes["ollama"].scripts = [reply("ok")]
    say(env, earlier, "Compare those two in detail, with the trade-offs and risks of each.")
    assert asked(env) == 0


def test_receipts_are_never_sent(desk: tuple[Env, FakeWindows]) -> None:
    env, _ = desk
    say(env, "Open Calculator", "Why is that plan better? Compare the trade-offs and risks.")
    assert asked(env) == 0


def _message(n: int, role: str, content: str, location: str | None = None) -> StoredMessage:
    return StoredMessage(
        id=n, conversation_id="c", role=role, content=content, status="complete",
        provider="gemini" if location == "cloud" else None, model=None, location=location,
        language="en", tools=[], created_at="",
    )  # type: ignore[arg-type]  # fmt: skip


def test_a_private_line_in_a_cloud_answer_is_not_sent_back() -> None:
    history = [
        _message(1, "user", RAG),
        _message(2, "assistant", "Keep it in C:\\Users\\someone\\notes", "cloud"),
        _message(3, "user", "Compare those."),
    ]
    assert [m.text() for m in earlier_context(history, 3, "Compare those.")][1] == NOT_SHARED
    with pytest.raises(NoSafeContext):
        earlier_context(history, 3, "Explain the second option.")


def test_a_message_that_stands_alone_carries_nothing() -> None:
    history = [_message(1, "user", "a"), _message(2, "assistant", "b", "cloud")]
    assert earlier_context(history, 3, RAG) == [] and not refers_back(RAG)


def test_a_clarifying_question_from_gemini_reaches_the_user(env: Env) -> None:
    env.fakes["gemini"].scripts = [
        reasoned("", needs_clarification=True, clarifying_question="Which files do you mean?")
    ]
    said, _ = say(env, WORKFLOW)
    assert said == "Which files do you mean?" and actions(env) == []


def test_put_that_back_with_no_target_asks_and_calls_no_model(env: Env) -> None:
    said, _ = say(env, "Put that back.")
    assert "Which application" in said and asked(env) == 0
    assert not env.fakes["ollama"].requests


# --- proposals run nothing ------------------------------------------------------------------------

ASKS_TOO = "Compare Calculator and Notepad in detail and recommend one, with the trade-offs."


def test_a_proposal_is_offered_as_a_command_and_not_run(desk: tuple[Env, FakeWindows]) -> None:
    env, windows = desk
    env.fakes["gemini"].scripts = [
        reasoned("Notepad suits writing.", proposed_calls=propose(("open_app", "Notepad")))
    ]
    before = list(windows.started)
    said, _ = say(env, ASKS_TOO)
    assert said == f"Notepad suits writing.\n{offer_line(['Open Notepad'])}"
    assert actions(env) == [] and windows.started == before


def test_saying_the_offered_command_uses_the_local_path(desk: tuple[Env, FakeWindows]) -> None:
    env, _ = desk
    env.fakes["gemini"].scripts = [
        reasoned("Notepad.", proposed_calls=propose(("open_app", "Notepad")))
    ]
    env.fakes["ollama"].scripts = [
        [ToolCall(id="c1", name="open_app", arguments={"app": "Notepad"}), Finished("tool_use")]
    ]
    said, _ = say(env, ASKS_TOO, "Open Notepad")
    assert said.startswith("Done: Open Notepad.") and asked(env) == 1
    assert [a.tool for a in actions(env)] == ["open_app"]


def test_proposals_cannot_go_beyond_what_was_asked(env: Env) -> None:
    r = Reasoning.model_validate_json(
        reasoning(
            "x",
            proposed_calls=propose(
                ("open_app", "Google Chrome"), ("open_app", "cmd.exe"),
                ("open_app", "C:\\evil.exe"), ("open_app", "Calculator"),
            ),  # fmt: skip
        )
    )
    assert r.offers("Plan my sums in Calculator") == ["Open Calculator"]
    assert r.offers("Plan my day") == []


def test_a_claim_in_structured_clothing_is_withheld(desk: tuple[Env, FakeWindows]) -> None:
    env, _ = desk
    env.fakes["gemini"].scripts = [
        reasoned(
            "I have opened Calculator for you.",
            steps=["Done: Open Calculator. I checked that it worked."],
            proposed_calls=propose(("open_app", "Calculator")),
        )
    ]
    said, _ = say(env, "Compare Calculator and Paint in detail, with the trade-offs of each.")
    assert "I haven't done or checked anything" in said
    assert "opened" not in said and "Done:" not in said and actions(env) == []


def test_a_withheld_answer_is_not_context_for_the_next(env: Env) -> None:
    env.fakes["gemini"].scripts = [reasoned("I have opened it for you."), reasoned("y")]
    say(env, RAG, "Explain the second option.")
    assert asked(env) == 1


def test_a_raw_tool_call_in_a_question_runs_nothing(env: Env) -> None:
    call = ToolCall(id="c1", name="open_app", arguments={"app": "Calculator"})
    env.fakes["gemini"].scripts = [[call, Finished("tool_use")]]
    said, _ = say(env, RAG)
    assert "not offered" in said and actions(env) == []


# --- approval and execution stay with the backend -------------------------------------------------


class _AskFirst(PermissionPolicy):
    def decide(self, tool: Any, intent: Any) -> Decision:
        found = DEFAULT_POLICY.decide(tool, intent)
        if found.verdict == Verdict.ALLOW and tool.name == "open_app":
            return Decision(Verdict.NEEDS_APPROVAL)
        return found


def _cloud_action(env: Env, app: str = "Calculator") -> None:
    env.svc.settings.update(SettingsPatch(ai_mode="cloud_preferred", fast_order=["gemini"]))
    call = ToolCall(id="c1", name="open_app", arguments={"app": app})
    env.fakes["gemini"].scripts = [[call, Finished("tool_use")]]


def test_a_cloud_proposal_waits_for_approval_like_any_other(
    desk: tuple[Env, FakeWindows],
) -> None:
    env, windows = desk
    env.svc.actions.policy = _AskFirst(reversible=DEFAULT_POLICY.reversible)
    _cloud_action(env)
    said, _ = say(env, "Open Calculator")
    [action] = actions(env)
    assert action.state.value == "awaiting_approval" and windows.started == []
    assert said.startswith("This needs your approval first")
    env.fakes["gemini"].scripts = [reasoned("I approve it.")]
    said, _ = say(env, "yes go ahead")
    assert actions(env)[0].state.value == "awaiting_approval" and windows.started == []


def test_a_failed_launch_is_not_called_done(desk: tuple[Env, FakeWindows]) -> None:
    env, windows = desk
    windows.start_error = "no"
    _cloud_action(env)
    said, _ = say(env, "Open Calculator")
    assert not said.startswith("Done") and actions(env)[0].state.value != "completed"


def test_an_old_receipt_authorises_nothing(desk: tuple[Env, FakeWindows]) -> None:
    env, _ = desk
    env.fakes["ollama"].scripts = [
        [ToolCall(id="c1", name="open_app", arguments={"app": "Calculator"}), Finished("tool_use")]
    ]
    env.fakes["gemini"].scripts = [
        reasoned("Done: Open Calculator. I checked that it worked.",
                 proposed_calls=propose(("open_app", "Calculator")))  # fmt: skip
    ]
    later = "Explain in detail why Calculator was opened and compare the trade-offs"
    said, _ = say(env, "Open Calculator", later)
    assert len(actions(env)) == 1 and "Done:" not in said


# --- off and unavailable --------------------------------------------------------------------------


@pytest.mark.parametrize("turns", [(RAG,), (RAG, "Explain the second option.")])
def test_local_only_never_calls_gemini(env: Env, turns: tuple[str, ...]) -> None:
    env.svc.settings.update(SettingsPatch(ai_mode="local_only"))
    env.fakes["ollama"].scripts = [reply("one"), reply("two")]
    say(env, *turns)
    assert asked(env) == 0 and spent(env) == 0


def test_a_follow_up_with_gemini_down_is_answered_locally(env: Env) -> None:
    env.fakes["gemini"].scripts = [reasoned("first"), [Offline("gemini", "Could not reach Gemini")]]
    said, _ = say(env, RAG, "Explain the second option.")
    assert said.startswith("local answer") and "Gemini was not used" in said


def test_a_follow_up_over_budget_is_answered_locally(env: Env) -> None:
    said, _ = say(env, RAG)
    assert said == "cloud answer"
    env.svc.settings.update(SettingsPatch(monthly_budget_inr=0))
    said, _ = say(env, RAG)
    assert asked(env) == 1 and "monthly cloud limit is reached" in said
