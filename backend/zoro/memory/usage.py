"""Usage ledger: one row per provider request, used for the monthly paid-spend budget."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from zoro.intelligence.pricing import CostClass
from zoro.intelligence.types import Usage
from zoro.memory.database import Database


def current_month(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


class ProviderUsage(BaseModel):
    provider: str
    requests: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    estimated_requests: int


class MonthUsage(BaseModel):
    month: str
    paid_usd: float
    providers: list[ProviderUsage]


class UsageLedger:
    def __init__(self, db: Database) -> None:
        self._db = db

    def record(
        self,
        provider: str,
        model: str,
        cost_class: CostClass,
        usage: Usage,
        cost_usd: float,
        conversation_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        self._db.execute(
            "INSERT INTO usage_ledger (month, provider, model, cost_class, input_tokens, output_tokens, "
            "cache_read_tokens, cache_write_tokens, estimated, cost_usd, conversation_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                current_month(now),
                provider,
                model,
                cost_class,
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_tokens,
                usage.cache_write_tokens,
                int(usage.estimated),
                max(0.0, cost_usd),
                conversation_id,
            ),
        )

    def reserve(
        self,
        provider: str,
        model: str,
        usage: Usage,
        cost_usd: float,
        limit_usd: float,
        conversation_id: str | None = None,
        now: datetime | None = None,
    ) -> int | None:
        """Enter a paid request at its worst case, unless the month would pass `limit_usd`.

        One statement checks and writes, so this holds between requests and between processes.
        """
        month = current_month(now)
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO usage_ledger (month, provider, model, cost_class, input_tokens, "
                "output_tokens, estimated, cost_usd, conversation_id) "
                "SELECT ?, ?, ?, 'paid', ?, ?, 1, ?, ? WHERE "
                "(SELECT COALESCE(SUM(cost_usd), 0) FROM usage_ledger WHERE month = ?) + ? <= ?",
                (
                    month, provider, model, usage.input_tokens, usage.output_tokens, cost_usd,
                    conversation_id, month, cost_usd, limit_usd,
                ),  # fmt: skip
            )
            return cursor.lastrowid if cursor.rowcount == 1 else None

    def settle(self, entry: int, usage: Usage, cost_usd: float) -> None:
        self._db.execute(
            "UPDATE usage_ledger SET input_tokens = ?, output_tokens = ?, cache_read_tokens = ?, "
            "cache_write_tokens = ?, estimated = ?, cost_usd = ? WHERE id = ?",
            (
                usage.input_tokens, usage.output_tokens, usage.cache_read_tokens,
                usage.cache_write_tokens, int(usage.estimated), max(0.0, cost_usd), entry,
            ),  # fmt: skip
        )

    def release(self, entry: int) -> None:
        """The provider refused the request, so nothing was charged."""
        self._db.execute("DELETE FROM usage_ledger WHERE id = ?", (entry,))

    def cost_of(self, entry: int) -> float:
        row = self._db.fetchone("SELECT cost_usd FROM usage_ledger WHERE id = ?", (entry,))
        return float(row["cost_usd"]) if row else 0.0

    def paid_spend(self, month: str | None = None) -> float:
        row = self._db.fetchone(
            "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM usage_ledger WHERE month = ?",
            (month or current_month(),),
        )
        return float(row["total"]) if row else 0.0

    def month_summary(self, month: str | None = None) -> MonthUsage:
        month = month or current_month()
        rows = self._db.fetchall(
            "SELECT provider, COUNT(*) AS requests, SUM(input_tokens) AS input_tokens, "
            "SUM(output_tokens) AS output_tokens, SUM(cost_usd) AS cost_usd, "
            "SUM(estimated) AS estimated_requests FROM usage_ledger WHERE month = ? "
            "GROUP BY provider ORDER BY provider",
            (month,),
        )
        providers = [ProviderUsage(**dict(r)) for r in rows]
        return MonthUsage(month=month, paid_usd=sum(p.cost_usd for p in providers), providers=providers)

    def purge_older_than(self, days: int, now: datetime | None = None) -> int:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
        return self._db.execute(
            "DELETE FROM usage_ledger WHERE created_at < ?", (cutoff.strftime("%Y-%m-%dT%H:%M:%S.000Z"),)
        )
