"""New foods get allergens and diets by themselves; written rules check the AI (NUT-16.2, NUT-16.11)."""

import asyncio
from uuid import uuid4

import pytest
import sqlalchemy as sa

from mealie.db.models.healthlabs import HealthLabsNutritionProviderUsage
from mealie.schema.healthlabs.dietary import HealthLabsAllergen, HealthLabsDiet, HealthLabsFoodDietaryWrite
from mealie.schema.recipe.recipe_ingredient import RecipeIngredient, SaveIngredientFood
from mealie.services.healthlabs.food_dietary_service import FoodDietaryService
from mealie.services.healthlabs.food_dietary_worker import FoodDietaryWorker
from mealie.services.openai.openai import OpenAIRequestRejected
from tests.integration_tests.healthlabs.test_nutrition_curator_worker import _provider
from tests.integration_tests.healthlabs.test_nutrition_curator_worker import curator_settings as _curator_settings
from tests.integration_tests.healthlabs.test_recipe_metadata_reads import _recipe
from tests.integration_tests.healthlabs.test_recipe_metadata_worker import _fake_client

curator_settings = _curator_settings


@pytest.fixture(autouse=True)
def clean_budget(unique_user_fn_scoped):
    session = unique_user_fn_scoped.repos.session
    session.execute(sa.delete(HealthLabsNutritionProviderUsage))
    session.commit()


def _food(user, name: str, line: str | None = None):
    food = user.repos.ingredient_foods.create(
        SaveIngredientFood(group_id=user.group_id, name=f"{name} {uuid4().hex[:6]}")
    )
    recipe, _ = _recipe(user)
    recipe.recipe_ingredient = [RecipeIngredient(food=food, quantity=1, note="", original_text=line or f"1 {name}")]
    user.repos.recipes.update(recipe.slug, recipe)
    user.repos.session.commit()
    return food


def _answer(monkeypatch, user, calls, **marks):
    def fill(result):
        result.clear()
        result["allergens"] = {key.value: marks.get(key.value, "doesnt_contain") for key in HealthLabsAllergen}
        result["diets"] = {key.value: marks.get(key.value, "doesnt_contain") for key in HealthLabsDiet}

    _fake_client(monkeypatch, user.repos.session, calls, transform=fill, expected_model="test/model-v1")


def _marks(user, food):
    user.repos.session.expire_all()
    return FoodDietaryService(user.repos.session).get_many([food.id]).get(food.id)


class Calls(list):
    """The shared stand-in reads the recipe-estimate context; a food message has none."""

    def append(self, value):
        super().append({**value, "context": {"phase": "food", "ingredients": [], **value["context"]}})


def _run(user, food) -> bool:
    return asyncio.run(FoodDietaryWorker(user.repos.session).mark(food.id))


def test_nut_16_11_a_new_food_is_marked_once(unique_user_fn_scoped, curator_settings, monkeypatch):
    user = unique_user_fn_scoped
    _provider(user)
    food = _food(user, "zorblat", "2 tbsp zorblat, from the jar")
    calls = Calls()
    _answer(monkeypatch, user, calls, celery="contains", mustard="couldnt_check", vegan="contains")

    assert food.id in FoodDietaryWorker(user.repos.session).food_ids(limit=1000)
    assert _run(user, food)

    marks = _marks(user, food)
    assert marks.allergens["celery"] == "contains"
    assert marks.allergens["mustard"] == "couldnt_check"
    assert marks.allergens["milk"] == "doesnt_contain"
    assert marks.diets["vegan"] == "contains"
    assert marks.source.startswith("ai:")
    assert calls[0]["context"]["recipe_lines"] == ["2 tbsp zorblat, from the jar"]
    # Even with an answer that is partly unknown the food is never asked about again.
    assert food.id not in FoodDietaryWorker(user.repos.session).food_ids(limit=1000)
    assert len(calls) == 1


def test_nut_16_11_marks_of_a_person_stay(unique_user_fn_scoped, curator_settings, monkeypatch):
    user = unique_user_fn_scoped
    _provider(user)
    food = _food(user, "zorblat")
    FoodDietaryService(user.repos.session).upsert_many(
        user.group_id,
        [
            HealthLabsFoodDietaryWrite(
                food_id=food.id,
                allergens=dict.fromkeys(HealthLabsAllergen, "contains"),
                diets=dict.fromkeys(HealthLabsDiet, "contains"),
                source="person",
            )
        ],
    )
    user.repos.session.commit()
    _answer(monkeypatch, user, Calls())

    assert food.id not in FoodDietaryWorker(user.repos.session).food_ids(limit=1000)
    assert not _run(user, food)
    assert _marks(user, food).source == "person"


def test_nut_16_11_waits_when_the_daily_limit_is_spent(unique_user_fn_scoped, curator_settings, monkeypatch):
    user = unique_user_fn_scoped
    _provider(user)
    food = _food(user, "zorblat")
    calls = Calls()
    _answer(monkeypatch, user, calls)
    monkeypatch.setattr(
        "mealie.services.healthlabs.nutrition_provider_budget.NutritionProviderBudget.reserve", lambda *_: None
    )

    with pytest.raises(OpenAIRequestRejected):
        _run(user, food)
    assert calls == []
    assert _marks(user, food) is None


def test_nut_16_2_a_rule_that_disagrees_makes_it_possible(unique_user_fn_scoped, curator_settings, monkeypatch):
    user = unique_user_fn_scoped
    _provider(user)
    food = _food(user, "peanut and prawn sauce")
    _answer(monkeypatch, user, Calls(), crustaceans="contains")

    assert _run(user, food)

    marks = _marks(user, food)
    assert marks.allergens["peanuts"] == "depends_on_product"
    assert marks.allergens["crustaceans"] == "contains"
    assert marks.allergens["celery"] == "doesnt_contain"
    assert marks.diets["vegetarian"] == marks.diets["vegan"] == "depends_on_product"
    assert marks.diets["pescatarian"] == "doesnt_contain"
