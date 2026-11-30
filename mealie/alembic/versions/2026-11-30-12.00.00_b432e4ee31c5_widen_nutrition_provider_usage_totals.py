"""widen HealthLabs nutrition provider usage totals to 64-bit

Revision ID: b432e4ee31c5
Revises: a136609cde0f
Create Date: 2026-11-30 12:00:00.000000
"""

import sqlalchemy as sa

from alembic import op


revision = "b432e4ee31c5"
down_revision: str | None = "a136609cde0f"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None

TABLE = "healthlabs_nutrition_provider_usage"
# Daily sums of micro-USD and tokens. request_count grows by one per request and stays 32-bit.
COLUMNS = ("reserved_microusd", "spent_microusd", "input_tokens", "cached_input_tokens", "output_tokens")
INT32_MAX = 2**31 - 1


def _alter_totals(existing_type: sa.types.TypeEngine, type_: sa.types.TypeEngine) -> None:
    with op.batch_alter_table(TABLE) as batch_op:
        for name in COLUMNS:
            batch_op.alter_column(
                name,
                existing_type=existing_type,
                type_=type_,
                existing_nullable=False,
                existing_server_default="0",
            )


def upgrade() -> None:
    _alter_totals(sa.Integer(), sa.BigInteger())


def downgrade() -> None:
    usage = sa.table(TABLE, *(sa.column(name, sa.BigInteger()) for name in COLUMNS))
    too_large = sa.or_(*(usage.c[name] > INT32_MAX for name in COLUMNS))
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(usage).where(too_large)):
        raise RuntimeError("Provider usage totals exceed the 32-bit range; archive them before downgrade")
    _alter_totals(sa.BigInteger(), sa.Integer())
