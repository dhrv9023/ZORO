"""Phase 4.1: the action engine. Every tool here is a fake that only changes a Python object."""

from __future__ import annotations

import ast
import asyncio
import itertools
import json
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import Field

from tests.conftest import MemoryKeyring
from tests.test_orchestrator import Env, reply
from zoro.actions.engine import ActionRequest, Outcome
from zoro.actions.model import (
    TRANSITIONS,
    Action,
    ActionError,
    ActionState,
    ApprovalError,
    InvalidTransition,
    check_transition,
)
from zoro.actions.permissions import PermissionPolicy
from zoro.actions.receipts import receipt
from zoro.actions.store import ActionStore
from zoro.config import AppConfig
from zoro.execution.registry import (
    Permission,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRegistry,
    ToolUserError,
    Verification,
    VerificationStatus,
    operation_key,
)
from zoro.intelligence.intent import classify
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.types import Finished, TextDelta, ToolCall
from zoro.memory.database import MIGRATIONS, Database
from zoro.memory.settings_store import SettingsPatch
from zoro.services import Services

S = ActionState
V = VerificationStatus


class AppArgs(ToolArgs):
    app: str = Field(max_length=100)


class World:
    """What the fake tools act on, and knobs for how they misbehave."""

    def __init__(self) -> None:
        self.opened: list[str] = []
        self.deleted: list[str] = []
        self.calls = 0
        self.takes = 0.0  # seconds before the effect
        self.hangs_after = False  # the effect happens, but the tool never returns
        self.lies = False  # reports success without any effect
        self.error: Exception | None = None
        self.check: Verification | Exception | None = None

    async def act(self, where: list[str], what: str) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        await asyncio.sleep(self.takes)
        if not self.lies:
            where.append(what)
        if self.hangs_after:
            await asyncio.sleep(30)
        return f"Success: {what}"

    def see(self, where: list[str], what: str) -> Verification:
        if isinstance(self.check, Exception):
            raise self.check
        return self.check or Verification(V.VERIFIED if what in where else V.CONTRADICTED)


class Clock:
    def __init__(self) -> None:
        self.time = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.time

    def pass_(self, **kw: float) -> None:
        self.time += timedelta(**kw)


class Rig:
    def __init__(self, svc: Services) -> None:
        self.svc = svc
        self.world = world = World()
        self.clock = Clock()
        self.ctx = ToolContext(services=svc, conversation_id="c1")
        self.engine = svc.actions
        self.store = svc.actions.store
        self.store.now = self.clock
        self.events = svc.bus.subscribe()
        self.turn = 0

        async def open_app(ctx: ToolContext, args: AppArgs) -> str:
            return await world.act(world.opened, args.app)

        async def see_app(ctx: ToolContext, args: AppArgs) -> Verification:
            return world.see(world.opened, args.app)

        async def delete_file(ctx: ToolContext, args: AppArgs) -> str:
            return await world.act(world.deleted, args.app)

        async def see_deleted(ctx: ToolContext, args: AppArgs) -> Verification:
            return world.see(world.deleted, args.app)

        async def battery(ctx: ToolContext, args: ToolArgs) -> str:
            return await world.act([], "87%")

        tools = ToolRegistry(allow_sensitive=True)
        changes: dict[str, Any] = {
            "permission": Permission.REVERSIBLE,
            "idempotent": False,
            "timeout_s": 0.2,
        }
        sensitive: dict[str, Any] = {**changes, "permission": Permission.SENSITIVE}
        tools.register(
            Tool("open_app", "Open an app", AppArgs, open_app, verify=see_app, **changes)
        )
        tools.register(Tool("open_unchecked", "Open an app", AppArgs, open_app, **changes))
        tools.register(Tool("not_in_policy", "Open an app", AppArgs, open_app, **changes))
        tools.register(
            Tool("delete_file", "Delete", AppArgs, delete_file, verify=see_deleted, **sensitive)
        )
        tools.register(
            Tool(
                "battery",
                "Battery level",
                ToolArgs,
                battery,
                0.2,
                permission=Permission.READ_ONLY,
                idempotent=True,
            )
        )
        svc.tools = tools
        self.engine.policy = PermissionPolicy(reversible=frozenset({"open_app", "open_unchecked"}))

    def request(self, text: str, turn: str | None = None) -> ActionRequest:
        if turn is None:
            self.turn += 1
            turn = f"t{self.turn}"
        return ActionRequest(turn, "c1", text, classify(text))

    async def propose(
        self, text: str, tool: str, app: str = "Chrome", turn: str | None = None, **args: Any
    ) -> Outcome:
        arguments = args or ({} if tool == "battery" else {"app": app})
        return await self.engine.submit(self.request(text, turn), "call", tool, arguments, self.ctx)

    def states(self, action: Action) -> list[str]:
        return [e.to_state for e in self.store.events(action.id) if e.to_state is not None]


