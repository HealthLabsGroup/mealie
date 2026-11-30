"""Run only against the isolated databases configured by the canonical test harness."""

from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from mealie.core.config import get_app_settings
from mealie.db.models.healthlabs import HealthLabsNutritionProviderUsage

REVISION = "b432e4ee31c5"
TABLE = "healthlabs_nutrition_provider_usage"
WIDENED = ("reserved_microusd", "spent_microusd", "input_tokens", "cached_input_tokens", "output_tokens")
CHECKS = {
    "healthlabs_nutrition_provider_usage_count_nonnegative",
    "healthlabs_nutrition_provider_usage_reserved_nonnegative",
    "healthlabs_nutrition_provider_usage_spent_nonnegative",
    "healthlabs_nutrition_provider_usage_tokens_nonnegative",
}
INT32_MAX = 2**31 - 1
USAGE_DATE = date(2045, 3, 3)
VALUES = {"request_count": 3, "reserved_microusd": 7, "spent_microusd": 11, **dict.fromkeys(WIDENED[2:], 13)}


def _assert_schema(engine: sa.Engine, *, wide: bool) -> None:
    inspector = sa.inspect(engine)
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
    for name in ("request_count", *WIDENED):
        column = columns[name]
        assert isinstance(column["type"], sa.BigInteger) is (wide and name in WIDENED), name
        assert isinstance(column["type"], sa.Integer), name
        assert not column["nullable"], name
        assert str(column["default"]).strip("'") == "0", name
    assert CHECKS <= {constraint["name"] for constraint in inspector.get_check_constraints(TABLE)}
    assert ["usage_date"] in [constraint["column_names"] for constraint in inspector.get_unique_constraints(TABLE)]
    indexes = {index["name"] for index in inspector.get_indexes(TABLE)}
    assert "ix_healthlabs_nutrition_provider_usage_created_at" in indexes


def _stored(engine: sa.Engine) -> dict[str, int]:
    columns = [getattr(HealthLabsNutritionProviderUsage, name) for name in VALUES]
    with engine.connect() as connection:
        row = connection.execute(
            sa.select(*columns).where(HealthLabsNutritionProviderUsage.usage_date == USAGE_DATE)
        ).one()
    return dict(zip(VALUES, row, strict=True))


def _set_reserved(engine: sa.Engine, value: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            sa.update(HealthLabsNutritionProviderUsage)
            .where(HealthLabsNutritionProviderUsage.usage_date == USAGE_DATE)
            .values(reserved_microusd=value)
        )


def test_provider_usage_migration_widens_daily_totals(session: Session) -> None:
    # Release fixture read transactions before PostgreSQL ALTER TABLE locks.
    session.commit()
    session.close()
    engine = sa.create_engine(get_app_settings().DB_URL)
    config = Config(str(Path(__file__).parents[3] / "mealie/alembic/alembic.ini"))
    predecessor = ScriptDirectory.from_config(config).get_revision(REVISION).down_revision
    assert isinstance(predecessor, str)

    try:
        command.downgrade(config, predecessor)
        _assert_schema(engine, wide=False)
        with Session(engine) as legacy:
            legacy.add(HealthLabsNutritionProviderUsage(usage_date=USAGE_DATE, **VALUES))
            legacy.commit()

        command.upgrade(config, REVISION)
        _assert_schema(engine, wide=True)
        assert _stored(engine) == VALUES
        _set_reserved(engine, INT32_MAX + 1)
        assert _stored(engine)["reserved_microusd"] == INT32_MAX + 1

        with pytest.raises(RuntimeError, match="32-bit"):
            command.downgrade(config, predecessor)
        _assert_schema(engine, wide=True)

        _set_reserved(engine, VALUES["reserved_microusd"])
        command.downgrade(config, predecessor)
        _assert_schema(engine, wide=False)
        assert _stored(engine) == VALUES
    finally:
        with engine.begin() as connection:
            connection.execute(
                sa.delete(HealthLabsNutritionProviderUsage).where(
                    HealthLabsNutritionProviderUsage.usage_date == USAGE_DATE
                )
            )
        command.upgrade(config, "head")
        engine.dispose()
