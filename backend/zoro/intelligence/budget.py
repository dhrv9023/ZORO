"""Monthly cloud spending limit, in rupees, for every request that has a price.

The worst-case cost of a request is written to the usage ledger before it is sent, in the same
database transaction that checks the limit. Two requests at once therefore cannot both take the last
of the budget, and a crash leaves the larger amount on record, never nothing. Afterwards the entry
is corrected to the usage the provider reported; if it reported none, the worst case stands.
"""

from __future__ import annotations

from zoro.intelligence.pricing import cost_usd, worst_case_cost
from zoro.intelligence.registry import ResolvedModel
from zoro.intelligence.types import Usage
from zoro.memory.database import Database
from zoro.memory.settings_store import HARD_LIMIT_INR, UserSettings
from zoro.memory.usage import UsageLedger

# Rupees charged can exceed price x exchange rate: 18% GST and a worse bank rate.
INR_MARGIN = 1.25


def inr_per_usd(settings: UserSettings) -> float:
    return settings.usd_inr_rate * INR_MARGIN


def limit_inr(settings: UserSettings) -> float:
    return min(
        settings.monthly_budget_inr,
        HARD_LIMIT_INR,
        settings.monthly_budget_usd * inr_per_usd(settings),
    )


class BudgetBlocked(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class BudgetGuard:
    def __init__(self, db: Database, ledger: UsageLedger) -> None:
        self._db = db
        self._ledger = ledger

    async def reserve(
        self,
        settings: UserSettings,
        model: ResolvedModel,
        input_tokens: int,
        max_output_tokens: int,
        conversation_id: str | None = None,
    ) -> int | None:
        """Set aside this request's worst case, or raise BudgetBlocked. None: it costs nothing."""
        billing = model.billing
        if billing.cost_class == "free":
            return None
        if billing.cost_class == "unknown" or billing.pricing is None:
            raise BudgetBlocked(f"{model.model}: price unknown, so paid use is blocked")
        if not settings.allow_paid:
            raise BudgetBlocked("Paid models are switched off")
        worst = worst_case_cost(billing.pricing, input_tokens, max_output_tokens)
        rate, limit = inr_per_usd(settings), limit_inr(settings)
        usage = Usage(input_tokens, max_output_tokens, estimated=True)
        entry = await self._db.run(
            self._ledger.reserve,
            model.provider,
            model.model,
            usage,
            worst,
            limit / rate,
            conversation_id,
        )
        if entry is None:
            spent = await self._db.run(self._ledger.paid_spend) * rate
            raise BudgetBlocked(
                f"The monthly cloud limit is reached: about ₹{spent:.2f} of ₹{limit:.2f} is used, "
                f"₹{max(0.0, limit - spent):.2f} is left, and this request could cost "
                f"₹{worst * rate:.2f}"
            )
        return entry

    async def settle(
        self,
        entry: int | None,
        model: ResolvedModel,
        usage: Usage | None,
        conversation_id: str | None = None,
        *,
        rejected: bool = False,
    ) -> float:
        """Replace a reservation with what happened, and return the cost in USD."""
        if entry is None:
            if usage is not None:
                await self._db.run(
                    self._ledger.record, model.provider, model.model, model.billing.cost_class,
                    usage, 0.0, conversation_id,
                )  # fmt: skip
            return 0.0
        if rejected:
            await self._db.run(self._ledger.release, entry)
            return 0.0
        if usage is None:
            return await self._db.run(self._ledger.cost_of, entry)
        assert model.billing.pricing is not None
        cost = cost_usd(model.billing.pricing, usage)
        await self._db.run(self._ledger.settle, entry, usage, cost)
        return cost
