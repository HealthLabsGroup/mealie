from collections.abc import Collection, Iterable, Mapping, Sequence
from enum import StrEnum
from typing import ClassVar
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from mealie.db.models._model_utils.datetime import get_utc_now
from mealie.db.models.healthlabs import HealthLabsFoodDietary
from mealie.db.models.recipe import IngredientFoodModel
from mealie.db.models.recipe.ingredient import IngredientFoodAliasModel
from mealie.schema.healthlabs.dietary import (
    HealthLabsAllergen,
    HealthLabsDiet,
    HealthLabsDietary,
    HealthLabsDietaryStatus,
    HealthLabsFoodDietaryOut,
    HealthLabsFoodDietaryWrite,
)
from mealie.services.healthlabs.food_names import foods_in, number_variants

# The first status found in any ingredient decides for the whole recipe.
RECIPE_PRECEDENCE = (
    HealthLabsDietaryStatus.CONTAINS,
    HealthLabsDietaryStatus.COULDNT_CHECK,
    HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT,
    HealthLabsDietaryStatus.DOESNT_CONTAIN,
)
POSSIBLE = (HealthLabsDietaryStatus.CONTAINS, HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT)


def _complete[K: StrEnum](keys: type[K], values: Mapping[str, str]) -> dict[K, HealthLabsDietaryStatus]:
    return {key: HealthLabsDietaryStatus(values.get(key, HealthLabsDietaryStatus.COULDNT_CHECK)) for key in keys}


def _combine[K: StrEnum](
    keys: type[K], foods: Sequence[Mapping[K, HealthLabsDietaryStatus]], named: Collection[StrEnum]
) -> dict[K, HealthLabsDietaryStatus]:
    unchecked = HealthLabsDietaryStatus.COULDNT_CHECK
    combined = {
        key: min((food.get(key, unchecked) for food in foods), key=RECIPE_PRECEDENCE.index, default=unchecked)
        for key in keys
    }
    free = HealthLabsDietaryStatus.DOESNT_CONTAIN
    return {key: unchecked if status == free and key in named else status for key, status in combined.items()}


def possible_marks(dietary: HealthLabsDietary) -> frozenset[HealthLabsAllergen | HealthLabsDiet]:
    """The allergens that a food has or may have, and the diets that it breaks or may break."""
    return frozenset(
        key for marks in (dietary.allergens, dietary.diets) for key, status in marks.items() if status in POSSIBLE
    )


class MarkedFoods:
    """What the checked foods of a group contain, by every name of theirs.

    What they only may contain is left out: it would make many old recipes unknown. New lines are held for it.
    """

    _cache: ClassVar[dict[UUID, tuple[object, MarkedFoods]]] = {}

    def __init__(self, marks: dict[str, frozenset[HealthLabsAllergen | HealthLabsDiet]]) -> None:
        self._marks = marks

    @classmethod
    def of_group(cls, session: Session, group_id: UUID) -> MarkedFoods:
        """Reading all foods takes tens of milliseconds, so they are read again only after a change."""
        revision = cls._revision(session, group_id)
        cached = cls._cache.get(group_id)
        if cached is None or cached[0] != revision:
            cached = cls._cache[group_id] = (revision, cls._read(session, group_id))
        return cached[1]

    @staticmethod
    def _revision(session: Session, group_id: UUID) -> object:
        in_group = IngredientFoodModel.group_id == group_id

        def state(changed: sa.ColumnElement) -> tuple[sa.ColumnElement, ...]:
            # The sum also sees a change that began before the newest one and was saved after it.
            return sa.func.count(), sa.func.max(changed), sa.func.sum(sa.extract("epoch", changed))

        food, alias, dietary = IngredientFoodModel, IngredientFoodAliasModel, HealthLabsFoodDietary
        return tuple(
            tuple(session.execute(query).one())
            for query in (
                sa.select(*state(food.update_at)).where(in_group),
                sa.select(*state(alias.update_at)).join(food, food.id == alias.food_id).where(in_group),
                sa.select(*state(dietary.update_at)).join(food, food.id == dietary.ingredient_food_id).where(in_group),
            )
        )

    @classmethod
    def _read(cls, session: Session, group_id: UUID) -> MarkedFoods:
        food, alias, dietary = IngredientFoodModel, IngredientFoodAliasModel, HealthLabsFoodDietary
        keys = (*HealthLabsAllergen, *HealthLabsDiet)
        rows = session.execute(
            sa.select(food.id, food.name, food.plural_name, dietary.allergens, dietary.diets)
            .join(dietary, dietary.ingredient_food_id == food.id)
            .where(food.group_id == group_id)
        ).all()
        by_id = {
            row.id: frozenset(
                key for key in keys if {**row.allergens, **row.diets}.get(key.value) == HealthLabsDietaryStatus.CONTAINS
            )
            for row in rows
        }
        names = [(row.id, name) for row in rows for name in (row.name, row.plural_name) if name]
        aliases = session.execute(
            sa.select(alias.food_id, alias.name)
            .join(food, food.id == alias.food_id)
            .where(food.group_id == group_id, alias.name.is_not(None))
        )
        names += [(row.food_id, row.name) for row in aliases if row.food_id in by_id]
        marks: dict[str, frozenset[HealthLabsAllergen | HealthLabsDiet]] = {}
        for food_id, name in names:
            key = food.normalize(name)
            marks[key] = marks.get(key, frozenset()) | by_id[food_id]  # of a shared name, everything counts
        return cls(marks)

    def _lookup(self, name: str) -> frozenset[HealthLabsAllergen | HealthLabsDiet] | None:
        key = IngredientFoodModel.normalize(name)
        if key in self._marks:
            return self._marks[key]
        found = [self._marks[variant] for variant in number_variants(key) if variant in self._marks]
        return frozenset().union(*found) if found else None

    def named_in(self, text: str, own_names: Iterable[str]) -> frozenset[HealthLabsAllergen | HealthLabsDiet]:
        return frozenset().union(*foods_in(text, own_names, self._lookup))


