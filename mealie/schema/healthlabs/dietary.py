from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import UUID4, Field, StringConstraints

from mealie.schema._mealie import MealieModel


class HealthLabsAllergen(StrEnum):
    GLUTEN = "gluten"
    MILK = "milk"
    EGGS = "eggs"
    FISH = "fish"
    CRUSTACEANS = "crustaceans"
    MOLLUSCS = "molluscs"
    PEANUTS = "peanuts"
    TREE_NUTS = "tree_nuts"
    SOY = "soy"
    SESAME = "sesame"
    CELERY = "celery"
    MUSTARD = "mustard"
    LUPIN = "lupin"
    SULPHITES = "sulphites"


class HealthLabsDiet(StrEnum):
    VEGETARIAN = "vegetarian"
    VEGAN = "vegan"
    PESCATARIAN = "pescatarian"


class HealthLabsDietaryStatus(StrEnum):
    """For a diet, `contains` means the food contains something the diet leaves out."""

    CONTAINS = "contains"
    DOESNT_CONTAIN = "doesnt_contain"
    DEPENDS_ON_PRODUCT = "depends_on_product"
    COULDNT_CHECK = "couldnt_check"


class HealthLabsDietary(MealieModel):
    """Always holds every key; one that nobody checked is `couldnt_check`."""

    allergens: dict[HealthLabsAllergen, HealthLabsDietaryStatus]
    diets: dict[HealthLabsDiet, HealthLabsDietaryStatus]


class HealthLabsFoodDietaryOut(HealthLabsDietary):
    source: str
    checked_at: datetime


class HealthLabsFoodDietaryWrite(MealieModel):
    food_id: UUID4
    allergens: dict[HealthLabsAllergen, HealthLabsDietaryStatus]
    diets: dict[HealthLabsDiet, HealthLabsDietaryStatus]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    checked_at: datetime | None = Field(default=None, description="Defaults to the time of the write")
