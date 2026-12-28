"""Text lines become amounts of shared foods without an AI provider (NUT-16.6, NUT-16.7, NUT-16.8)."""

import asyncio
import runpy
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa

from mealie.db.models.healthlabs import HealthLabsNutritionWork
from mealie.db.models.recipe import IngredientFoodModel, RecipeIngredientModel
from mealie.lang.providers import get_locale_provider
from mealie.schema.healthlabs.dietary import (
    HealthLabsAllergen,
    HealthLabsDiet,
    HealthLabsDietaryStatus,
    HealthLabsFoodDietaryWrite,
)
from mealie.schema.recipe import IngredientFoodSave, IngredientUnitSave, RecipeDraft, RecipeIngredient
from mealie.schema.recipe.recipe_ingredient import IngredientFoodAliasCreate
from mealie.services.healthlabs import nutrition_worker
from mealie.services.healthlabs.food_dietary_service import FoodDietaryService
from mealie.services.healthlabs.ingredient_structure_service import IngredientStructureService
from mealie.services.healthlabs.nutrition_worker import NutritionReconciliationWorker
from tests.utils import TestUser

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
BACKFILL = Path(__file__).parents[3] / "scripts/healthlabs/backfill-ingredient-structure.py"


def _line(user: TestUser, text: str) -> RecipeIngredientModel:
    session = user.repos.session
    recipe = user.repos.recipes.create(
        RecipeDraft(
            user_id=user.user_id,
            group_id=user.group_id,
            household_id=user.household_id,
            name=f"Shared foods {uuid4()}",
        )
    )
    row = RecipeIngredientModel(
        session=session, group_id=user.group_id, recipe_id=recipe.id, position=0, original_text=text
    )
    session.add(row)
    session.commit()
    return row


def _food(user: TestUser, name: str, **kwargs):
    return user.repos.ingredient_foods.create(IngredientFoodSave(group_id=user.group_id, name=name, **kwargs))


def _unit(user: TestUser, name: str, **kwargs):
    return user.repos.ingredient_units.create(IngredientUnitSave(group_id=user.group_id, name=name, **kwargs))


def _mark(
    user: TestUser,
    food,
    *contains: HealthLabsAllergen,
    status: HealthLabsDietaryStatus = HealthLabsDietaryStatus.CONTAINS,
) -> None:
    free = HealthLabsDietaryStatus.DOESNT_CONTAIN
    marks = dict.fromkeys(HealthLabsAllergen, free) | dict.fromkeys(contains, status)
    diets = dict.fromkeys(HealthLabsDiet, free)
    if HealthLabsAllergen.MILK in contains:
        diets[HealthLabsDiet.VEGAN] = status
    FoodDietaryService(user.repos.session).upsert_many(
        user.group_id,
        [HealthLabsFoodDietaryWrite(food_id=food.id, allergens=marks, diets=diets, source="rules")],
    )
    user.repos.session.commit()


def _food_names(user: TestUser) -> list[str]:
    return sorted(
        user.repos.session.scalars(
            sa.select(IngredientFoodModel.name).where(IngredientFoodModel.group_id == user.group_id)
        )
    )


def _service(user: TestUser) -> IngredientStructureService:
    return IngredientStructureService(user.repos.session, user.group_id, get_locale_provider())


def _work(user: TestUser, row: RecipeIngredientModel) -> HealthLabsNutritionWork | None:
    return user.repos.session.scalar(
        sa.select(HealthLabsNutritionWork).where(
            HealthLabsNutritionWork.kind == "ingredient_structure",
            HealthLabsNutritionWork.target_id == str(row.id),
        )
    )


def _run(user: TestUser) -> None:
    for _ in range(4):
        asyncio.run(
            NutritionReconciliationWorker(user.repos.session, group_id=user.group_id, batch_size=60, now=NOW).run()
        )
    user.repos.session.expire_all()


