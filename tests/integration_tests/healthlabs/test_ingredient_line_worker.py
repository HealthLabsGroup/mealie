"""Choices and headings in new recipes are settled by themselves (NUT-16.9, NUT-16.14–NUT-16.17)."""

import asyncio
from uuid import uuid4

import pytest
import sqlalchemy as sa

from mealie.db.models.healthlabs import HealthLabsNutritionProviderUsage, HealthLabsNutritionWork
from mealie.db.models.recipe import RecipeIngredientModel
from mealie.schema.recipe import IngredientFoodSave, IngredientUnitSave, RecipeDraft, RecipeIngredient
from mealie.services.healthlabs.ingredient_line_worker import IngredientLineWorker
from mealie.services.healthlabs.nutrition_worker import NutritionReconciliationWorker
from mealie.services.healthlabs.revision_service import RecipeRevisionService
from mealie.services.openai.openai import OpenAIRequestRejected
from tests.integration_tests.healthlabs.test_food_dietary_worker import Calls
from tests.integration_tests.healthlabs.test_nutrition_curator_worker import _provider
from tests.integration_tests.healthlabs.test_nutrition_curator_worker import curator_settings as _curator_settings
from tests.integration_tests.healthlabs.test_recipe_metadata_worker import _fake_client

curator_settings = _curator_settings


@pytest.fixture(autouse=True)
def ready(unique_user_fn_scoped, curator_settings):
    session = unique_user_fn_scoped.repos.session
    session.execute(sa.delete(HealthLabsNutritionProviderUsage))
    session.commit()
    _provider(unique_user_fn_scoped)
    unique_user_fn_scoped.repos.ingredient_units.create(
        IngredientUnitSave(group_id=unique_user_fn_scoped.group_id, name="tablespoon", abbreviation="tbsp")
    )


def _food(user, name):
    return user.repos.ingredient_foods.create(IngredientFoodSave(group_id=user.group_id, name=name))


def _recipe(user, *lines: RecipeIngredient | str):
    recipe = user.repos.recipes.create(
        RecipeDraft(
            name=f"Lines {uuid4()}",
            user_id=user.user_id,
            household_id=user.household_id,
            group_id=user.group_id,
            recipe_ingredient=[
                RecipeIngredient(original_text=line, note="", quantity=None) if isinstance(line, str) else line
                for line in lines
            ],
        )
    )
    user.repos.session.commit()
    _rules(user)
    return recipe


def _rules(user):
    """The free rules go first, without the AI, as in production."""
    asyncio.run(NutritionReconciliationWorker(user.repos.session, group_id=user.group_id, batch_size=60).run())


def _rows(user, recipe) -> list[RecipeIngredientModel]:
    user.repos.session.expire_all()
    return list(
        user.repos.session.scalars(
            sa.select(RecipeIngredientModel)
            .where(RecipeIngredientModel.recipe_id == recipe.id)
            .order_by(RecipeIngredientModel.position)
        )
    )


def _answer(monkeypatch, user, kind, foods=(), quantity=None, unit=None, mutate=None) -> Calls:
    def fill(result):
        result.clear()
        result.update(kind=kind, foods=list(foods), quantity=quantity, unit=unit)

    calls = Calls()
    _fake_client(monkeypatch, user.repos.session, calls, transform=fill, mutate=mutate, expected_model="test/model-v1")
    return calls


def _open(user, recipe) -> list[int]:
    ids = {row.id for row in _rows(user, recipe)}
    return [line for line in IngredientLineWorker(user.repos.session).line_ids(limit=10_000) if line in ids]


def _read(user, row) -> bool:
    return asyncio.run(IngredientLineWorker(user.repos.session).read(row.id))


def test_nut_16_14_a_choice_is_linked_to_one_shared_food(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    text = "2 tbsp olive oil or ghee"
    recipe = _recipe(user, text)
    calls = _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 2, "tablespoon")

    assert _open(user, recipe) == [_rows(user, recipe)[0].id]
    assert _read(user, _rows(user, recipe)[0])

    (row,) = _rows(user, recipe)
    assert (row.food.name, row.quantity, row.unit.name, row.original_text) == (
        "olive oil or ghee",
        2,
        "tablespoon",
        text,
    )
    assert _open(user, recipe) == []
    assert calls[0]["context"]["line"] == text
    # Plans of Ephra refer to a revision of the recipe.
    revision = RecipeRevisionService(user.repos.session).latest(recipe.id)
    assert revision.snapshot["recipe_ingredient"][0]["food"]["name"] == "olive oil or ghee"


def test_nut_16_14_the_same_choice_in_another_order_is_the_same_food(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    food = _food(user, "ghee or olive oil")
    recipe = _recipe(user, "1 tbsp olive oil or ghee")
    _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 1, "tablespoon")

    assert _read(user, _rows(user, recipe)[0])
    assert _rows(user, recipe)[0].food_id == food.id


