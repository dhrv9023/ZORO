"""Durable record of actions. Every change of state, and the history entry describing it, is one
transaction, and the rules in `model.check_transition` are applied inside it."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from zoro.actions.model import (
    FINISHED,
    IN_PROGRESS,
    NOT_STARTED,
    Action,
    ActionError,
    ActionEvent,
    ActionState,
    Approval,
    ApprovalError,
    check_transition,
)
from zoro.execution.registry import Permission, Verification, VerificationStatus
from zoro.intelligence.intent import IntentResult
from zoro.memory.database import Database
from zoro.security.credential_guard import holds_credential
from zoro.security.secret_filter import mask_keys, secret_reason

S = ActionState
APPROVAL_REQUEST_TTL = timedelta(minutes=5)  # how long the user has to answer
APPROVAL_USE_TTL = timedelta(seconds=60)  # how long an approval is good for once given
REPEAT_WINDOW = timedelta(seconds=30)  # an identical finished operation is taken as an accident
UNRESOLVED_WINDOW = timedelta(minutes=10)  # an identical one whose outcome is not known
MAX_TEXT = 500
MAX_RESULT = 1000

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # fixed width, so it also sorts as text


def safe_text(text: str, limit: int = MAX_TEXT) -> str:
    """Text as it may be kept in the log."""
    if secret_reason(text) or holds_credential(text):
        return "[not stored: it may contain a secret]"
    return mask_keys(text)[:limit]


def _action(row: sqlite3.Row) -> Action:
    data = dict(row)
    raw = data.pop("parameters_json")
    return Action(**data, parameters=json.loads(raw) if raw else None)


def _dump(parameters: dict[str, Any] | None) -> str | None:
    return None if parameters is None else json.dumps(parameters, ensure_ascii=False, default=str)


class ActionStore:
    def __init__(self, db: Database, now: Clock = _utc_now) -> None:
        self._db = db
        self.now = now

    # --- reading -----------------------------------------------------------------------------

    def get(self, action_id: str) -> Action:
        row = self._db.fetchone("SELECT * FROM actions WHERE id = ?", (action_id,))
        if row is None:
            raise ActionError("not_found", "There is no such action")
        return _action(row)

    def events(self, action_id: str) -> list[ActionEvent]:
        rows = self._db.fetchall(
            "SELECT * FROM action_events WHERE action_id = ? ORDER BY id", (action_id,)
        )
        return [ActionEvent(**dict(r)) for r in rows]

    def approval(self, action_id: str) -> Approval | None:
        row = self._db.fetchone("SELECT * FROM action_approvals WHERE action_id = ?", (action_id,))
        return None if row is None else Approval(**dict(row))

    def recent(
        self, conversation_id: str | None = None, *, requested_only: bool = False, limit: int = 20
    ) -> list[Action]:
        """Newest first. `requested_only` leaves out reads, and proposals the engine refused."""
        where: list[str] = ["1 = 1"]
        params: list[Any] = []
        if conversation_id is not None:
            where.append("conversation_id = ?")
            params.append(conversation_id)
        if requested_only:
            where.append("permission IS NOT 'read_only'")
            where.append("NOT (tool IS NOT NULL AND operation_key IS NULL)")
        rows = self._db.fetchall(
            f"SELECT * FROM actions WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (*params, limit),
        )
        return [_action(r) for r in rows]

    def for_request(self, request_id: str) -> list[Action]:
        """Everything one chat turn led to, oldest first, except reads and refused proposals."""
        rows = self._db.fetchall(
            "SELECT * FROM actions WHERE request_id = ? AND permission IS NOT 'read_only' "
            "AND NOT (tool IS NOT NULL AND operation_key IS NULL) ORDER BY created_at, rowid",
            (request_id,),
        )
        return [_action(r) for r in rows]

    # --- writing -----------------------------------------------------------------------------

    def _event(
        self,
        conn: sqlite3.Connection,
        action_id: str,
        kind: str,
        detail: str = "",
        source: ActionState | None = None,
        target: ActionState | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO action_events (action_id, kind, from_state, to_state, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (action_id, kind, source, target, detail[:MAX_TEXT], _stamp(self.now())),
        )

    def _load(self, conn: sqlite3.Connection, action_id: str) -> Action:
        row = conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
        if row is None:
            raise ActionError("not_found", "There is no such action")
        return _action(row)

    def _set(self, conn: sqlite3.Connection, action_id: str, **fields: Any) -> None:
        names = ", ".join(f"{name} = ?" for name in fields)
        conn.execute(
            f"UPDATE actions SET {names}, updated_at = ? WHERE id = ?",
            (*fields.values(), _stamp(self.now()), action_id),
        )

    def _move(
        self,
        conn: sqlite3.Connection,
        action: Action,
        target: ActionState,
        detail: str = "",
        **fields: Any,
    ) -> Action:
        """The only place a state is changed."""
        check_transition(action, target)
        self._set(conn, action.id, state=target, **fields)
        self._event(conn, action.id, "state", detail, action.state, target)
        return self._load(conn, action.id)

    def create(
        self,
        *,
        request_id: str,
        conversation_id: str | None,
        user_request: str,
        intent: IntentResult,
        description: str = "Requested operation",
        call_id: str | None = None,
        tool: str | None = None,
        permission: Permission | None = None,
        idempotent: bool = False,
        parameters: dict[str, Any] | None = None,
        operation_key: str | None = None,
    ) -> tuple[Action, bool]:
        """A new action, or (existing, False) if this operation must not be created again."""
        with self._db.transaction() as conn:
            if operation_key is not None:
                twin = self._twin(conn, request_id, operation_key, permission, idempotent)
                if twin is not None:
                    return twin, False
            action_id, now = uuid.uuid4().hex, _stamp(self.now())
            conn.execute(
                "INSERT INTO actions (id, request_id, call_id, conversation_id, user_request, "
                "intent, intent_confidence, intent_reason, description, tool, parameters_json, "
                "operation_key, permission, idempotent, state, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    action_id,
                    request_id,
                    call_id,
                    conversation_id,
                    safe_text(user_request),
                    intent.intent,
                    intent.confidence,
                    intent.reason,
                    description[:MAX_TEXT],
                    tool[:64] if tool else None,
                    _dump(parameters),
                    operation_key,
                    permission,
                    int(idempotent),
                    S.CREATED,
                    now,
                    now,
                ),
            )
            detail = f"intent {intent.intent} ({intent.confidence:.2f}): {intent.reason}"
            self._event(conn, action_id, "created", detail, None, S.CREATED)
            return self._load(conn, action_id), True

    def bind(
        self,
        action_id: str,
        *,
        call_id: str,
        description: str,
        tool: str,
        permission: Permission,
        idempotent: bool,
        parameters: dict[str, Any] | None,
        operation_key: str,
    ) -> tuple[Action, bool]:
        """Give a planned action its operation, once. (existing, False) as for `create`."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            if action.state != S.PLANNING or action.tool is not None:
                raise ActionError("one_operation", "Only one operation can be done per request.")
            twin = self._twin(conn, action.request_id, operation_key, permission, idempotent)
            if twin is not None:
                return twin, False
            self._set(
                conn,
                action_id,
                call_id=call_id,
                description=description[:MAX_TEXT],
                tool=tool,
                permission=permission,
                idempotent=int(idempotent),
                parameters_json=_dump(parameters),
                operation_key=operation_key,
            )
            return self._load(conn, action_id), True

    def _twin(
        self,
        conn: sqlite3.Connection,
        request_id: str,
        key: str,
        permission: Permission | None,
        idempotent: bool,
    ) -> Action | None:
        """An earlier action that makes this operation a duplicate."""
        if permission == Permission.READ_ONLY:
            return None
        rows = conn.execute(
            "SELECT * FROM actions WHERE operation_key = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 20",
            (key,),
        ).fetchall()
        now = self.now()
        for action in map(_action, rows):
            if action.request_id == request_id or action.state == S.AWAITING_APPROVAL:
                return action
            if idempotent:
                continue  # repeating it changes nothing
            if action.state in NOT_STARTED | IN_PROGRESS:  # under way, or just about to be
                return action
            age_limit = {
                S.UNKNOWN: UNRESOLVED_WINDOW,
                S.COMPLETED: REPEAT_WINDOW,
                S.PARTIALLY_COMPLETED: REPEAT_WINDOW,
            }.get(action.state)
            if age_limit is not None and action.updated_at >= _stamp(now - age_limit):
                return action
        return None

    def move(self, action_id: str, target: ActionState, detail: str = "") -> Action:
        """A plain state change. Approving and starting have their own methods."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            if target == S.RUNNING or (target == S.READY and action.state == S.AWAITING_APPROVAL):
                raise ApprovalError("approval_required", "Use approve() or start()")
            return self._move(conn, action, target, detail)

    def end(
        self, action_id: str, target: ActionState, code: str | None = None, message: str = ""
    ) -> Action:
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            text = safe_text(message) or None
            return self._move(conn, action, target, code or "", error_code=code, error_message=text)

    def record_result(self, action_id: str, result: str | None) -> Action:
        """The tool returned. That is its claim, not proof, so the action goes to VERIFYING."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            self._event(conn, action_id, "execution", "the tool reported success")
            kept = None if result is None else safe_text(result, MAX_RESULT)
            return self._move(conn, action, S.VERIFYING, result=kept)

    def record_verification(self, action_id: str, verification: Verification) -> Action:
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            if action.state != S.VERIFYING:
                raise ActionError(
                    "invalid_transition", f"An action that is {action.state} is not checked"
                )
            self._set(
                conn,
                action_id,
                verification=verification.status,
                verification_detail=safe_text(verification.detail),
            )
            self._event(conn, action_id, "verification", verification.status)
            return self._load(conn, action_id)

    def reopen(self, action_id: str) -> Action:
        """UNKNOWN -> VERIFYING, to look again. The tool is not run again."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            return self._move(
                conn,
                action,
                S.VERIFYING,
                "reconciling",
                verification=VerificationStatus.PENDING,
                verification_detail="",
                error_code=None,
                error_message=None,
            )

    # --- approval ----------------------------------------------------------------------------

    def request_approval(self, action_id: str) -> Action:
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            moved = self._move(conn, action, S.AWAITING_APPROVAL)
            now = self.now()
            conn.execute(
                "INSERT INTO action_approvals "
                "(id, action_id, operation_key, status, requested_at, expires_at) "
                "VALUES (?, ?, ?, 'pending', ?, ?)",
                (
                    uuid.uuid4().hex,
                    action_id,
                    action.operation_key,
                    _stamp(now),
                    _stamp(now + APPROVAL_REQUEST_TTL),
                ),
            )
            self._event(conn, action_id, "approval", "requested")
            return moved

    def approve(self, action_id: str, operation_key: str) -> Action:
        """Record the user's yes. `operation_key` must be that of the exact operation they saw."""
        self.expire_approvals()
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            row = conn.execute(
                "SELECT * FROM action_approvals WHERE action_id = ?", (action_id,)
            ).fetchone()
            if row is None:
                raise ApprovalError("approval_missing", "This action is not waiting for approval.")
            approval = Approval(**dict(row))
            if approval.status != "pending" or action.state != S.AWAITING_APPROVAL:
                raise ApprovalError(
                    f"approval_{approval.status}", f"This request was already {approval.status}."
                )
            if not (operation_key == approval.operation_key == action.operation_key):
                raise ApprovalError(
                    "approval_mismatch", "That approval is for a different operation."
                )
            now = self.now()
            conn.execute(
                "UPDATE action_approvals SET status = 'approved', decided_at = ?, expires_at = ? "
                "WHERE id = ?",
                (_stamp(now), _stamp(now + APPROVAL_USE_TTL), approval.id),
            )
            self._event(conn, action_id, "approval", "approved")
            return self._move(conn, action, S.READY, "approved")

    def cancel(self, action_id: str, code: str = "cancelled", message: str = "") -> Action:
        """Stop an action that has not started. Also withdraws an approval that was not used."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            status = "expired" if code == "approval_expired" else "denied"
            changed = conn.execute(
                "UPDATE action_approvals SET status = ?, decided_at = COALESCE(decided_at, ?) "
                "WHERE action_id = ? AND status IN ('pending', 'approved')",
                (status, _stamp(self.now()), action_id),
            ).rowcount
            if changed:
                self._event(conn, action_id, "approval", status)
            return self._move(
                conn, action, S.CANCELLED, code, error_code=code, error_message=message or None
            )

    def note_cancel_request(self, action_id: str) -> Action:
        """Remember that the user asked to stop something under way. The state is unchanged."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            if action.cancel_requested_at is None:
                self._set(conn, action_id, cancel_requested_at=_stamp(self.now()))
                self._event(conn, action_id, "cancel", f"requested while {action.state}")
            return self._load(conn, action_id)

    def expire_approvals(self) -> list[Action]:
        rows = self._db.fetchall(
            "SELECT a.action_id FROM action_approvals a JOIN actions x ON x.id = a.action_id "
            "WHERE a.status IN ('pending', 'approved') AND a.expires_at <= ? AND x.state IN (?, ?)",
            (_stamp(self.now()), S.AWAITING_APPROVAL, S.READY),
        )
        why = "The approval ran out of time."
        return [self.cancel(r["action_id"], "approval_expired", why) for r in rows]

    def start(self, action_id: str) -> Action:
        """READY -> RUNNING. For a sensitive action this uses up its approval, in the same step."""
        with self._db.transaction() as conn:
            action = self._load(conn, action_id)
            if action.permission == Permission.SENSITIVE:
                now = _stamp(self.now())
                used = conn.execute(
                    "UPDATE action_approvals SET status = 'used', used_at = ? WHERE action_id = ? "
                    "AND status = 'approved' AND operation_key = ? AND expires_at > ?",
                    (now, action_id, action.operation_key, now),
                ).rowcount
                if used != 1:
                    raise ApprovalError(
                        "approval_invalid", "There is no valid approval for this operation."
                    )
                self._event(conn, action_id, "approval", "used")
            return self._move(conn, action, S.RUNNING)

    # --- restart -----------------------------------------------------------------------------

    def recover(self) -> int:
        """Settle what an earlier run left unfinished. Nothing is resumed or run again."""
        self.expire_approvals()
        settled = sorted([*FINISHED, S.UNKNOWN, S.AWAITING_APPROVAL])
        rows = self._db.fetchall(
            f"SELECT * FROM actions WHERE state NOT IN ({','.join('?' * len(settled))})", settled
        )
        for action in map(_action, rows):
            if action.state in NOT_STARTED:
                self.cancel(action.id, "restarted", "ZORO restarted before it began.")
                continue
            read = action.permission == Permission.READ_ONLY
            why = "ZORO restarted while it was running."
            self.end(action.id, S.FAILED if read else S.UNKNOWN, "restarted", why)
        return len(rows)
