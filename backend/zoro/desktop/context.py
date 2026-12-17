"""Which application "it" means, decided from what the backend knows about this conversation.

The source is the action record, not the text of earlier replies: the application of the last
desktop action in this conversation. If the user has since talked about a different one, or there
has been no action and no single application was mentioned, the answer is more than one name or
none, and ZORO asks. Nothing here says whether that application is still open.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from zoro.actions.model import Action
from zoro.desktop.catalog import SPECS
from zoro.desktop.requests import mentioned
from zoro.memory.conversations import StoredMessage

_NAMES = {spec.id: spec.name for spec in SPECS}
_IDS = {spec.name: spec.id for spec in SPECS}


def _when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def candidates(
    actions: Sequence[Action], history: Sequence[StoredMessage], current_message: int
) -> list[str]:
    """Names of the applications a reference could mean: one is an answer, several or none are not.

    `actions` are this conversation's, newest first; `history` is oldest first.
    """
    last: str | None = None
    since: datetime | None = None
    for action in actions:
        name = (action.parameters or {}).get("app")
        if name in _IDS:
            last, since = _IDS[name], _when(action.created_at)
            break
    for message in reversed(history):
        if message.role != "user" or message.id == current_message:
            continue
        if since is not None and _when(message.created_at) <= since:
            break
        named = mentioned(message.content)
        if named:
            found = named | ({last} if last else set())
            return [_NAMES[i] for i in _order(found)]
    return [_NAMES[last]] if last else []


def _order(ids: set[str]) -> list[str]:
    return [spec.id for spec in SPECS if spec.id in ids]
