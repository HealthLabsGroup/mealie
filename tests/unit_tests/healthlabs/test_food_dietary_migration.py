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
