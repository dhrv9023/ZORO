"""Background purge of old conversations (user-configurable) and old usage rows (13 months)."""

from __future__ import annotations

import asyncio
import logging

from zoro.memory.conversations import ConversationStore
from zoro.memory.database import Database
from zoro.memory.settings_store import SettingsStore
from zoro.memory.usage import UsageLedger

log = logging.getLogger(__name__)

PURGE_INTERVAL_S = 6 * 3600
USAGE_KEEP_DAYS = 400  # keeps the previous 12 months visible for comparison


def purge_once(conversations: ConversationStore, usage: UsageLedger, settings: SettingsStore) -> tuple[int, int]:
    days = settings.get().history_retention_days
    removed = conversations.purge_older_than(days)
    removed_usage = usage.purge_older_than(USAGE_KEEP_DAYS)
    if removed or removed_usage:
        log.info("Retention: removed %d conversation(s), %d usage row(s)", removed, removed_usage)
    return removed, removed_usage


async def retention_loop(
    db: Database, conversations: ConversationStore, usage: UsageLedger, settings: SettingsStore
) -> None:
    while True:
        try:
            await db.run(purge_once, conversations, usage, settings)
        except Exception:  # a failed purge must never take the backend down
            log.exception("Retention purge failed")
        await asyncio.sleep(PURGE_INTERVAL_S)