@pytest.fixture
def rig(config: AppConfig, keyring: MemoryKeyring) -> Rig:
    return Rig(Services.create(config, keyring))


_turns = itertools.count()


async def _turn(
    env: Env,
    text: str,
    conversation: str | None = None,
    during: Callable[[Orchestrator], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    """One chat turn, with its own id as the real client gives it."""
    queue, orchestrator = env.svc.bus.subscribe(), Orchestrator(env.svc)
    task = orchestrator.start(f"turn{next(_turns)}", text, conversation)
    if during is not None:
        await during(orchestrator)
    await task
    await orchestrator.aclose()
    env.svc.bus.unsubscribe(queue)
    return [queue.get_nowait() for _ in range(queue.qsize())]


def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(fn())  # type: ignore[arg-type]


# --- life cycle -----------------------------------


def test_a_verified_operation_goes_through_every_state(rig: Rig) -> None:
    done = run(lambda: rig.propose("open Chrome", "open_app"))
    action = done.action
    assert done.ok and rig.world.opened == ["Chrome"]
    assert rig.states(action) == [
        "created",
        "planning",
        "ready",
        "running",
        "verifying",
        "completed",
    ]
    assert action.verification == V.VERIFIED and action.result == "Success: Chrome"
    assert (action.intent, action.tool, action.parameters) == (
        "action",
        "open_app",
        {"app": "Chrome"},
    )
    assert action.permission == Permission.REVERSIBLE and action.user_request == "open Chrome"
    assert receipt(action) == "Done: Open app: app = Chrome. I checked that it worked."


def test_every_transition_not_in_the_table_is_rejected(rig: Rig) -> None:
    action = run(lambda: rig.propose("open Chrome", "open_app")).action
    for current in S:
        for target in S:
            copy = action.model_copy(update={"state": current, "verification": V.VERIFIED})
            if target == S.PARTIALLY_COMPLETED:
                copy.verification = V.PARTIAL
            if target in TRANSITIONS[current]:
                check_transition(copy, target)
            else:
                with pytest.raises(InvalidTransition):
                    check_transition(copy, target)
    assert S.COMPLETED not in TRANSITIONS[S.CREATED] and S.CANCELLED not in TRANSITIONS[S.RUNNING]


def test_completed_requires_an_independent_check(rig: Rig) -> None:
    action = run(lambda: rig.propose("open Chrome", "open_app")).action
    action.state = S.VERIFYING
    read = action.model_copy(update={"permission": Permission.READ_ONLY})
    for status in V:
        action.verification = read.verification = status
        for subject, accepted in ((action, {V.VERIFIED}), (read, {V.VERIFIED, V.UNAVAILABLE})):
            if status in accepted:
                check_transition(subject, S.COMPLETED)
            else:
                with pytest.raises(InvalidTransition):
                    check_transition(subject, S.COMPLETED)

    async def unchecked() -> None:
        rig.world.lies = True
        failed = (await rig.propose("open Word", "open_app", "Word")).action
        with pytest.raises(InvalidTransition):  # nor can a finished action be rewritten
            rig.store.end(failed.id, S.COMPLETED)

    run(unchecked)


def test_the_store_refuses_shortcuts(rig: Rig) -> None:
    async def scenario() -> None:
        plan = await rig.engine.plan(rig.request("open Chrome"))
        for target in (
            S.COMPLETED,
            S.RUNNING,
            S.VERIFYING,
            S.READY,
            S.AWAITING_APPROVAL,
            S.UNKNOWN,
        ):
            with pytest.raises(ActionError):
                rig.store.move(plan.id, target)
        with pytest.raises(InvalidTransition):
            rig.store.start(plan.id)
        assert rig.store.get(plan.id).state == S.PLANNING
        assert rig.states(plan) == ["created", "planning"]  # refused changes leave no trace

    run(scenario)


# --- verification -----------------------------------


def test_a_tool_that_claims_success_is_not_believed(rig: Rig) -> None:
    rig.world.lies = True
    done = run(lambda: rig.propose("open Chrome", "open_app"))
    assert not done.ok and done.action.state == S.FAILED
    assert (
        done.action.error_code == "verification_failed"
        and "done" not in receipt(done.action)[:5].lower()
    )


def test_without_a_check_a_side_effect_is_unknown_not_completed(rig: Rig) -> None:
    done = run(lambda: rig.propose("open Chrome", "open_unchecked"))
    assert done.action.state == S.UNKNOWN and done.action.verification == V.UNAVAILABLE
    assert "no way to check" in receipt(done.action) and "not known" in done.content


@pytest.mark.parametrize(
    ("check", "state"),
    [
        (Verification(V.PARTIAL, "Only one window opened."), S.PARTIALLY_COMPLETED),
        (Verification(V.INCONCLUSIVE), S.UNKNOWN),
        (Verification(V.PENDING), S.UNKNOWN),
        (RuntimeError("check crashed"), S.UNKNOWN),
    ],
)
def test_the_final_state_follows_the_check(rig: Rig, check: Any, state: ActionState) -> None:
    rig.world.check = check
    assert run(lambda: rig.propose("open Chrome", "open_app")).action.state == state


def test_a_read_completes_and_says_there_was_no_check(rig: Rig) -> None:
    done = run(lambda: rig.propose("How much battery is left?", "battery"))
    assert done.ok and done.content == "Success: 87%"
    assert done.action.state == S.COMPLETED and done.action.verification == V.UNAVAILABLE


# --- permissions -----------------------------------


@pytest.mark.parametrize(
    ("text", "tool", "code"),
    [
        ("How do I open Chrome?", "open_app", "not_requested"),
        ("How do I check the battery?", "battery", "not_requested"),
        ("What is Chrome?", "open_app", "not_requested"),
        ("Did you open Chrome?", "open_app", "not_requested"),
        ("Don't delete that file", "delete_file", "not_requested"),
        (
            "Please do not, under any circumstances, delete my photos",
            "delete_file",
            "unclear_request",
        ),
        ("Maybe open that app", "open_app", "unclear_request"),
        ("hello", "open_app", "not_requested"),
        ("open Chrome", "not_in_policy", "not_allowed"),
        ("open Chrome", "run_shell", "unknown_tool"),
    ],
)
def test_a_proposal_the_user_did_not_ask_for_never_runs(
    rig: Rig, text: str, tool: str, code: str
) -> None:
    done = run(lambda: rig.propose(text, tool))
    assert rig.world.calls == 0 and not done.ok and done.refused
    assert done.action.state == S.FAILED and done.action.error_code == code
    assert rig.store.approval(done.action.id) is None  # not even put up for approval


def test_parameters_are_validated_whatever_the_model_sends(rig: Rig) -> None:
    for bad in (
        {"app": 5},
        {"app": "x" * 200},
        {"app": "Chrome", "elevated": True},
        {"path": "C:\\"},
    ):
        done = run(lambda bad=bad: rig.propose("open Chrome", "open_app", **bad))
        assert done.action.error_code == "invalid_parameters" and done.action.parameters is None
    assert rig.world.calls == 0


def test_the_registry_will_not_run_a_side_effect_without_the_engine(rig: Rig) -> None:
    result = run(lambda: rig.svc.tools.execute("delete_file", {"app": "a.txt"}, rig.ctx))
    assert result.outcome == "rejected" and rig.world.calls == 0


def test_only_the_engine_calls_tools() -> None:
    """The boundary holds by construction: no other module runs a tool, and none can run a shell."""
    root = Path(__file__).resolve().parents[1] / "zoro"
    callers, shells = set(), set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = ast.unparse(node.func.value)
            if node.func.attr == "execute" and owner.endswith("tools"):
                callers.add(path.name)
            if (
                owner in ("subprocess", "os")
                and node.func.attr in ("run", "Popen", "system", "startfile")
            ) or (node.func.attr.startswith("create_subprocess")):
                shells.add(path.name)
    assert callers == {"engine.py"}
    # telemetry: a fixed `nvidia-smi` query from Phase 1, not a tool.
    # winapi: starts one approved application found by the catalog, without arguments.
    assert shells == {"telemetry.py", "winapi.py"}
    source = (root / "desktop" / "winapi.py").read_text(encoding="utf-8")
    popen = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "subprocess.Popen"
    ]
    assert len(popen) == 1 and ast.unparse(popen[0].args[0]) == "[path]"
    assert {k.arg: ast.unparse(k.value) for k in popen[0].keywords}["shell"] == "False"
    for forbidden in ("SendInput", "keybd_event", "mouse_event", "TerminateProcess", "WM_CLOSE",
                      "PostMessage", "SendMessage", "ShellExecute"):  # fmt: skip
        assert forbidden not in source


# --- approval -----------------------------------


async def _ask(rig: Rig, file: str = "report.pdf") -> Action:
    before = rig.world.calls
    action = (await rig.propose(f"delete the file {file}", "delete_file", file)).action
    assert action.state == S.AWAITING_APPROVAL and rig.world.calls == before
    return action


def test_a_sensitive_operation_waits_for_approval_and_then_runs_once(rig: Rig) -> None:
    async def scenario() -> None:
        action = await _ask(rig)
        assert "needs your approval first: Delete file: app = report.pdf" in receipt(action)
        with pytest.raises(ApprovalError):
            rig.store.start(action.id)
        with pytest.raises(ApprovalError):
            rig.store.move(action.id, S.READY)
        assert action.operation_key
        done = await rig.engine.approve(action.id, action.operation_key, rig.ctx)
        assert done.state == S.COMPLETED and rig.world.deleted == ["report.pdf"]
        approval = rig.store.approval(action.id)
        assert approval and approval.status == "used" and approval.used_at
        with pytest.raises(ApprovalError):  # single use
            await rig.engine.approve(action.id, action.operation_key, rig.ctx)
        assert rig.world.calls == 1

    run(scenario)


def test_an_approval_is_only_good_for_the_exact_operation(rig: Rig) -> None:
    async def scenario() -> None:
        first, second = await _ask(rig, "a.txt"), await _ask(rig, "b.txt")
        assert (
            first.operation_key
            and second.operation_key
            and first.operation_key != second.operation_key
        )
        with pytest.raises(ApprovalError):
            await rig.engine.approve(first.id, second.operation_key, rig.ctx)
        await rig.engine.approve(first.id, first.operation_key, rig.ctx)
        assert rig.world.deleted == ["a.txt"]
        assert rig.store.get(second.id).state == S.AWAITING_APPROVAL

    run(scenario)


def test_parameters_changed_after_approval_was_requested_are_not_run(rig: Rig) -> None:
    async def scenario() -> None:
        action = await _ask(rig, "a.txt")
        rig.svc.db.execute(
            "UPDATE actions SET parameters_json = ?", (json.dumps({"app": "everything"}),)
        )
        done = await rig.engine.approve(action.id, action.operation_key or "", rig.ctx)
        assert done.state == S.CANCELLED and done.error_code == "changed" and rig.world.calls == 0

    run(scenario)


def test_approval_requests_and_approvals_expire(rig: Rig) -> None:
    async def scenario() -> None:
        late = await _ask(rig, "a.txt")
        rig.clock.pass_(minutes=6)
        with pytest.raises(ApprovalError):
            await rig.engine.approve(late.id, late.operation_key or "", rig.ctx)
        assert rig.store.get(late.id).state == S.CANCELLED
        # Given in time, but not used in time.
        action = await _ask(rig, "b.txt")
        rig.store.approve(action.id, action.operation_key or "")
        rig.clock.pass_(minutes=2)
        with pytest.raises(ApprovalError):
            rig.store.start(action.id)
        assert rig.world.calls == 0

    run(scenario)


def test_a_denied_operation_never_runs(rig: Rig) -> None:
    async def scenario() -> None:
        action = await _ask(rig)
        denied = await rig.engine.deny(action.id)
        assert denied.state == S.CANCELLED and "Nothing was changed" in receipt(denied)
        with pytest.raises(ApprovalError):
            await rig.engine.approve(action.id, action.operation_key or "", rig.ctx)
        assert rig.world.calls == 0

    run(scenario)


# --- timeouts, crashes, cancellation -----------------------------------


def test_a_timeout_is_unknown_and_is_not_retried(rig: Rig) -> None:
    async def scenario() -> None:
        rig.world.hangs_after = True  # it did happen, but nobody was told
        first = await rig.propose("open Chrome", "open_app")
        assert first.action.state == S.UNKNOWN and first.action.error_code == "tool_unknown"
        assert "can't confirm" in receipt(first.action)
        again = await rig.propose("open Chrome", "open_app")
        assert again.repeated and again.action.id == first.action.id
        assert rig.world.calls == 1
        # Checking again settles it without running it again.
        settled = await rig.engine.reconcile(first.action.id, rig.ctx)
        assert settled.state == S.COMPLETED and rig.world.calls == 1
        assert "unknown" in rig.states(settled) and rig.states(settled)[-1] == "completed"

    run(scenario)


def test_reconciling_without_a_check_stays_unknown(rig: Rig) -> None:
    async def scenario() -> None:
        action = (await rig.propose("open Chrome", "open_unchecked")).action
        assert (await rig.engine.reconcile(action.id, rig.ctx)).state == S.UNKNOWN
        assert rig.world.calls == 1

    run(scenario)


@pytest.mark.parametrize(
    ("error", "state"),
    [(RuntimeError("boom"), S.UNKNOWN), (ToolUserError("It is not installed."), S.FAILED)],
)
def test_a_crash_is_uncertain_but_a_declared_failure_is_not(
    rig: Rig, error: Exception, state: ActionState
) -> None:
    rig.world.error = error
    action = run(lambda: rig.propose("open Chrome", "open_app")).action
    assert action.state == state and "boom" not in receipt(action)


def test_a_failed_read_is_simply_failed(rig: Rig) -> None:
    rig.world.takes = 5
    action = run(lambda: rig.propose("How much battery is left?", "battery")).action
    assert action.state == S.FAILED


def test_cancelling_before_it_starts_is_certain(rig: Rig) -> None:
    async def scenario() -> None:
        action = await _ask(rig)
        stopped, answer = await rig.engine.cancel(action.id)
        assert (stopped.state, answer) == (S.CANCELLED, "cancelled")
        assert (await rig.engine.cancel(action.id))[1] == "finished"
        assert rig.world.calls == 0

    run(scenario)


def test_cancelling_while_it_runs_is_acknowledged_but_not_claimed(rig: Rig) -> None:
    async def scenario() -> None:
        rig.world.hangs_after = True
        task = asyncio.create_task(rig.propose("open Chrome", "open_app"))
        while rig.world.opened == []:
            await asyncio.sleep(0.005)
        running = rig.store.recent("c1")[0]
        action, answer = await rig.engine.cancel(running.id)
        assert answer == "requested" and action.state == S.RUNNING and action.cancel_requested_at
        assert "can't confirm that it stopped" in receipt(action)
        final = (await task).action
        assert final.state == S.UNKNOWN and rig.world.opened == ["Chrome"]
        assert [e.kind for e in rig.store.events(final.id)].count("cancel") == 1

    run(scenario)


def test_if_the_caller_goes_away_the_outcome_is_still_recorded(rig: Rig) -> None:
    async def scenario() -> None:
        rig.world.hangs_after = True
        task = asyncio.create_task(rig.propose("open Chrome", "open_app"))
        while rig.world.opened == []:
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert rig.store.recent("c1")[0].state == S.UNKNOWN

    run(scenario)


# --- duplicates -----------------------------------


def test_one_request_never_does_the_same_thing_twice(rig: Rig) -> None:
    async def scenario() -> None:
        rig.world.error = ToolUserError("Not now.")
        first = await rig.propose("open Chrome", "open_app", turn="t")
        rig.world.error = None
        again = await rig.propose("open Chrome", "open_app", turn="t")  # e.g. the model tries again
        assert again.repeated and again.action.id == first.action.id and rig.world.calls == 1
        assert (await rig.propose("open Chrome", "open_app")).ok  # the user may ask again

    run(scenario)


def test_an_accidental_repeat_is_caught_but_a_later_one_runs(rig: Rig) -> None:
    async def scenario() -> None:
        await rig.propose("open Chrome", "open_app")
        assert (await rig.propose("open Chrome", "open_app")).repeated
        assert (
            await rig.propose("open Notepad", "open_app", "Notepad")
        ).ok  # a different operation
        rig.clock.pass_(seconds=31)
        assert (await rig.propose("open Chrome", "open_app")).ok
        assert rig.world.opened == ["Chrome", "Notepad", "Chrome"]

    run(scenario)


def test_simultaneous_identical_requests_run_once(rig: Rig) -> None:
    async def scenario() -> None:
        rig.world.takes = 0.05
        results = await asyncio.gather(*(rig.propose("open Chrome", "open_app") for _ in range(5)))
        assert rig.world.calls == 1 and sum(r.repeated for r in results) == 4

    run(scenario)


def test_a_second_approval_request_reuses_the_first(rig: Rig) -> None:
    async def scenario() -> None:
        first = await _ask(rig)
        again = await rig.propose("delete the file report.pdf", "delete_file", "report.pdf")
        assert again.repeated and again.action.id == first.id

    run(scenario)


# --- persistence -----------------------------------


def test_restart_settles_unfinished_actions_without_running_anything(
    config: AppConfig, keyring: MemoryKeyring
) -> None:
    svc = Services.create(config, keyring)
    rig = Rig(svc)
    rig.store.now = lambda: datetime.now(UTC)

    async def before() -> dict[str, str]:
        done = (await rig.propose("open Chrome", "open_app")).action
        waiting = await _ask(rig)
        plan = await rig.engine.plan(rig.request("open Notepad"))
        ids = {"completed": done.id, "awaiting_approval": waiting.id, "cancelled": plan.id}
        # As if the process died while these were running.
        for name, text, tool in (
            ("unknown", "open Word", "open_app"),
            ("failed", "battery?", "battery"),
        ):
            request = rig.request(text)
            action, _ = rig.store.create(
                request_id=request.request_id,
                conversation_id="c1",
                user_request=text,
                intent=request.intent,
                tool=tool,
                permission=svc.tools.get(tool).permission,  # type: ignore[union-attr]
                operation_key=operation_key(tool, {"n": name}),
            )
            rig.store.move(action.id, S.PLANNING)
            rig.store.move(action.id, S.READY)
            rig.store.start(action.id)
            ids[name] = action.id
        return ids

    ids = run(before)
    calls = rig.world.calls
    svc.db.close()

    again = Services.create(config, keyring)
    for state, action_id in ids.items():
        action = again.actions.store.get(action_id)
        assert action.state == state, action
        history = [
            (e.from_state, e.to_state) for e in again.actions.store.events(action_id) if e.to_state
        ]
        assert history[0][0] is None and history[-1][1] == action.state
        assert all(a[1] == b[0] for a, b in zip(history, history[1:], strict=False))  # no gaps
    assert rig.world.calls == calls

    # The approval given before the restart still refers to exactly one operation.
    fresh = Rig(again)
    fresh.store.now = lambda: datetime.now(UTC)
    waiting = fresh.store.get(ids["awaiting_approval"])
    done = run(lambda: fresh.engine.approve(waiting.id, waiting.operation_key or "", fresh.ctx))
    assert done.state == S.COMPLETED and fresh.world.deleted == ["report.pdf"]


def test_history_cannot_be_rewritten(rig: Rig) -> None:
    run(lambda: rig.propose("open Chrome", "open_app"))
    for sql in ("UPDATE action_events SET detail = 'x'", "DELETE FROM action_events"):
        with pytest.raises(sqlite3.Error, match="append-only"):
            rig.svc.db.execute(sql)


def _old_database(path: Path, version: int) -> None:
    db = Database(path)
    db.migrate(MIGRATIONS[:2])
    db.execute("INSERT INTO settings (key, value) VALUES ('reduce_motion', 'true')")
    db.execute("INSERT INTO conversations (id, title) VALUES ('old', 'Goa trip')")
    db.execute(
        "INSERT INTO messages (conversation_id, role, content) VALUES ('old', 'user', 'hello')"
    )
    db.execute("INSERT INTO memories (content) VALUES ('User likes tea')")
    if version == 3:  # as left by an unreleased build on the developer's PC
        db.execute("CREATE TABLE action_log (id INTEGER PRIMARY KEY, tool TEXT)")
        db.execute("INSERT INTO action_log (tool) VALUES ('kept')")
        db.execute("PRAGMA user_version = 3")
    db.close()


@pytest.mark.parametrize("version", [2, 3])
def test_migration_keeps_existing_data(
    config: AppConfig, keyring: MemoryKeyring, version: int
) -> None:
    _old_database(config.db_path, version)
    svc = Services.create(config, keyring)
    assert svc.db.schema_version == len(MIGRATIONS) == 4
    assert svc.settings.get().reduce_motion is True
    assert svc.conversations.messages("old")[0].content == "hello"
    assert svc.memories.search("tea")[0].content == "User likes tea"
    if version == 3:
        assert svc.db.fetchone("SELECT tool FROM action_log")["tool"] == "kept"  # type: ignore[index]
    assert run(lambda: Rig(svc).propose("open Chrome", "open_app")).ok


def test_secrets_and_private_values_stay_out_of_the_log(
    rig: Rig, config: AppConfig, keyring: MemoryKeyring
) -> None:
    secret = "sk-ant-abcdefghijklmnop"

    async def scenario() -> None:
        refused = await rig.propose(f"open the app {secret}", "open_app", secret)
        assert refused.action.error_code == "contains_secret" and rig.world.calls == 0
        await rig.propose("open the app, my password is hunter22", "open_app", "Chrome")

    run(scenario)
    other = Services.create(AppConfig(_env_file=None, data_dir=config.data_dir / "b"), keyring)  # type: ignore[call-arg]
    request = ActionRequest("t", None, "I love filter coffee", classify("I love filter coffee"))
    args = {"content": "User loves filter coffee", "kind": "preference"}
    done = run(
        lambda: other.actions.submit(request, "c", "remember", args, ToolContext(other, None))
    )
    assert done.ok and "coffee" in done.content  # the model is told
    assert done.action.parameters is None and done.action.result is None  # the log is not

    for svc in (rig.svc, other):
        dump = "\n".join(svc.db._conn.iterdump())
        assert secret not in dump and "hunter22" not in dump
    rows = other.db.fetchall("SELECT description, result, parameters_json FROM actions")
    assert all("coffee" not in str(tuple(r)) for r in rows)


def test_deleting_a_conversation_forgets_what_was_said(rig: Rig) -> None:
    conversation = rig.svc.conversations.create("hi")
    request = ActionRequest("t", conversation, "open Chrome", classify("open Chrome"))
    action = run(
        lambda: rig.engine.submit(request, "c", "open_app", {"app": "Chrome"}, rig.ctx)
    ).action
    rig.svc.conversations.delete(conversation)
    kept = rig.store.get(action.id)
    assert (kept.user_request, kept.parameters, kept.result, kept.description) == (
        "",
        None,
        None,
        "open_app",
    )
    assert kept.state == S.COMPLETED and rig.store.events(action.id)


# --- whole chat turns -----------------------------------


class Chat:
    def __init__(self, env: Env) -> None:
        self.env = env
        self.rig = Rig(env.svc)
        self.conversation = env.svc.conversations.create("chat")

    def say(
        self,
        text: str,
        *scripts: list[Any],
        during: Callable[[Orchestrator], Awaitable[None]] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """(everything the user was shown, all events)"""
        model = self.env.fakes["ollama"]
        model.scripts, self.asked = list(scripts), len(model.requests)
        while not self.rig.events.empty():
            self.rig.events.get_nowait()
        events = run(lambda: _turn(self.env, text, self.conversation, during))
        self.models_asked = len(model.requests) - self.asked
        shown = "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta")
        every = []
        while not self.rig.events.empty():
            every.append(self.rig.events.get_nowait())
        return shown, every


@pytest.fixture
def chat(config: AppConfig, keyring: MemoryKeyring) -> Chat:
    return Chat(Env(config, keyring))


def call(name: str, **arguments: Any) -> list[Any]:
    return [ToolCall(id="c1", name=name, arguments=arguments), Finished("tool_use")]


def test_the_reply_to_an_action_comes_from_the_record(chat: Chat) -> None:
    script = [TextDelta("Sure, Chrome is already open!"), *call("open_app", app="Chrome")]
    shown, events = chat.say("open Chrome", script)
    assert shown == "Done: Open app: app = Chrome. I checked that it worked."
    states = [e["data"]["state"] for e in events if e["type"] == "action.updated"]
    assert list(dict.fromkeys(states)) == ["planning", "ready", "running", "verifying", "completed"]
    assert chat.env.svc.conversations.messages(chat.conversation)[-1].content == shown


def test_a_model_cannot_claim_what_it_did_not_do(chat: Chat) -> None:
    shown, _ = chat.say("open Chrome", reply("Done! I've opened Chrome for you."))
    assert (
        "I haven't done that" in shown
        and "opened Chrome" not in shown
        and chat.rig.world.calls == 0
    )
    shown, _ = chat.say("Did you open Chrome?")
    assert "I haven't done that" in shown and chat.models_asked == 0


def test_status_is_answered_from_the_record_and_creates_nothing(chat: Chat) -> None:
    assert "no record" in chat.say("Did you open Chrome?")[0]
    chat.say("open Chrome", call("open_app", app="Chrome"))
    before = len(chat.rig.store.recent())
    shown, _ = chat.say("Did you open Chrome?")
    # Said as history, with its time, so it cannot read as something just done.
    assert shown.startswith("From my records. At ") and "Done: Open app" in shown
    assert chat.models_asked == 0
    assert len(chat.rig.store.recent()) == before and chat.rig.world.calls == 1


def test_a_sensitive_request_asks_and_a_chat_message_cannot_approve_it(chat: Chat) -> None:
    script = call("delete_file", app="a.txt")
    shown, _ = chat.say("delete the file a.txt", script)
    assert "needs your approval first" in shown
    for text in ("yes", "I approve", "Yes, do it", "go ahead"):
        chat.say(text, script, reply("Deleted!"))
    assert chat.rig.world.calls == 0
    shown, _ = chat.say("never mind")
    assert "Cancelled before it started" in shown
    assert "nothing waiting" in chat.say("cancel that")[0]


@pytest.mark.parametrize(
    ("text", "expected", "models"),
    [
        ("Maybe delete that file", "I haven't done anything", 0),
        ("Open Chrome and play some music", "one at a time", 0),
        ("Forget my birthday", "nothing was removed", 0),
        ("Don't delete that file", "Understood.", 2),
        ("How do I delete a file?", "Understood.", 2),
        ("What is in that file?", "Understood.", 2),
    ],
)
def test_nothing_runs_unless_it_was_clearly_asked_for(
    chat: Chat, text: str, expected: str, models: int
) -> None:
    shown, _ = chat.say(text, call("delete_file", app="a.txt"), reply("Understood."))
    assert expected in shown and chat.models_asked == models
    assert chat.rig.world.calls == 0
    assert not [a for a in chat.rig.store.recent() if a.state == S.AWAITING_APPROVAL]


def test_explanations_are_offered_no_tools_and_questions_only_reads(chat: Chat) -> None:
    model = chat.env.fakes["ollama"]
    chat.say("How do I open Chrome?", reply("Click it."))
    assert model.requests[-1].tools == []
    chat.say("How much battery is left?", reply("Some."))
    assert [t.name for t in model.requests[-1].tools] == ["battery"]
    chat.say("open Chrome", reply("No."))
    assert {t.name for t in model.requests[-1].tools} == {
        "battery",
        "open_app",
        "open_unchecked",
        "delete_file",
    }


def test_one_request_gets_one_operation(chat: Chat) -> None:
    script = [
        ToolCall(id="c1", name="open_app", arguments={"app": "Chrome"}),
        ToolCall(id="c2", name="open_app", arguments={"app": "Notepad"}),
        Finished("tool_use"),
    ]
    chat.say("open Chrome", script)
    assert chat.rig.world.opened == ["Chrome"]


def test_stopping_a_turn_reports_what_is_known(chat: Chat) -> None:
    chat.rig.world.hangs_after = True

    async def stop(orchestrator: Orchestrator) -> None:
        while chat.rig.world.opened == []:
            await asyncio.sleep(0.005)
        orchestrator.cancel()

    shown, events = chat.say("open Chrome", call("open_app", app="Chrome"), during=stop)
    assert "I can't confirm whether this happened" in shown
    assert next(e for e in events if e["type"] == "chat.done")["data"]["status"] == "cancelled"


def test_without_a_tool_for_it_no_model_is_asked(config: AppConfig, keyring: MemoryKeyring) -> None:
    """ZORO as shipped: its tools open and arrange approved applications, and nothing else."""
    env = Env(config, keyring)
    env.fakes["ollama"].scripts = [reply("Opened it!")]
    for text in ("Close Chrome", "Delete report.pdf", "Set a timer for ten minutes"):
        events = run(lambda text=text: _turn(env, text))
        shown = "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta")
        assert (
            shown == "I haven't done that. I don't have a tool for that yet. Nothing was changed."
        )
    assert env.fakes["ollama"].requests == []
    assert {a.state for a in env.svc.actions.store.recent()} == {S.FAILED}


