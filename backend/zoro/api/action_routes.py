"""REST endpoints for actions: their record, and the user's decisions about them.

Approval exists only here, behind the API token. A chat message or a model can never approve.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from zoro.actions.model import Action, ActionError, ActionEvent, Approval
from zoro.api.routes import services
from zoro.execution.registry import ToolContext
from zoro.security.tokens import require_token
from zoro.services import Services

router = APIRouter(prefix="/api/actions", dependencies=[Depends(require_token)])


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The key of the operation the user was shown, so nothing else can be approved by mistake.
    operation_key: str = Field(pattern=r"^[0-9a-f]{64}$")


class ActionDetail(BaseModel):
    action: Action
    events: list[ActionEvent]
    approval: Approval | None


def _http(error: ActionError) -> HTTPException:
    return HTTPException(404 if error.code == "not_found" else 409, str(error))


@router.get("")
async def recent_actions(
    conversation_id: str | None = Query(None, max_length=64),
    limit: int = Query(20, ge=1, le=100),
    svc: Services = Depends(services),
) -> list[Action]:
    await svc.db.run(svc.actions.store.expire_approvals)
    return await svc.db.run(svc.actions.store.recent, conversation_id, limit=limit)


@router.get("/{action_id}")
async def action_detail(action_id: str, svc: Services = Depends(services)) -> ActionDetail:
    store = svc.actions.store
    await svc.db.run(store.expire_approvals)
    try:
        action = await svc.db.run(store.get, action_id)
    except ActionError as exc:
        raise _http(exc) from None
    return ActionDetail(
        action=action,
        events=await svc.db.run(store.events, action_id),
        approval=await svc.db.run(store.approval, action_id),
    )


@router.post("/{action_id}/approve")
async def approve(action_id: str, body: ApproveBody, svc: Services = Depends(services)) -> Action:
    try:
        action = await svc.db.run(svc.actions.store.get, action_id)
        ctx = ToolContext(services=svc, conversation_id=action.conversation_id)
        return await svc.actions.approve(action_id, body.operation_key, ctx)
    except ActionError as exc:
        raise _http(exc) from None


@router.post("/{action_id}/deny")
async def deny(action_id: str, svc: Services = Depends(services)) -> Action:
    try:
        return await svc.actions.deny(action_id)
    except ActionError as exc:
        raise _http(exc) from None


@router.post("/{action_id}/cancel")
async def cancel(action_id: str, svc: Services = Depends(services)) -> dict[str, Any]:
    """`acknowledged` is "requested" when it had already begun: that is not a promise it stopped."""
    try:
        action, acknowledged = await svc.actions.cancel(action_id)
    except ActionError as exc:
        raise _http(exc) from None
    return {"acknowledged": acknowledged, "action": action.model_dump(mode="json")}


@router.post("/{action_id}/reconcile")
async def reconcile(action_id: str, svc: Services = Depends(services)) -> Action:
    """Check again whether an action with an unknown outcome took effect. Does not repeat it."""
    try:
        action = await svc.db.run(svc.actions.store.get, action_id)
        ctx = ToolContext(services=svc, conversation_id=action.conversation_id)
        return await svc.actions.reconcile(action_id, ctx)
    except ActionError as exc:
        raise _http(exc) from None
