from collections.abc import Collection, Iterable, Mapping, Sequence
from enum import StrEnum
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from mealie.db.models._model_utils.datetime import get_utc_now
from mealie.db.models.healthlabs import HealthLabsFoodDietary
from mealie.db.models.recipe import IngredientFoodModel
from mealie.schema.healthlabs.dietary import (
    HealthLabsAllergen,
    HealthLabsDiet,
    HealthLabsDietary,
    HealthLabsDietaryStatus,
    HealthLabsFoodDietaryOut,
    HealthLabsFoodDietaryWrite,
)

# The first status found in any ingredient decides for the whole recipe.
RECIPE_PRECEDENCE = (
    HealthLabsDietaryStatus.CONTAINS,
    HealthLabsDietaryStatus.COULDNT_CHECK,
    HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT,
    HealthLabsDietaryStatus.DOESNT_CONTAIN,
)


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
        has them, the recipe is not free of them but unknown.
        """
        return HealthLabsDietary(
            allergens=_combine(HealthLabsAllergen, [food.allergens if food else {} for food in foods], named),
            diets=_combine(HealthLabsDiet, [food.diets if food else {} for food in foods], named),
        )
