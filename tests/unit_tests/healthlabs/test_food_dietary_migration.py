import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from mealie.db.migration_types import GUID
from mealie.db.models.healthlabs import HealthLabsFoodDietary
from tests.utils.alembic_reader import ALEMBIC_MIGRATIONS, import_file

TABLE = "healthlabs_food_dietary"


def test_nut_16_3_food_dietary_migration_matches_the_model_and_rolls_back() -> None:
    migration = import_file("food_dietary", next(ALEMBIC_MIGRATIONS.glob("*add_healthlabs_food_dietary.py")))
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        meta = sa.MetaData()
        sa.Table("ingredient_foods", meta, sa.Column("id", GUID(), primary_key=True))
        meta.create_all(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

        inspector = sa.inspect(connection)
        columns = {column["name"]: column["nullable"] for column in inspector.get_columns(TABLE)}
        assert columns == {column.name: column.nullable for column in HealthLabsFoodDietary.__table__.columns}
        unique = {tuple(index["column_names"]) for index in inspector.get_indexes(TABLE) if index["unique"]}
        assert unique == {("ingredient_food_id",)}
        (foreign_key,) = inspector.get_foreign_keys(TABLE)
        assert foreign_key["referred_table"] == "ingredient_foods"
        assert foreign_key["options"]["ondelete"] == "CASCADE"

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert TABLE not in sa.inspect(connection).get_table_names()
    engine.dispose()


@pytest.mark.parametrize("backported", [True, False])
def test_nut_16_3_a_database_past_the_old_place_gets_the_table_too(backported: bool) -> None:
    """The table is the same whether it came with the 3.28 line or is added at the end, and marks stay."""
    first, ensure = (
        import_file(name, next(ALEMBIC_MIGRATIONS.glob(f"*{name}.py")))
        for name in ("add_healthlabs_food_dietary", "ensure_healthlabs_food_dietary")
    )
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        meta = sa.MetaData()
        sa.Table("ingredient_foods", meta, sa.Column("id", GUID(), primary_key=True))
        meta.create_all(connection)

        def shape() -> tuple[dict, set]:
            inspector = sa.inspect(connection)
            columns = {
                column["name"]: (str(column["type"]), column["nullable"]) for column in inspector.get_columns(TABLE)
            }
            return columns, {(index["name"], index["unique"]) for index in inspector.get_indexes(TABLE)}

        with Operations.context(MigrationContext.configure(connection)):
            first.upgrade()
            expected = shape()
            if backported:
                connection.execute(
                    sa.text(
                        f"INSERT INTO {TABLE} (id, ingredient_food_id, allergens, diets, source, checked_at) "
                        "VALUES ('1', '2', '{}', '{}', 'person', '2026-12-26')"
                    )
                )
            else:
                first.downgrade()

            ensure.upgrade()
            assert shape() == expected
            ensure.downgrade()

        assert connection.scalar(sa.text(f"SELECT count(*) FROM {TABLE}")) == int(backported)
    engine.dispose()
