"""Names under which one food or unit may already be stored."""

import json
from functools import lru_cache
from typing import Any

from mealie.db.models.recipe import IngredientFoodModel
from mealie.repos.seed.resources import foods


def number_variants(key: str) -> set[str]:
    """Possible singular and plural spellings of a normalized name.

    For looking up stored names only. Some variants are not words ("molasse"), so never store one.
    """
    variants = {f"{key}s", f"{key}es"}
    if key.endswith("y"):
        variants.add(f"{key[:-1]}ies")
    if key.endswith("ies"):
        variants.add(f"{key[:-3]}y")
    if key.endswith("ves"):
        variants |= {f"{key[:-3]}f", f"{key[:-3]}fe"}
    if key.endswith("f"):
        variants.add(f"{key[:-1]}ves")
    if key.endswith("fe"):
        variants.add(f"{key[:-2]}ves")
    if key.endswith("es"):
        variants.add(key[:-2])
    if key.endswith("s") and not key.endswith("ss"):
        variants.add(key[:-1])
    return variants


@lru_cache(maxsize=1)
def known_foods() -> dict[str, tuple[str, str | None]]:
    """Mealie's own English food list, as (name, plural name) by normalized name and plural."""
    result: dict[str, tuple[str, str | None]] = {}
    for label in json.loads(foods.en_US.read_text(encoding="utf-8")).values():
        for food in label["foods"].values():
            entry = (food["name"], food["plural_name"] or None)
            for name in entry:
                if name:
                    result.setdefault(IngredientFoodModel.normalize(name), entry)
    return result


def food_names(food: Any) -> list[str]:
    """Every name that a food is stored under."""
    names = (food.name, food.plural_name, *(alias.name for alias in food.aliases or []))
    return [name for name in names if name]
