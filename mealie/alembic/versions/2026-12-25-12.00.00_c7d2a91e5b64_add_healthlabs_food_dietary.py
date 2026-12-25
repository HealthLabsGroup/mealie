"""add HealthLabs food allergens and diets

Revision ID: c7d2a91e5b64
Revises: b432e4ee31c5
Create Date: 2026-12-25 12:00:00.000000
"""

import sqlalchemy as sa

from alembic import op
from mealie.db.migration_types import GUID


revision = "c7d2a91e5b64"
down_revision: str | None = "b432e4ee31c5"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None

TABLE = "healthlabs_food_dietary"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", GUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("update_at", sa.DateTime(), nullable=True),
        sa.Column("ingredient_food_id", GUID(), nullable=False),
        sa.Column("allergens", sa.JSON(), nullable=False),
        sa.Column("diets", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["ingredient_food_id"], ["ingredient_foods.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(f"ix_{TABLE}_created_at", TABLE, ["created_at"])
    op.create_index(f"ix_{TABLE}_ingredient_food_id", TABLE, ["ingredient_food_id"], unique=True)


def downgrade() -> None:
    op.drop_index(f"ix_{TABLE}_ingredient_food_id", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_created_at", table_name=TABLE)
    op.drop_table(TABLE)