def test_nut_16_6_line_becomes_amount_of_shared_food(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    unit = _unit(user, "tablespoon", plural_name="tablespoons", abbreviation="tbsp")
    food = _food(user, "olive oil")
    row = _line(user, "2 tbsp olive oil")

    _run(user)

    assert (row.quantity, row.unit_id, row.food_id) == (2, unit.id, food.id)
    assert row.original_text == "2 tbsp olive oil"


@pytest.mark.parametrize("stored", [{"name": "egg"}, {"name": "egg", "plural_name": "eggs"}, {"name": "eggs"}])
def test_nut_16_7_line_without_a_unit_links_the_shared_food(unique_user_fn_scoped: TestUser, stored: dict) -> None:
    user = unique_user_fn_scoped
    food = _food(user, **stored)
    row = _line(user, "5 large eggs")

    _run(user)

    assert (row.quantity, row.unit_id, row.food_id) == (5, None, food.id)
    assert (row.original_text, row.note) == ("5 large eggs", "large")
    assert _food_names(user) == [stored["name"]]


def test_nut_16_7_line_without_a_quantity_links_a_known_food(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    row = _line(user, "salt, to taste")

    _run(user)

    assert row.food_id is not None
    assert (row.quantity, row.unit_id, row.note) == (None, None, "to taste")
    assert _food_names(user) == ["salt"]


def test_nut_16_8_missing_food_is_added_once_and_shared(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    lines = [_line(user, text) for text in ("5 large eggs", "1 egg", "2 Eggs, beaten", "3 gorbleflax", "1 Gorbleflax")]

    _run(user)

    assert all(row.food_id is not None for row in lines)
    assert len({row.food_id for row in lines[:3]}) == 1
    assert len({row.food_id for row in lines[3:]}) == 1
    assert _food_names(user) == ["egg", "gorbleflax"]


def test_nut_16_8_alias_is_matched_before_adding_a_food(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    food = _food(user, "aubergine", aliases=[IngredientFoodAliasCreate(name="eggplant")])
    row = _line(user, "2 eggplants")

    _run(user)

    assert row.food_id == food.id
    assert _food_names(user) == ["aubergine"]


def test_nut_16_8_concurrently_added_food_is_reused(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    service = _service(user)
    food = _food(user, "gorbleflax")  # added after the service read the catalogue

    line = RecipeIngredient(original_text="2 gorbleflax", note="")

    assert service.structure(line)
    assert line.food is not None and line.food.id == food.id
    assert _food_names(user) == ["gorbleflax"]


def test_nut_16_8_food_added_in_the_same_moment_is_reused(unique_user_fn_scoped: TestUser, monkeypatch) -> None:
    user = unique_user_fn_scoped
    if user.repos.session.get_bind().dialect.name == "sqlite":
        pytest.skip("SQLite has a single writer")
    service = _service(user)
    food = _food(user, "gorbleflax")
    stored_food = service._stored_food
    calls: list[str] = []

    def not_yet_visible(name: str):
        calls.append(name)
        return stored_food(name) if len(calls) > 1 else None

    monkeypatch.setattr(service, "_stored_food", not_yet_visible)

    line = RecipeIngredient(original_text="2 gorbleflax", note="")

    assert service.structure(line)
    assert line.food is not None and line.food.id == food.id
    assert (service.foods_created, _food_names(user)) == (0, ["gorbleflax"])


@pytest.mark.parametrize(
    "text",
    [
        "Serve with rice",
        "see note",
        "---",
        "changed-1f2e",
        "For the sauce",
        "Preheat the oven to 180C",
        "something mysterious",
        "2 ложки олії",
        "salt and pepper",
        "butter or margarine",
        "1 cup stock or 2 cups broth",
        "4 servings",
        "Serves 4",
        "Makes 12",
        "2 portions",
        "For 4 people",
        "100 g flour",  # the group has no gram: 100 without a unit would be wrong
    ],
)
def test_nut_16_8_doubtful_line_stays_text_for_review(unique_user_fn_scoped: TestUser, text: str) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup", plural_name="cups")
    row = _line(user, text)

    _run(user)

    work = _work(user, row)
    assert work is not None and work.state == "review_required"
    assert (row.food_id, row.unit_id, row.original_text) == (None, None, text)
    assert _food_names(user) == []


def test_nut_16_8_offered_alternative_keeps_the_line_as_text(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup", plural_name="cups")
    _food(user, "oat milk")
    row = _line(user, "1 cup oat milk (or milk)")

    _run(user)

    assert row.food_id is None
    assert _food_names(user) == ["oat milk"]


@pytest.mark.parametrize(
    "text",
    [
        "300 g prawns or mussels",
        "300 ml cashew milk (or use oat milk)",
        "1 egg, beaten with 2 tsp milk",
        "2 tbsp olive oil and butter",
        "2 порции:",
        "7 НЕДЕЛЯ",
    ],
)
def test_nut_16_8_line_with_a_second_food_or_a_heading_stays_text(unique_user_fn_scoped: TestUser, text: str) -> None:
    user = unique_user_fn_scoped
    _unit(user, "gram", abbreviation="g")
    _unit(user, "milliliter", abbreviation="ml")
    _unit(user, "tablespoon", abbreviation="tbsp")
    known = ["butter", "cashew milk", "egg", "milk", "mussels", "olive oil", "prawns"]
    for name in known:
        _food(user, name)
    row = _line(user, text)

    _run(user)

    assert row.food_id is None
    assert _food_names(user) == known


def test_nut_16_8_ambiguous_alias_is_not_guessed(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    names = ["red pepper", "white pepper"]
    for name in names:
        _food(user, name, aliases=[IngredientFoodAliasCreate(name="pepper")])
    row = _line(user, "2 pepper")

    _run(user)

    assert row.food_id is None
    assert _food_names(user) == names


@pytest.mark.parametrize("state", ["failed", "review_required"])
def test_nut_16_7_work_parked_by_the_old_parser_is_read_again(
    unique_user_fn_scoped: TestUser, monkeypatch, state: str
) -> None:
    user = unique_user_fn_scoped
    food = _food(user, "egg", plural_name="eggs")
    row = _line(user, "5 large eggs")
    worker = NutritionReconciliationWorker(user.repos.session, group_id=user.group_id, now=NOW)
    # The fingerprint as it was calculated before the parser version became part of it
    fingerprints = worker.fingerprints
    old_fingerprint = fingerprints._hash(
        row.original_text,
        row.quantity,
        row.note,
        row.title,
        fingerprints.catalogue(user.group_id),
        False,
        fingerprints.provider(user.group_id),
    )
    user.repos.session.add(
        HealthLabsNutritionWork(
            kind="ingredient_structure",
            target_id=str(row.id),
            group_id=user.group_id,
            input_sha256=old_fingerprint,
            state=state,
            attempt_count=3,
            next_attempt_at=NOW,
        )
    )
    user.repos.session.commit()

    worker._discover_ingredients(20)
    user.repos.session.commit()
    work = _work(user, row)
    assert work is not None and (work.state, work.attempt_count) == ("pending", 0)

    _run(user)
    assert row.food_id == food.id


def test_nut_16_8_parser_crash_does_not_break_saving(unique_user_fn_scoped: TestUser, monkeypatch) -> None:
    service = _service(unique_user_fn_scoped)

    def crash(_text: str):
        raise LookupError("tagger data is missing")

    monkeypatch.setattr(service.nlp_parser, "parse_one_sync", crash)

    assert service.structure(RecipeIngredient(original_text="2 gorbleflax")) is False


def test_nut_16_8_rolled_back_food_is_not_reused(unique_user_fn_scoped: TestUser, monkeypatch) -> None:
    """A food rolled back with its failed line must not be linked by the next line."""
    user = unique_user_fn_scoped
    lines = [_line(user, "1 gorbleflax"), _line(user, "2 gorbleflax")]
    original = NutritionReconciliationWorker._apply_ingredient
    failed: list[int] = []

    def fail_once(ingredient, value):
        if not failed:
            failed.append(ingredient.id)
            raise RuntimeError
        original(ingredient, value)

    monkeypatch.setattr(nutrition_worker.NutritionReconciliationWorker, "_apply_ingredient", staticmethod(fail_once))
    _run(user)

    food_id = user.repos.session.scalar(
        sa.select(IngredientFoodModel.id).where(IngredientFoodModel.group_id == user.group_id)
    )
    assert food_id is not None
    assert {row.food_id for row in lines if row.id not in failed} == {food_id}


def test_nut_16_8_backfill_dry_run_adds_nothing(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    backfill = runpy.run_path(str(BACKFILL))["backfill_ingredient_structure"]
    lines = [_line(user, "3 gorbleflax"), _line(user, "1 gorbleflax")]

    dry_run = backfill(user.repos.session, apply=False, batch_size=1)
    assert dry_run["candidates"] >= 2 and dry_run["foods_created"] >= 1 and dry_run["updated"] == 0
    assert _food_names(user) == []

    backfill(user.repos.session, apply=True, batch_size=1)
    user.repos.session.expire_all()
    assert _food_names(user) == ["gorbleflax"]
    assert len({row.food_id for row in lines}) == 1 and lines[0].food_id is not None


@pytest.mark.parametrize(
    ("text", "linked"),
    [
        ("300 g prawns or mussels", False),
        ("300 g prawns and mussels", False),
        ("300 g prawns/mussels", False),
        ("300 g prawns & mussels", False),
        ("300 г креветок или мидий", False),
        ("1/2 kg of the prawns", True),
        ("300 g prawns, peeled", True),
    ],
)
def test_nut_16_8_ai_does_not_hide_a_second_food(unique_user_fn_scoped: TestUser, text: str, linked: bool) -> None:
    user = unique_user_fn_scoped
    gram, prawns = _unit(user, "gram"), _food(user, "prawns")
    line = RecipeIngredient(original_text=text, quantity=None)
    answer = RecipeIngredient(quantity=300, unit=gram, food=prawns, note="")  # the AI says nothing of the mussels

    assert _service(user).apply_provider(line, answer) is linked
    assert (line.food is not None) is linked


def test_nut_16_23_a_line_uses_the_food_list_of_this_moment(unique_user_fn_scoped: TestUser, monkeypatch) -> None:
    """An alias moved to another food while the worker runs: the next line must not get the old food's allergens."""
    user = unique_user_fn_scoped
    _unit(user, "cup")
    drink = _food(user, "oat drink", aliases=[IngredientFoodAliasCreate(name="milk")])
    dairy = _food(user, "whole milk")
    lines = [_line(user, "1 cup milk"), _line(user, "2 cup milk")]
    original = NutritionReconciliationWorker._apply_ingredient
    read: list[int] = []

    def move_alias_after_the_first(ingredient: RecipeIngredientModel, value: RecipeIngredient) -> None:
        original(ingredient, value)
        read.append(ingredient.id)
        if len(read) == 1:
            user.repos.session.commit()
            for food, aliases in ((drink, []), (dairy, [IngredientFoodAliasCreate(name="milk")])):
                user.repos.ingredient_foods.update(
                    food.id, IngredientFoodSave(group_id=user.group_id, name=food.name, aliases=aliases)
                )

    monkeypatch.setattr(
        nutrition_worker.NutritionReconciliationWorker, "_apply_ingredient", staticmethod(move_alias_after_the_first)
    )
    _run(user)

    linked = {row.id: row.food_id for row in lines}
    assert [linked[line_id] for line_id in read] == [drink.id, dairy.id]


def test_nut_16_23_the_food_list_is_read_once_while_it_stays_the_same(
    unique_user_fn_scoped: TestUser, monkeypatch
) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    _food(user, "milk")
    lines = [_line(user, f"{number} cup milk") for number in (1, 2, 3)]
    built: list[object] = []

    class Counted(IngredientStructureService):
        def __init__(self, *args) -> None:
            built.append(args)
            super().__init__(*args)

    monkeypatch.setattr(nutrition_worker, "IngredientStructureService", Counted)
    asyncio.run(NutritionReconciliationWorker(user.repos.session, group_id=user.group_id, batch_size=60, now=NOW).run())
    user.repos.session.expire_all()

    assert all(row.food_id for row in lines)
    assert len(built) == 1


def test_nut_16_8_a_line_given_up_is_counted_for_review(unique_user_fn_scoped: TestUser, monkeypatch) -> None:
    user = unique_user_fn_scoped
    row = _line(user, "1 gorbleflax")

    def crash(*_args) -> None:
        raise RuntimeError

    monkeypatch.setattr(nutrition_worker.NutritionReconciliationWorker, "_apply_ingredient", staticmethod(crash))

    def run():
        report = asyncio.run(NutritionReconciliationWorker(user.repos.session, group_id=user.group_id, now=NOW).run())
        work = _work(user, row)
        assert work is not None
        work.next_attempt_at = NOW
        user.repos.session.commit()
        return report.review_required, report.failed

    assert [run() for _ in range(3)] == [(0, 0), (0, 0), (1, 0)]


def test_nut_16_7_backfill_keeps_an_amount_that_the_text_does_not_repeat(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    food = _food(user, "egg", plural_name="eggs")
    row = _line(user, "eggs, beaten")
    row.quantity = 2
    user.repos.session.commit()

    runpy.run_path(str(BACKFILL))["backfill_ingredient_structure"](user.repos.session, apply=True)
    user.repos.session.expire_all()

    assert (row.quantity, row.food_id) == (2, food.id)


@pytest.mark.parametrize(
    "text",
    [
        "1 cup oats, plus butter for greasing",
        "1 egg, beaten in milk",
        "1 cup rice, cooked in chicken stock",
        "1 cup oats, plus pesto",
    ],
)
def test_nut_16_18_line_that_names_another_allergen_stays_text(unique_user_fn_scoped: TestUser, text: str) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    foods = {name: _food(user, name) for name in ("egg", "oats", "pesto", "rice")}
    _mark(user, foods["oats"])
    _mark(user, foods["pesto"], HealthLabsAllergen.MILK)  # only its marks tell, the name does not
    row = _line(user, text)

    _run(user)

    work = _work(user, row)
    assert row.food_id is None and work is not None and work.state == "review_required"
    assert _food_names(user) == sorted(foods)


def test_nut_16_18_line_that_names_another_allergen_adds_no_food(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    row = _line(user, "2 carrots, fried in butter")

    _run(user)

    assert row.food_id is None and _food_names(user) == []


@pytest.mark.parametrize(
    ("text", "food"),
    [
        ("1 cup oats, chopped", "oats"),
        ("1 cup butter, at room temperature", "butter"),
        ("1 cup butter, melted, for serving", "butter"),
        ("1 cup oats, plus extra for serving", "oats"),
        ("1 cup oats, plus salt", "oats"),  # a second food without an allergen hides nothing
        ("1 cup oats, for the yoghurt", "oats"),  # what the food is used for is not in the line
        ("1 cup pesto (contains milk)", "pesto"),
        ("1 cup борошна", "flour"),
    ],
)
def test_nut_16_18_plain_notes_still_settle(unique_user_fn_scoped: TestUser, text: str, food: str) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    foods = {name: _food(user, name) for name in ("butter", "oats", "pesto", "salt")}
    foods["flour"] = _food(user, "flour", aliases=[IngredientFoodAliasCreate(name="борошна")])
    _mark(user, foods["salt"])
    _mark(user, foods["pesto"], HealthLabsAllergen.MILK)
    row = _line(user, text)

    _run(user)

    assert row.food_id == foods[food].id


@pytest.mark.parametrize(
    ("text", "linked"), [("1 egg, beaten in milk", False), ("1 egg and pesto", False), ("1 egg, beaten", True)]
)
def test_nut_16_18_a_choice_of_the_curator_does_not_hide_an_allergen(
    unique_user_fn_scoped: TestUser, text: str, linked: bool
) -> None:
    user = unique_user_fn_scoped
    egg, piece = _food(user, "egg"), _unit(user, "piece")
    _mark(user, _food(user, "pesto"), HealthLabsAllergen.MILK)
    row = _line(user, text)

    selected = _service(user).apply_selected(row, quantity=1, food_id=egg.id, unit_id=piece.id, expected_input=text)
    user.repos.session.commit()

    assert selected is linked
    assert (row.food_id is not None) is linked


def test_nut_16_18_a_possible_allergen_of_the_other_food_counts(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    oats, pesto = _food(user, "oats"), _food(user, "pesto")
    _mark(user, oats)
    _mark(user, pesto, HealthLabsAllergen.MILK, status=HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT)
    held = RecipeIngredient(original_text="1 cup oats, plus pesto", quantity=None)
    assert not _service(user).structure(held)

    _mark(user, pesto)
    assert _service(user).structure(held)
    assert held.food is not None and held.food.id == oats.id


def test_nut_16_18_two_foods_of_one_name_hold_the_line(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    for name in ("oats", "green sauce", "red sauce"):
        aliases = [IngredientFoodAliasCreate(name="pesto")] if name != "oats" else []
        _mark(user, _food(user, name, aliases=aliases))

    assert not _service(user).structure(RecipeIngredient(original_text="1 cup oats, plus pesto", quantity=None))


@pytest.mark.parametrize("text", ["1 cup oats", "2 oats", "oats"])  # by exact names, by the parser, the whole line
@pytest.mark.parametrize("note", ["plus pesto", "with butter", "rinsed"])
def test_nut_16_18_the_note_of_a_person_is_read_too(unique_user_fn_scoped: TestUser, text: str, note: str) -> None:
    user = unique_user_fn_scoped
    cup, oats, pesto = _unit(user, "cup"), _food(user, "oats"), _food(user, "pesto")
    _mark(user, oats)
    _mark(user, pesto, HealthLabsAllergen.MILK)
    row = _line(user, text)
    row.note = note
    user.repos.session.commit()
    line = RecipeIngredient(original_text=text, note=note, quantity=None)

    assert _service(user).structure(line) is (note == "rinsed")
    selected = _service(user).apply_selected(row, quantity=1, food_id=oats.id, unit_id=cup.id, expected_input=text)
    user.repos.session.commit()
    assert selected is (note == "rinsed")


def test_nut_16_18_a_word_of_an_alias_may_be_another_food(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    mix = _food(user, "plain mix", aliases=[IngredientFoodAliasCreate(name="quark mix")])
    _mark(user, mix)
    _mark(user, _food(user, "quark"), HealthLabsAllergen.MILK)

    assert not _service(user).structure(RecipeIngredient(original_text="1 cup plain mix, quark", quantity=None))


def test_nut_16_18_the_longest_name_is_the_other_food(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    _unit(user, "cup")
    _mark(user, _food(user, "rice"))
    _mark(user, _food(user, "quark"), HealthLabsAllergen.MILK)
    _mark(user, _food(user, "quark fruit"))  # a plant

    assert _service(user).structure(RecipeIngredient(original_text="1 cup rice, plus quark fruit", quantity=None))