def test_memory_still_works_and_false_promises_are_corrected(
    config: AppConfig, keyring: MemoryKeyring
) -> None:
    env = Env(config, keyring)
    save = call("remember", content="User likes tea", kind="preference")
    env.fakes["ollama"].scripts = [
        save,
        reply("Noted."),
        reply("I'll remember that."),
        save,
        reply("Ok"),
    ]

    def shown(text: str) -> str:
        events = run(lambda: _turn(env, text))
        return "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta")

    assert shown("Remember that I like tea") == "Noted." and env.svc.memories.count() == 1
    assert "nothing was saved" in shown("Remember that I like coffee")
    env.svc.memories.delete(1)
    shown("What is the capital of France?")  # a question is no reason to save anything
    assert env.svc.memories.count() == 0


# --- API -----------------------------------


def test_the_api_needs_a_token_and_the_exact_operation(
    client: TestClient, auth: dict[str, str]
) -> None:
    assert client.get("/api/actions").status_code == 401
    assert (
        client.post("/api/actions/x/approve", json={"operation_key": "0" * 64}).status_code == 401
    )
    rig = Rig(client.app.state.services)  # type: ignore[attr-defined]
    rig.store.now = lambda: datetime.now(UTC)
    action = run(lambda: _ask(rig, "a.txt"))

    url = f"/api/actions/{action.id}"
    detail = client.get(url, headers=auth).json()
    assert (
        detail["action"]["parameters"] == {"app": "a.txt"}
        and detail["approval"]["status"] == "pending"
    )
    assert client.post(f"{url}/approve", headers=auth, json={}).status_code == 422
    wrong = client.post(f"{url}/approve", headers=auth, json={"operation_key": "0" * 64})
    assert wrong.status_code == 409 and rig.world.calls == 0
    right = client.post(
        f"{url}/approve", headers=auth, json={"operation_key": action.operation_key}
    )
    assert right.json()["state"] == "completed" and rig.world.deleted == ["a.txt"]
    assert (
        client.post(
            f"{url}/approve", headers=auth, json={"operation_key": action.operation_key}
        ).status_code
        == 409
    )

    other = run(lambda: _ask(rig, "b.txt"))
    assert client.post(f"/api/actions/{other.id}/deny", headers=auth).json()["state"] == "cancelled"
    cancelled = client.post(f"/api/actions/{other.id}/cancel", headers=auth).json()
    assert cancelled["acknowledged"] == "finished"
    assert client.post(f"/api/actions/{other.id}/reconcile", headers=auth).status_code == 409
    assert client.get("/api/actions/nope", headers=auth).status_code == 404
    assert [a["id"] for a in client.get("/api/actions?limit=2", headers=auth).json()] == [
        other.id,
        action.id,
    ]
    assert rig.world.calls == 1


def test_production_allows_only_memory_writes_and_arranging_apps(
    config: AppConfig, keyring: MemoryKeyring
) -> None:
    svc = Services.create(config, keyring)
    writes = [n for n in svc.tools.names() if svc.tools.get(n).permission != Permission.READ_ONLY]  # type: ignore[union-attr]
    allowed = {
        "remember", "open_app", "focus_app", "minimize_app", "maximize_app", "restore_app",
    }  # fmt: skip
    assert set(writes) == allowed and svc.actions.policy.reversible == allowed
    for name in writes:
        tool = svc.tools.get(name)
        assert tool is not None and tool.permission == Permission.REVERSIBLE
    assert svc.settings.update(SettingsPatch(reduce_motion=True)).reduce_motion


def test_the_store_works_on_its_own(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.db")
    db.migrate()
    assert ActionStore(db).recover() == 0 and ActionStore(db).recent() == []