def test_nut_16_14_an_amount_that_is_not_in_the_text_is_left_out(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "2 tbsp olive oil or ghee")
    _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 20, "tablespoon")

    assert _read(user, _rows(user, recipe)[0])
    (row,) = _rows(user, recipe)
    assert (row.food.name, row.quantity, row.unit_id) == ("olive oil or ghee", None, None)


def test_nut_16_14_a_line_in_russian_gets_english_foods(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "Миндальное или конопляное молоко - 2 tbsp")
    _answer(monkeypatch, user, "choice", ["almond milk", "hemp milk"], 2, "tablespoon")

    assert _read(user, _rows(user, recipe)[0])
    assert _rows(user, recipe)[0].food.name == "almond milk or hemp milk"


def test_nut_16_15_a_heading_becomes_the_title_of_the_line_below(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    rice, salt = _food(user, "rice"), _food(user, "salt")
    recipe = _recipe(
        user,
        RecipeIngredient(food=rice, quantity=1),
        "For the peanut sauce:",
        RecipeIngredient(food=salt, quantity=1),
    )
    _answer(monkeypatch, user, "heading")

    assert _read(user, _rows(user, recipe)[1])

    rows = _rows(user, recipe)
    assert [(row.position, row.food_id, row.title) for row in rows] == [
        (0, rice.id, None),
        (1, salt.id, "For the peanut sauce:"),
    ]


def test_nut_16_15_a_last_heading_stays_with_the_ingredient_above(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, RecipeIngredient(food=_food(user, "rice"), quantity=1, note="boiled"), "4 servings")
    _answer(monkeypatch, user, "heading")

    assert _read(user, _rows(user, recipe)[1])
    assert [row.note for row in _rows(user, recipe)] == ["boiled, 4 servings"]


def test_nut_16_17_a_remark_joins_the_ingredient_above(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    salt = RecipeIngredient(food=_food(user, "salt"), quantity=1)
    rice = RecipeIngredient(food=_food(user, "rice"), quantity=1, note="boiled")
    recipe = _recipe(user, rice, "нарезанной", salt)
    _answer(monkeypatch, user, "note")

    assert _read(user, _rows(user, recipe)[1])
    assert [(row.position, row.note) for row in _rows(user, recipe)] == [(0, "boiled, нарезанной"), (1, "")]


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("300 g prawns or mussels", ("choice", ["prawns"])),  # a food left out would hide its allergens
        ("300 g prawns or mussels", ("choice", ["prawns", "squid"])),  # not in the text
        ("chicken or tofu to taste", ("all", ["tofu"])),  # meat left out
        ("a little ground peanut or so", ("heading", [])),  # a food, not a heading
        ("ground almonds)", ("note", [])),  # a food, not a remark
        ("something mysterious", ("unclear", [])),
    ],
)
def test_nut_16_16_an_answer_the_text_does_not_support_changes_nothing(
    unique_user_fn_scoped, monkeypatch, text, answer
):
    user = unique_user_fn_scoped
    recipe = _recipe(user, RecipeIngredient(food=_food(user, "rice"), quantity=1), text)
    _answer(monkeypatch, user, *answer)
    row = _rows(user, recipe)[1]

    assert not _read(user, row)

    rows = _rows(user, recipe)
    assert (len(rows), rows[1].food_id, rows[1].original_text) == (2, None, text)


def test_nut_16_9_an_answer_that_cannot_be_used_is_not_asked_again(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "something mysterious")
    calls = _answer(monkeypatch, user, "unclear")
    row = _rows(user, recipe)[0]
    assert not _read(user, row)

    _food(user, "gorbleflax")  # a new food sends the line through the free rules again
    _rules(user)
    assert _open(user, recipe) == []

    user.repos.session.get(RecipeIngredientModel, row.id).original_text = "something else mysterious"
    user.repos.session.commit()
    _rules(user)
    assert _open(user, recipe) == [row.id]
    assert len(calls) == 1


def test_nut_16_14_a_line_changed_meanwhile_is_left_alone(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "2 tbsp olive oil or ghee")
    row_id = _rows(user, recipe)[0].id
    session = user.repos.session

    async def person_edits():
        session.execute(
            sa.update(RecipeIngredientModel).where(RecipeIngredientModel.id == row_id).values(original_text="salt")
        )
        session.commit()

    _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 2, "tablespoon", mutate=person_edits)

    assert not _read(user, _rows(user, recipe)[0])
    (row,) = _rows(user, recipe)
    assert (row.original_text, row.food_id) == ("salt", None)


def test_nut_16_14_waits_when_the_daily_limit_is_spent(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "2 tbsp olive oil or ghee")
    calls = _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 2, "tablespoon")
    monkeypatch.setattr(
        "mealie.services.healthlabs.nutrition_provider_budget.NutritionProviderBudget.reserve", lambda *_: None
    )

    with pytest.raises(OpenAIRequestRejected):
        _read(user, _rows(user, recipe)[0])
    assert calls == []
    assert len(_open(user, recipe)) == 1
    assert user.repos.session.scalar(
        sa.select(HealthLabsNutritionWork.state).where(
            HealthLabsNutritionWork.target_id == str(_rows(user, recipe)[0].id)
        )
    )