class FoodDietaryService:
    """Allergens and diets of foods. They need no nutrient match."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_many(self, food_ids: Iterable[UUID]) -> dict[UUID, HealthLabsFoodDietaryOut]:
        """Foods that were never checked are absent from the result."""
        ids = set(food_ids)
        if not ids:
            return {}
        rows = self.session.scalars(
            sa.select(HealthLabsFoodDietary).where(HealthLabsFoodDietary.ingredient_food_id.in_(ids))
        )
        return {
            row.ingredient_food_id: HealthLabsFoodDietaryOut(
                allergens=_complete(HealthLabsAllergen, row.allergens),
                diets=_complete(HealthLabsDiet, row.diets),
                source=row.source,
                checked_at=row.checked_at,
            )
            for row in rows
        }

    def upsert_many(self, group_id: UUID, items: Sequence[HealthLabsFoodDietaryWrite]) -> int:
        """Replace the marks of the given foods of one group. All or nothing; the caller commits."""
        by_food = {item.food_id: item for item in items}
        if not by_food:
            return 0
        known = set(
            self.session.scalars(
                sa.select(IngredientFoodModel.id).where(
                    IngredientFoodModel.id.in_(by_food), IngredientFoodModel.group_id == group_id
                )
            )
        )
        if missing := by_food.keys() - known:
            raise LookupError(f"Foods not found in the group: {', '.join(sorted(map(str, missing)))}")

        rows = {
            row.ingredient_food_id: row
            for row in self.session.scalars(
                sa.select(HealthLabsFoodDietary).where(HealthLabsFoodDietary.ingredient_food_id.in_(by_food))
            )
        }
        for food_id, item in by_food.items():
            row = rows.get(food_id)
            if row is None:
                row = HealthLabsFoodDietary(ingredient_food_id=food_id)
                self.session.add(row)
            row.allergens = {key.value: status.value for key, status in item.allergens.items()}
            row.diets = {key.value: status.value for key, status in item.diets.items()}
            row.source = item.source
            row.checked_at = item.checked_at or get_utc_now()
        self.session.flush()
        return len(by_food)

    @staticmethod
    def combine(foods: Sequence[HealthLabsDietary | None], named: Collection[StrEnum] = ()) -> HealthLabsDietary:
        """Marks of a recipe; None stands for an ingredient without a checked food.

        `named` are allergens and diets that the text of a line speaks of beside its food: when no food
        has or may have them, the recipe is not free of them but unknown.
        """
        return HealthLabsDietary(
            allergens=_combine(HealthLabsAllergen, [food.allergens if food else {} for food in foods], named),
            diets=_combine(HealthLabsDiet, [food.diets if food else {} for food in foods], named),
        )
