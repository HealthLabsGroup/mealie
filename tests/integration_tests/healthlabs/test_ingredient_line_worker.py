"""Choices and headings in new recipes are settled by themselves (NUT-16.9, NUT-16.14–NUT-16.17)."""

import asyncio
from threading import Thread
from unittest.mock import Mock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from mealie.db.models.healthlabs import HealthLabsNutritionProviderUsage, HealthLabsNutritionWork
from mealie.db.models.recipe import RecipeIngredientModel
from mealie.db.models.recipe.instruction import RecipeIngredientRefLink, RecipeInstruction
from mealie.schema.recipe import Recipe, RecipeIngredient, SaveIngredientFood, SaveIngredientUnit
from mealie.services.healthlabs.food_dietary_service import FoodDietaryService
from mealie.services.healthlabs.ingredient_line_worker import IngredientLineWorker
from mealie.services.healthlabs.nutrition_worker import NutritionReconciliationWorker
from mealie.services.healthlabs.revision_service import RecipeRevisionService
from mealie.services.openai.openai import OpenAIRequestRejected
from tests.integration_tests.healthlabs.test_food_dietary import _checked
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
        SaveIngredientUnit(group_id=unique_user_fn_scoped.group_id, name="tablespoon", abbreviation="tbsp")
    )


def _food(user, name):
    return user.repos.ingredient_foods.create(SaveIngredientFood(group_id=user.group_id, name=name))


def _recipe(user, *lines: RecipeIngredient | str) -> Recipe:
    recipe = user.repos.recipes.create(
        Recipe(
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


@pytest.mark.parametrize(
    ("text", "quantity", "unit"),
    [("olive oil or ghee", 1, None), ("2 tbsp olive oil or ghee", 2, "gram")],
)
def test_nut_16_14_an_amount_the_text_does_not_name_is_left_out(
    unique_user_fn_scoped, monkeypatch, text, quantity, unit
):
    user = unique_user_fn_scoped
    user.repos.ingredient_units.create(SaveIngredientUnit(group_id=user.group_id, name="gram", abbreviation="g"))
    recipe = _recipe(user, text)
    _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], quantity, unit)

    assert _read(user, _rows(user, recipe)[0])
    (row,) = _rows(user, recipe)
    assert (row.food.name, row.quantity, row.unit_id) == ("olive oil or ghee", None, None)


def test_nut_16_14_three_foods_in_any_order_are_the_same_food(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    food = _food(user, "rice or potato or carrot")
    recipe = _recipe(user, "potato, rice or carrot")
    _answer(monkeypatch, user, "choice", ["potato", "rice", "carrot"])

    assert _read(user, _rows(user, recipe)[0])
    assert _rows(user, recipe)[0].food_id == food.id


def test_nut_16_14_the_line_and_its_revision_are_saved_together(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "2 tbsp olive oil or ghee")
    _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 2, "tablespoon")
    monkeypatch.setattr(RecipeRevisionService, "record", Mock(side_effect=RuntimeError("no revision")))

    with pytest.raises(RuntimeError):
        _read(user, _rows(user, recipe)[0])
    user.repos.session.rollback()

    assert _rows(user, recipe)[0].food_id is None
    assert len(_open(user, recipe)) == 1  # it is read again


def test_nut_16_17_a_remark_without_a_place_changes_nothing(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, RecipeIngredient(title="Sauce", original_text="finely sliced)", note=""), "mystery stuff")
    _answer(monkeypatch, user, "note")

    assert not _read(user, _rows(user, recipe)[0])
    assert [row.title for row in _rows(user, recipe)] == ["Sauce", None]


@pytest.mark.parametrize(("note", "folded"), [("rinsed twice", True), ("beaten in milk", False)])
def test_nut_16_17_the_note_of_a_remark_is_not_lost(unique_user_fn_scoped, monkeypatch, note, folded):
    user = unique_user_fn_scoped
    recipe = _recipe(user, RecipeIngredient(food=_food(user, "rice"), quantity=1), "finely sliced)")
    _rows(user, recipe)[1].note = note
    user.repos.session.commit()
    _answer(monkeypatch, user, "note")

    assert _read(user, _rows(user, recipe)[1]) is folded

    notes = [row.note for row in _rows(user, recipe)]
    assert notes == (["finely sliced), rinsed twice"] if folded else ["", note])


