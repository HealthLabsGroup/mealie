"""Allergens and diets belong to the food and count in every recipe (NUT-16.1, 16.3, 16.4, 16.5)."""

from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import ValidationError

from mealie.db.models.healthlabs import HealthLabsFoodDietary
from mealie.db.models.recipe import IngredientFoodModel
from mealie.db.models.users import User
from mealie.repos.repository_factory import AllRepositories
from mealie.schema.healthlabs.dietary import (
    HealthLabsAllergen,
    HealthLabsDiet,
    HealthLabsDietary,
    HealthLabsDietaryStatus,
    HealthLabsFoodDietaryOut,
    HealthLabsFoodDietaryWrite,
)
from mealie.schema.recipe import SaveIngredientFood
from mealie.services.healthlabs.food_dietary_service import FoodDietaryService
from tests.utils import TestUser

ALLERGENS = {
    "gluten",
    "milk",
    "eggs",
    "fish",
    "crustaceans",
    "molluscs",
    "peanuts",
    "tree_nuts",
    "soy",
    "sesame",
    "celery",
    "mustard",
    "lupin",
    "sulphites",
}
DIETS = {"vegetarian", "vegan", "pescatarian"}
CONTAINS = HealthLabsDietaryStatus.CONTAINS
FREE = HealthLabsDietaryStatus.DOESNT_CONTAIN


def _checked(food_id: str, **overrides) -> HealthLabsFoodDietaryWrite:
    return HealthLabsFoodDietaryWrite(
        food_id=food_id,
        allergens={**dict.fromkeys(HealthLabsAllergen, FREE), **overrides},
        diets=dict.fromkeys(HealthLabsDiet, FREE),
        source="rules",
    )


