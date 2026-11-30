"""Daily provider usage totals must hold values beyond the 32-bit integer range.

SQLite stores every INTEGER in up to 8 bytes, so only the PostgreSQL run of this
file can catch a 32-bit column.
"""

from datetime import UTC, datetime
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from mealie.db.models.healthlabs import HealthLabsNutritionProviderUsage
from mealie.services.healthlabs.nutrition_provider_budget import NutritionProviderBudget

INT32_MAX = 2**31 - 1
# Each amount fits in 32 bits on its own; two of them do not.
TOKENS = 1_500_000_000
USAGE_NOW = datetime(2044, 2, 29, 12, tzinfo=UTC)


def _usage_row(session: Session) -> HealthLabsNutritionProviderUsage:
    session.expire_all()
    usage = session.scalar(
        sa.select(HealthLabsNutritionProviderUsage).where(
            HealthLabsNutritionProviderUsage.usage_date == USAGE_NOW.date()
        )
    )
    assert usage is not None
    return usage


def test_daily_provider_totals_above_int32_persist_exactly(session: Session) -> None:
    budget = NutritionProviderBudget(
        session,
        daily_request_limit=10,
        daily_budget_usd=Decimal("100000"),
        input_usd_per_million_tokens=Decimal("1"),
        output_usd_per_million_tokens=Decimal("1"),
        now=lambda: USAGE_NOW,
    )
    try:
        # Reservations that each fit in 32 bits accumulate past the limit within one day.
        first = budget.reserve(TOKENS, 0)
        second = budget.reserve(TOKENS, 0)
        assert first is not None and second is not None
        assert _usage_row(session).reserved_microusd == 2 * TOKENS > INT32_MAX

        # A single reservation can also exceed the limit by itself.
        third = budget.reserve(0, 2 * TOKENS)
        assert third is not None
        assert third.reserved_microusd == 2 * TOKENS > INT32_MAX
        assert _usage_row(session).reserved_microusd == 4 * TOKENS

        budget.record(first, {"input_tokens": TOKENS, "cached_input_tokens": TOKENS, "output_tokens": 0})
        budget.record(second, {"input_tokens": TOKENS, "cached_input_tokens": TOKENS, "output_tokens": 0})
        budget.record(third, {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 2 * TOKENS})

        usage = _usage_row(session)
        assert (
            usage.request_count,
            usage.reserved_microusd,
            usage.spent_microusd,
            usage.input_tokens,
            usage.cached_input_tokens,
            usage.output_tokens,
        ) == (3, 0, 4 * TOKENS, 2 * TOKENS, 2 * TOKENS, 2 * TOKENS)
        assert min(usage.spent_microusd, usage.input_tokens, usage.cached_input_tokens, usage.output_tokens) > (
            INT32_MAX
        )
    finally:
        session.rollback()
        session.execute(
            sa.delete(HealthLabsNutritionProviderUsage).where(
                HealthLabsNutritionProviderUsage.usage_date == USAGE_NOW.date()
            )
        )
        session.commit()
