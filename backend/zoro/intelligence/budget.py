"""Monthly paid-spend guard. Checked before *every* provider request, including tool rounds."""

from __future__ import annotations

from zoro.intelligence.pricing import cost_usd, worst_case_cost
from zoro.intelligence.registry import ResolvedModel
from zoro.intelligence.types import Usage
from zoro.memory.database import Database
from zoro.memory.settings_store import UserSettings
from zoro.memory.usage import UsageLedger


class BudgetBlocked(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class BudgetGuard:
    def __init__(self, db: Database, ledger: UsageLedger) -> None:
        self._db = db
        self._ledger = ledger

    async def check(
        self, settings: UserSettings, model: ResolvedModel, input_tokens: int, max_output_tokens: int
    ) -> None:
        billing = model.billing
        if billing.cost_class == "free":
            return
        if billing.cost_class == "unknown" or billing.pricing is None:
            raise BudgetBlocked(f"{model.model}: price unknown, so paid use is blocked")
        if not settings.allow_paid:
            raise BudgetBlocked("Paid models are switched off")
        spent = await self._db.run(self._ledger.paid_spend)
        worst = worst_case_cost(billing.pricing, input_tokens, max_output_tokens)
        if spent + worst > settings.monthly_budget_usd:
            raise BudgetBlocked(
                f"Monthly budget ${settings.monthly_budget_usd:.2f} would be exceeded "
                f"(spent ${spent:.4f}, this request could cost up to ${worst:.4f})"
            )

    async def record(self, model: ResolvedModel, usage: Usage, conversation_id: str | None) -> float:
        pricing = model.billing.pricing
        cost = cost_usd(pricing, usage) if pricing is not None and model.billing.cost_class == "paid" else 0.0
        await self._db.run(
            self._ledger.record,
            model.provider,
            model.model,
            model.billing.cost_class,
            usage,
            cost,
            conversation_id,
        )
        return cost