def _create(api_client: TestClient, headers: dict, ingredients: list[dict]) -> dict:
    response = api_client.post(
        "/api/healthlabs/v1/recipes",
        json={"name": f"Dietary {uuid4()}", "servings": 1, "ingredients": ingredients},
        headers={**headers, "Idempotency-Key": f"create-{uuid4()}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _read(api_client: TestClient, headers: dict, recipe: dict) -> dict:
    response = api_client.get(f"/api/healthlabs/v1/recipes/{recipe['id']}", headers=headers)
    assert response.status_code == 200
    return response.json()


def _group_id(database: AllRepositories, identity: dict) -> UUID:
    user = database.session.get(User, identity["userId"])
    assert user is not None
    return user.group_id


def test_nut_16_1_unchecked_never_reads_as_free(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    recipe = _create(
        api_client,
        headers,
        [{"quantity": 1, "food": {"name": "tahini"}}, {"quantity": 1, "food": {"name": "rice"}}, {"note": "see note"}],
    )
    tahini = recipe["ingredients"][0]["food"]["id"]
    session = unfiltered_database.session
    FoodDietaryService(session).upsert_many(
        _group_id(unfiltered_database, identity),
        [HealthLabsFoodDietaryWrite(food_id=tahini, allergens={"sesame": "contains"}, diets={}, source="rules")],
    )
    session.commit()

    result = _read(api_client, headers, recipe)
    partial, unchecked, text = result["ingredients"]

    assert set(partial["dietary"]["allergens"]) == ALLERGENS
    assert set(partial["dietary"]["diets"]) == DIETS
    assert partial["dietary"]["allergens"]["sesame"] == "contains"
    assert partial["dietary"]["allergens"]["milk"] == "couldnt_check"
    assert partial["dietary"]["diets"]["vegan"] == "couldnt_check"
    assert (partial["dietary"]["source"], partial["food"]["dietary"]) == ("rules", partial["dietary"])
    assert partial["dietary"]["checkedAt"]
    assert unchecked["dietary"] is None and unchecked["food"]["dietary"] is None
    assert text["dietary"] is None
    assert "doesnt_contain" not in {*result["dietary"]["allergens"].values(), *result["dietary"]["diets"].values()}


def test_nut_16_3_food_counts_in_every_recipe_without_a_nutrient_match(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    recipes = [_create(api_client, headers, [{"quantity": n, "food": {"name": "tahini"}}]) for n in (1, 2)]
    food_id = recipes[0]["ingredients"][0]["food"]["id"]
    session = unfiltered_database.session
    FoodDietaryService(session).upsert_many(
        _group_id(unfiltered_database, identity), [_checked(food_id, sesame=CONTAINS)]
    )
    session.commit()

    for recipe in recipes:
        result = _read(api_client, headers, recipe)
        assert result["dietary"]["allergens"]["sesame"] == "contains"
        assert result["dietary"]["allergens"]["milk"] == "doesnt_contain"
        assert result["ingredients"][0]["nutrition"]["foodMatch"] is None

    listed = api_client.get("/api/healthlabs/v1/recipes", params={"q": "Dietary"}, headers=headers).json()["items"]
    marks = {item["id"]: item["dietary"]["allergens"]["sesame"] for item in listed}
    assert [marks[recipe["id"]] for recipe in recipes] == ["contains", "contains"]
    food = api_client.get(f"/api/healthlabs/v1/nutrition/foods/{food_id}", headers=headers).json()
    foods = api_client.get("/api/healthlabs/v1/nutrition/foods", headers=headers).json()["items"]
    assert food["dietary"]["allergens"]["sesame"] == "contains"
    assert [item["dietary"] for item in foods] == [food["dietary"]]


def test_nut_16_12_a_choice_counts_every_food_in_it(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    recipe = _create(api_client, headers, [{"quantity": 2, "food": {"name": "olive oil or ghee"}}])
    session = unfiltered_database.session
    FoodDietaryService(session).upsert_many(
        _group_id(unfiltered_database, identity),
        [_checked(recipe["ingredients"][0]["food"]["id"], milk=HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT)],
    )
    session.commit()

    allergens = _read(api_client, headers, recipe)["dietary"]["allergens"]

    assert (allergens["milk"], allergens["eggs"]) == ("depends_on_product", "doesnt_contain")


def test_nut_16_19_recipe_is_not_free_of_an_allergen_that_a_line_names(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    """Also for a line that was linked before, or by a person."""
    identity, headers = healthlabs_provision()
    lines = [
        {"quantity": 1, "food": {"name": "oats"}, "originalText": "1 cup oats, plus butter for greasing"},
        {"quantity": 1, "food": {"name": "lime"}, "note": "juiced, for the mayo"},
    ]
    recipe = _create(api_client, headers, lines)
    group_id = _group_id(unfiltered_database, identity)
    for line in recipe["ingredients"]:
        _mark(unfiltered_database, group_id, UUID(line["food"]["id"]))

    result = _read(api_client, headers, recipe)

    unknown = {key for key, status in result["dietary"]["allergens"].items() if status == "couldnt_check"}
    # not gluten: oats are the food of the line, and its own marks count
    assert unknown == {"milk", "eggs"}
    assert result["dietary"]["diets"] == {
        "vegetarian": "doesnt_contain",
        "vegan": "couldnt_check",
        "pescatarian": "doesnt_contain",
    }
    assert result["ingredients"][0]["dietary"]["allergens"]["milk"] == "doesnt_contain"


def test_nut_16_19_another_line_with_the_allergen_answers_for_the_recipe(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    lines = [
        {"quantity": 1, "food": {"name": "lime"}, "originalText": "1 lime, for the yoghurt"},
        {"quantity": 1, "food": {"name": "yoghurt"}, "originalText": "1 pot yoghurt"},
    ]
    recipe = _create(api_client, headers, lines)
    group_id = _group_id(unfiltered_database, identity)
    lime, yoghurt = (UUID(line["food"]["id"]) for line in recipe["ingredients"])
    _mark(unfiltered_database, group_id, lime)
    _mark(unfiltered_database, group_id, yoghurt, milk=CONTAINS)

    allergens = _read(api_client, headers, recipe)["dietary"]["allergens"]

    assert allergens["milk"] == "contains"
    assert set(allergens.values()) == {"contains", "doesnt_contain"}


def _linked(api_client, headers, database, identity, text: str) -> tuple[dict, UUID]:
    """A recipe with one line that is linked to rice, which is free of everything."""
    recipe = _create(api_client, headers, [{"quantity": 1, "food": {"name": "rice"}, "originalText": text}])
    group_id = _group_id(database, identity)
    _mark(database, group_id, UUID(recipe["ingredients"][0]["food"]["id"]))
    return recipe, group_id


@pytest.mark.parametrize(
    ("status", "unknown"),
    [(CONTAINS, ["milk"]), (HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT, [])],  # only new lines are held for "possible"
)
def test_nut_16_19_the_marks_of_another_food_in_a_linked_line_count(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories, status, unknown
) -> None:
    identity, headers = healthlabs_provision()
    recipe, group_id = _linked(api_client, headers, unfiltered_database, identity, "1 cup rice, plus zorblat")
    foods = AllRepositories(unfiltered_database.session, group_id=group_id, household_id=None).ingredient_foods
    assert _read(api_client, headers, recipe)["dietary"]["allergens"]["milk"] == "doesnt_contain"

    zorblat = foods.create(SaveIngredientFood(group_id=group_id, name="Zorblat"))
    _mark(unfiltered_database, group_id, zorblat.id, milk=status)

    allergens = _read(api_client, headers, recipe)["dietary"]["allergens"]
    assert [key for key, value in allergens.items() if value == "couldnt_check"] == unknown

    _mark(unfiltered_database, group_id, zorblat.id)  # new marks count at once
    assert _read(api_client, headers, recipe)["dietary"]["allergens"]["milk"] == "doesnt_contain"


def test_nut_16_19_a_food_of_another_group_says_nothing(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories, unique_user: TestUser
) -> None:
    identity, headers = healthlabs_provision()
    recipe, _ = _linked(api_client, headers, unfiltered_database, identity, "1 cup rice, plus qworblat")
    other = unique_user.repos.ingredient_foods.create(
        SaveIngredientFood(group_id=unique_user.group_id, name="qworblat")
    )
    _mark(unfiltered_database, UUID(str(unique_user.group_id)), other.id, milk=CONTAINS)

    assert _read(api_client, headers, recipe)["dietary"]["allergens"]["milk"] == "doesnt_contain"


def test_nut_16_19_a_possible_allergen_stays_possible() -> None:
    marks = dict.fromkeys(HealthLabsAllergen, FREE)
    diets = dict.fromkeys(HealthLabsDiet, FREE)
    possible = HealthLabsDietary(
        allergens={
            **marks,
            HealthLabsAllergen.MILK: HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT,
            HealthLabsAllergen.EGGS: CONTAINS,
        },
        diets=diets,
    )

    combined = FoodDietaryService.combine([possible], {HealthLabsAllergen.MILK, HealthLabsAllergen.EGGS})

    assert combined.allergens[HealthLabsAllergen.MILK] == "depends_on_product"
    assert combined.allergens[HealthLabsAllergen.EGGS] == "contains"


def test_nut_16_13_a_heading_over_a_line_is_not_an_ingredient(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    recipe = _create(api_client, headers, [{"title": "for 2 servings:", "quantity": 1, "food": {"name": "rice"}}])
    session = unfiltered_database.session
    FoodDietaryService(session).upsert_many(
        _group_id(unfiltered_database, identity), [_checked(recipe["ingredients"][0]["food"]["id"])]
    )
    session.commit()

    result = _read(api_client, headers, recipe)

    assert [line["title"] for line in result["ingredients"]] == ["for 2 servings:"]
    assert set(result["dietary"]["allergens"].values()) == {"doesnt_contain"}


def test_nut_16_4_adding_an_unchecked_food_makes_the_recipe_unknown(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    group_id = _group_id(unfiltered_database, identity)
    session = unfiltered_database.session
    recipe = _create(api_client, headers, [{"title": "Base", "quantity": 1, "food": {"name": "rice"}}])
    FoodDietaryService(session).upsert_many(group_id, [_checked(recipe["ingredients"][0]["food"]["id"])])
    session.commit()
    checked = _read(api_client, headers, recipe)
    assert set(checked["dietary"]["allergens"].values()) == {"doesnt_contain"}

    changed = api_client.put(
        f"/api/healthlabs/v1/recipes/{recipe['id']}",
        json={
            "name": recipe["name"],
            "ingredients": [
                {"quantity": 1, "food": {"id": recipe["ingredients"][0]["food"]["id"], "name": "rice"}},
                {"quantity": 1, "food": {"name": "new food"}},
            ],
        },
        headers={**headers, "Idempotency-Key": f"update-{uuid4()}"},
    ).json()
    assert set(changed["dietary"]["allergens"].values()) == {"couldnt_check"}
    assert set(changed["dietary"]["diets"].values()) == {"couldnt_check"}

    FoodDietaryService(session).upsert_many(
        group_id,
        [_checked(changed["ingredients"][1]["food"]["id"], milk=HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT)],
    )
    session.commit()
    result = _read(api_client, headers, recipe)["dietary"]["allergens"]
    assert (result["milk"], result["eggs"]) == ("depends_on_product", "doesnt_contain")


def test_nut_16_4_recipe_without_ingredients_is_unknown(api_client: TestClient, healthlabs_provision: Callable) -> None:
    _, headers = healthlabs_provision()
    recipe = _create(api_client, headers, [])
    assert set(recipe["dietary"]["allergens"].values()) == {"couldnt_check"}


def test_nut_16_3_bulk_upsert_replaces_rows_and_stays_in_its_group(
    api_client: TestClient, healthlabs_provision: Callable, unfiltered_database: AllRepositories
) -> None:
    identity, headers = healthlabs_provision()
    other_identity, _ = healthlabs_provision()
    group_id = _group_id(unfiltered_database, identity)
    session = unfiltered_database.session
    recipe = _create(api_client, headers, [{"food": {"name": name}} for name in ("tahini", "rice")])
    first, second = (item["food"]["id"] for item in recipe["ingredients"])
    service = FoodDietaryService(session)

    assert service.upsert_many(group_id, [_checked(first)]) == 1
    session.commit()
    assert service.upsert_many(group_id, [_checked(first, sesame=CONTAINS), _checked(second)]) == 2
    session.commit()
    session.expire_all()
    rows = session.scalars(
        sa.select(HealthLabsFoodDietary).where(HealthLabsFoodDietary.ingredient_food_id == UUID(first))
    ).all()
    assert [row.allergens["sesame"] for row in rows] == ["contains"]

    other_group = _group_id(unfiltered_database, other_identity)
    if other_group != group_id:
        with pytest.raises(LookupError):
            service.upsert_many(other_group, [_checked(first)])
    with pytest.raises(LookupError):
        service.upsert_many(group_id, [_checked(str(uuid4()))])


@pytest.mark.parametrize(
    "values",
    [
        {"allergens": {"kiwi": "contains"}},
        {"allergens": {"milk": "no"}},
        {"diets": {"keto": "contains"}},
        {"source": " "},
    ],
)
def test_nut_16_1_unsupported_marks_are_rejected(values: dict) -> None:
    with pytest.raises(ValidationError):
        HealthLabsFoodDietaryWrite(**{"food_id": uuid4(), "allergens": {}, "diets": {}, "source": "rules", **values})


def _mark(database: AllRepositories, group_id: UUID, food_id: UUID, source: str = "rules", **overrides) -> None:
    item = _checked(str(food_id), **overrides).model_copy(update={"source": source})
    FoodDietaryService(database.session).upsert_many(group_id, [item])
    database.session.commit()


def _marks_of(database: AllRepositories, food_id: UUID) -> HealthLabsFoodDietaryOut | None:
    database.session.expire_all()
    return FoodDietaryService(database.session).get_many([food_id]).get(food_id)


@pytest.mark.parametrize("source", ["ai:test/model-v1", "person"])
def test_nut_16_20_a_renamed_food_is_unchecked(
    api_client: TestClient, unique_user_fn_scoped: TestUser, source: str
) -> None:
    """The marks belong to the old name, whoever gave them: "oat milk" has no milk, "milk" has."""
    user = unique_user_fn_scoped
    food = user.repos.ingredient_foods.create(SaveIngredientFood(group_id=user.group_id, name="oat milk"))
    _mark(user.repos, user.group_id, food.id, source)

    def save(name: str, description: str) -> None:
        response = api_client.put(
            f"/api/foods/{food.id}",
            json={"id": str(food.id), "name": name, "description": description},
            headers=user.token,
        )
        assert response.status_code == 200, response.text

    save("oat milk", "a drink")
    save("Oat Milk ", "a drink")  # the same food, written another way
    assert _marks_of(user.repos, food.id) is not None

    save("milk", "a drink")
    assert _marks_of(user.repos, food.id) is None


def test_nut_16_20_every_way_to_rename_a_food_drops_its_marks(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    repo, session = user.repos.ingredient_foods, user.repos.session
    food = repo.create(SaveIngredientFood(group_id=user.group_id, name="oat milk"))

    def rename_in_place(name: str) -> None:
        model = session.get(IngredientFoodModel, food.id)
        assert model is not None
        model.name = name
        session.commit()

    ways: list[Callable[[str], object]] = [
        lambda name: repo.patch(food.id, {"group_id": user.group_id, "name": name}),
        lambda name: repo.update_many([{"id": food.id, "group_id": user.group_id, "name": name}]),
        rename_in_place,
    ]
    for number, rename in enumerate(ways):
        _mark(user.repos, user.group_id, food.id)
        rename(f"milk {number}")
        assert _marks_of(user.repos, food.id) is None, number


def test_nut_16_20_a_rename_that_fails_keeps_the_marks(unique_user_fn_scoped: TestUser) -> None:
    user = unique_user_fn_scoped
    food = user.repos.ingredient_foods.create(SaveIngredientFood(group_id=user.group_id, name="oat milk"))
    _mark(user.repos, user.group_id, food.id)
    model = user.repos.session.get(IngredientFoodModel, food.id)
    assert model is not None
    model.name = "milk"
    user.repos.session.flush()
    user.repos.session.rollback()

    assert _marks_of(user.repos, food.id) is not None


def test_nut_16_21_a_merge_keeps_the_more_careful_mark(unique_user_fn_scoped: TestUser) -> None:
    """The recipes of the merged food move over, so what it contained must not become "doesn't contain"."""
    user = unique_user_fn_scoped
    possible, unknown = HealthLabsDietaryStatus.DEPENDS_ON_PRODUCT, HealthLabsDietaryStatus.COULDNT_CHECK
    source, target = (
        user.repos.ingredient_foods.create(SaveIngredientFood(group_id=user.group_id, name=name))
        for name in ("creamy spread", "spread")
    )
    _mark(user.repos, user.group_id, source.id, milk=CONTAINS, soy=possible, eggs=unknown, fish=CONTAINS)
    _mark(user.repos, user.group_id, target.id, "person", fish=CONTAINS, mustard=CONTAINS)

    user.repos.ingredient_foods.merge(source.id, target.id)

    marks = _marks_of(user.repos, target.id)
    assert marks is not None
    assert {key.value: status for key, status in marks.allergens.items() if status is not FREE} == {
        "milk": possible,
        "soy": possible,
        "fish": CONTAINS,
        "mustard": CONTAINS,
    }
    assert marks.source == "person"


@pytest.mark.parametrize("marked", ["source", "target"])
def test_nut_16_21_a_merge_with_an_unchecked_food_adds_no_marks(unique_user_fn_scoped: TestUser, marked: str) -> None:
    user = unique_user_fn_scoped
    foods = {
        name: user.repos.ingredient_foods.create(SaveIngredientFood(group_id=user.group_id, name=name))
        for name in ("source", "target")
    }
    _mark(user.repos, user.group_id, foods[marked].id, milk=CONTAINS)

    user.repos.ingredient_foods.merge(foods["source"].id, foods["target"].id)

    marks = _marks_of(user.repos, foods["target"].id)
    assert (marks is not None) is (marked == "target")