def test_nut_16_18_the_note_of_a_choice_is_read_too(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, "2 tbsp olive oil or lard")
    _rows(user, recipe)[0].note = "plus butter"
    user.repos.session.commit()
    _answer(monkeypatch, user, "choice", ["olive oil", "lard"], 2, "tablespoon")

    assert not _read(user, _rows(user, recipe)[0])


def test_nut_16_17_an_edited_line_gets_another_turn(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    session = user.repos.session
    recipe = _recipe(user, "2 tbsp olive oil or ghee")
    row_id = _rows(user, recipe)[0].id

    async def person_edits():
        session.execute(sa.update(RecipeIngredientModel).where(RecipeIngredientModel.id == row_id).values(note="new"))
        session.commit()

    _answer(monkeypatch, user, "choice", ["olive oil", "ghee"], 2, "tablespoon", mutate=person_edits)
    reader = IngredientLineWorker(session)

    assert not asyncio.run(reader.read(row_id))
    assert not reader.asked  # the answer was about the old line


def test_nut_16_17_an_edit_of_the_neighbour_is_not_overwritten(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    recipe = _recipe(user, RecipeIngredient(food=_food(user, "rice"), quantity=1, note="boiled"), "нарезанной")
    rice, remark = _rows(user, recipe)
    rice_id, remark_id, bind = rice.id, remark.id, user.repos.session.get_bind()
    if bind.dialect.name == "sqlite":
        pytest.skip("SQLite does not lock rows")
    _answer(monkeypatch, user, "note")
    fold = IngredientLineWorker._fold

    def edit():
        with Session(bind) as other:
            other.get_one(RecipeIngredientModel, rice_id).note = "steamed"
            other.commit()

    person = Thread(target=edit)

    def fold_while_a_person_edits(worker, recipe, *args):
        assert [line.note for line in recipe.recipe_ingredient][0] == "boiled"  # the worker has read the lines
        person.start()
        person.join(0.5)
        return fold(worker, recipe, *args)

    monkeypatch.setattr(IngredientLineWorker, "_fold", fold_while_a_person_edits)
    asyncio.run(IngredientLineWorker(user.repos.session).read(remark_id))
    person.join(10)

    assert not person.is_alive()
    assert _rows(user, recipe)[0].note == "steamed"  # the person came last


def test_nut_16_17_a_remark_leaves_the_steps_of_another_recipe_alone(unique_user_fn_scoped, monkeypatch):
    user = unique_user_fn_scoped
    session = user.repos.session
    recipe = _recipe(user, RecipeIngredient(food=_food(user, "rice"), quantity=1), "нарезанной")
    other = _recipe(user, "salt")
    reference_id = _rows(user, recipe)[1].reference_id
    assert reference_id is not None
    for owner in (recipe, other):
        step = RecipeInstruction(session=session, text="Mix", recipe_id=owner.id)
        session.add(step)
        session.flush()
        session.add(RecipeIngredientRefLink(session=session, instruction_id=step.id, reference_id=reference_id))
    session.commit()
    _answer(monkeypatch, user, "note")

    assert _read(user, _rows(user, recipe)[1])

    left = session.scalars(
        sa.select(RecipeInstruction.recipe_id)
        .join(RecipeIngredientRefLink, RecipeIngredientRefLink.instruction_id == RecipeInstruction.id)
        .where(RecipeIngredientRefLink.reference_id == reference_id)
    ).all()
    assert left == [other.id]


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
        ("peanut butter or tahini:", ("heading", [])),  # a colon does not make a heading of foods
        ("rice or zorblat:", ("heading", [])),  # only the marks of zorblat tell of its milk
        ("milk or cream", ("choice", ["milk"])),  # a choice has two foods, also when both have the same allergen
        ("rice or zorblat", ("all", ["rice"])),
        ("4 servings", ("all", ["servings"])),
        ("something mysterious", ("unclear", [])),
    ],
)
def test_nut_16_16_an_answer_the_text_does_not_support_changes_nothing(
    unique_user_fn_scoped, monkeypatch, text, answer
):
    user = unique_user_fn_scoped
    zorblat = _checked(str(_food(user, "zorblat").id), milk="contains")
    FoodDietaryService(user.repos.session).upsert_many(user.group_id, [zorblat])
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


def test_nut_16_22_waits_when_the_daily_limit_is_spent(unique_user_fn_scoped, monkeypatch):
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
