import re
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from typing import Any, NamedTuple
from uuid import UUID

import sqlalchemy as sa
from pydantic import UUID4
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mealie.core.root_logger import get_logger
from mealie.db.models.recipe import (
    IngredientFoodModel,
    IngredientUnitModel,
    RecipeIngredientModel,
    RecipeModel,
)
from mealie.lang.providers import Translator
from mealie.schema.recipe import IngredientFoodCreate, IngredientFoodOut, IngredientUnitCreate, IngredientUnitOut
from mealie.schema.recipe.recipe_ingredient import RecipeIngredient
from mealie.schema.response.pagination import PaginationQuery
from mealie.services.healthlabs.food_dietary_rules import marks_of, named_beside
from mealie.services.healthlabs.food_dietary_service import FoodDietaryService, possible_marks
from mealie.services.healthlabs.food_names import (
    USED_FOR,
    food_names,
    foods_in,
    known_foods,
    number_variants,
    remark_of,
)
from mealie.services.parser_services.ingredient_parser import BruteForceParser, NLPParser

logger = get_logger(__name__)

MIN_CONFIDENCE = 0.8
# The parser is often sure about text that is no food at all ("Serve with rice" scores 1.0),
# so a food that nobody has listed yet needs more evidence than one that is already known.
MIN_NEW_FOOD_CONFIDENCE = 0.95
# The parser reads English only: in other languages it takes headings for foods.
NEW_FOOD_NAME = re.compile(r"[a-zà-öø-ÿ]+(?:[ '’-][a-zà-öø-ÿ]+){0,4}")
# "4 servings", "Makes 12", "For 4 people": the parser takes the word next to the number for a food
SERVINGS = re.compile(r"serv(?:es?|ings?)|makes|portions?|people|persons?|yields?", re.IGNORECASE)
# "1 cup stock or 2 cups broth": the parsers put the other food into the note
OTHER_FOOD_NOTE = re.compile(r"(?:or|and)\b", re.IGNORECASE)
# A line that offers a choice or adds something names more than one food. Linking the first one
# would hide the allergens of the other, so the line stays text.
SECOND_FOOD = re.compile(r"\b(?:or|with|или|либо|або|чи)\b", re.IGNORECASE)

# The provider may drop the second food without a word, so what the line itself says decides.
ANOTHER_FOOD = re.compile(r"\b(?:and|plus|и|та|й|плюс)\b|[&+]|[^\W\d]\s*/\s*[^\W\d]", re.IGNORECASE)


class _NamedFood(NamedTuple):
    food: IngredientFoodOut | None  # None: several foods have the name


class _ExactDataMatcher:
    def __init__(self, parser: BruteForceParser) -> None:
        query = PaginationQuery(page=1, per_page=-1)
        units = parser.repos.ingredient_units.page_all(query).items
        self.units_by_id = {unit.id: unit for unit in units}
        self.foods = self._unique_map(
            parser.repos.ingredient_foods.page_all(query).items,
            food_names,
            IngredientFoodModel.normalize,
        )
        self.units = self._unique_map(
            units,
            lambda item: (
                item.name,
                item.plural_name,
                item.abbreviation,
                item.plural_abbreviation,
                *(alias.name for alias in item.aliases or []),
            ),
            IngredientUnitModel.normalize,
        )

    @property
    def foods_by_alias(self) -> dict[str, Any | None]:
        return self.foods

    @property
    def units_by_alias(self) -> dict[str, Any | None]:
        return self.units

    @staticmethod
    def _unique_map(
        items: Iterable[Any], names: Callable[[Any], Iterable[str | None]], normalize: Callable[[str], str]
    ) -> dict[str, Any | None]:
        result: dict[str, Any | None] = {}
        for item in items:
            for name in names(item):
                if not name:
                    continue
                key = normalize(name)
                current = result.get(key)
                if key not in result:
                    result[key] = item
                elif current is not None and current.id != item.id:
                    result[key] = None
        return result

    def find_food_match(self, food: IngredientFoodOut | IngredientFoodCreate | str) -> IngredientFoodOut | None:
        if isinstance(food, IngredientFoodOut):
            return food
        name = food if isinstance(food, str) else food.name
        return self.foods.get(IngredientFoodModel.normalize(name))

    def find_unit_match(self, unit: IngredientUnitOut | IngredientUnitCreate | str) -> IngredientUnitOut | None:
        if isinstance(unit, IngredientUnitOut):
            return unit
        name = unit if isinstance(unit, str) else unit.name
        return self.units.get(IngredientUnitModel.normalize(name))

    def lookup_food(self, name: str) -> tuple[bool, IngredientFoodOut | None]:
        return self._lookup(self.foods, IngredientFoodModel.normalize(name))

    def lookup_unit(self, name: str) -> IngredientUnitOut | None:
        key = IngredientUnitModel.normalize(name)
        # the parser spells metric units the American way
        return self._lookup(self.units, key)[1] or self._lookup(self.units, key.replace("liter", "litre"))[1]

    @staticmethod
    def _lookup(items: dict[str, Any | None], key: str) -> tuple[bool, Any | None]:
        """Whether the name is taken, and by which item; a name shared by several items has no answer."""
        if key in items:
            return True, items[key]
        found = [items[variant] for variant in number_variants(key) if variant in items]
        ids = {item.id if item is not None else None for item in found}
        return bool(found), found[0] if len(ids) == 1 else None

    def add_food(self, food: IngredientFoodOut) -> None:
        for name in (food.name, food.plural_name):
            if name:
                self.foods.setdefault(IngredientFoodModel.normalize(name), food)


class IngredientStructureService:
    def __init__(self, session: Session, group_id: UUID4, translator: Translator) -> None:
        self.session = session
        self.group_id = group_id
        self.parser = BruteForceParser(group_id, session, translator)
        self.matcher = _ExactDataMatcher(self.parser)
        self.parser.data_matcher = self.matcher  # type: ignore[assignment]
        self.nlp_parser = NLPParser(group_id, session, translator)
        self.nlp_parser.data_matcher = self.matcher  # type: ignore[assignment]
        self.foods_created = 0

    @staticmethod
    def is_candidate(ingredient: RecipeIngredient) -> bool:
        has_source = bool((ingredient.original_text or "").strip() or (ingredient.note or "").strip())
        has_structure = bool(
            ingredient.food
            or ingredient.unit
            or ingredient.referenced_recipe
            or ingredient.title
            or ingredient.substitutions
            or ingredient.quantity not in (None, 0)
        )
        return has_source and not has_structure

    def structure(self, ingredient: RecipeIngredient) -> bool:
        if not self.is_candidate(ingredient):
            return False

        original_text = (ingredient.original_text or "").strip()
        source = original_text or (ingredient.note or "").strip()
        if not source:
            return False
        if SECOND_FOOD.search(source) and self.matcher.find_food_match(source) is None:
            return False

        try:
            parsed = self.parser.parse_one_sync(source).ingredient
        except IndexError, TypeError, ValueError:
            parsed = None

        if parsed is not None and OTHER_FOOD_NOTE.match((parsed.note or "").strip()):
            return False
        if parsed is not None and self.apply_exact(ingredient, parsed):
            return True
        return self._apply_nlp(ingredient, source)

    def hides_an_allergen(
        self,
        source: str,
        notes: Iterable[str],
        food: IngredientFoodOut | IngredientFoodCreate | IngredientFoodModel,
        *,
        parts: Iterable[str] = (),
    ) -> bool:
        """Whether the line names something else that has or may have an allergen or meat that this food does not have.

        "1 egg, beaten in milk" linked to egg alone would look free of milk, so the line stays text.
        `notes` are the remarks of the line, `parts` the names of the foods that make up a joint food.
        """
        notes = list(notes)
        food_id: UUID | None = getattr(food, "id", None)
        own_ids = {part.id for part in map(self.matcher.find_food_match, parts) if part}
        if food_id is not None:
            own_ids.add(food_id)
        own_names = [name for name in (food.name, food.plural_name) if name]
        others = [
            hit
            for note in notes
            for hit in foods_in(note, own_names, self._named_food)
            if hit.food is None or hit.food.id not in own_ids
        ]
        if any(hit.food is None for hit in others):
            return True  # several foods have this name

        other_ids = {hit.food.id for hit in others if hit.food is not None}
        checked = FoodDietaryService(self.session).get_many(other_ids | own_ids)
        if other_ids - checked.keys():
            return True  # nobody knows yet what the other food has

        names = food_names(food)
        named: set[str] = {mark for text in (source, *notes) for mark in named_beside(USED_FOR.sub(" ", text), names)}
        for other in other_ids:
            named |= possible_marks(checked[other]) - marks_of(*names)
        # What the food has or may have by its own marks is not hidden: the recipe says so.
        own = checked.get(food_id) if food_id is not None else None
        return bool(named - (possible_marks(own) if own is not None else set()))

    def names_an_allergen(self, text: str) -> bool:
        """Whether a heading or a remark without a food names one with an allergen, or one that nobody has checked."""
        return self.hides_an_allergen(text, [text], IngredientFoodCreate(name=""))

    def _named_food(self, name: str) -> _NamedFood | None:
        taken, food = self.matcher.lookup_food(name)
        return _NamedFood(food) if taken else None

    @staticmethod
    def _own_note(ingredient: RecipeIngredient | RecipeIngredientModel, source: str) -> str:
        """The note that a person wrote beside the line; linking keeps it."""
        note = (ingredient.note or "").strip()
        return note if note != source else ""

    def _apply_nlp(self, ingredient: RecipeIngredient, source: str) -> bool:
        """Link a line to a shared food, adding the food when the group has none. The unit is optional.

        A doubtful line stays text. Nothing is committed here.
        """
        own_note = self._own_note(ingredient, source)
        if whole_line := self.matcher.find_food_match(source):
            if own_note and self.hides_an_allergen(own_note, [own_note], whole_line):
                return False
            self._apply(ingredient, source, quantity=None, unit=None, food=whole_line, note="")
            return True

        try:
            result = self.nlp_parser.parse_one_sync(source)
        except Exception:
            # A line that cannot be read is still a valid line; saving the recipe must go on.
            logger.warning("Ingredient line could not be parsed and stays text", exc_info=True)
            return False

        parsed, confidence = result.ingredient, result.confidence
        note = (parsed.note or "").strip()
        if parsed.food is None or parsed.substitutions or OTHER_FOOD_NOTE.match(note):
            return False

        quantity = parsed.quantity or None
        scores = [confidence.food or 0]
        if quantity is not None:
            scores.append(confidence.quantity or 0)
        unit = None
        if parsed.unit is not None:
            unit = self.matcher.lookup_unit(parsed.unit.name)
            if unit is None or quantity is None:
                return False
            scores.append(confidence.unit or 0)
        if min(scores) < MIN_CONFIDENCE:
            return False

        known = self.matcher.lookup_food(parsed.food.name)[1]
        if self.hides_an_allergen(source, [note, own_note], known or parsed.food):
            return False
        food = self._shared_food(parsed.food.name, has_quantity=quantity is not None, confidence=min(scores))
        if food is None:
            return False
        self._apply(ingredient, source, quantity=quantity, unit=unit, food=food, note=note)
        return True

    def _shared_food(self, name: str, *, has_quantity: bool, confidence: float) -> IngredientFoodOut | None:
        taken, food = self.matcher.lookup_food(name)
        if taken:
            return food

        name = " ".join(name.lower().split())
        plural_name = None
        if known := known_foods().get(IngredientFoodModel.normalize(name)):
            name, plural_name = known
        elif not has_quantity or confidence < MIN_NEW_FOOD_CONFIDENCE or not NEW_FOOD_NAME.fullmatch(name):
            return None
        elif SERVINGS.fullmatch(name):
            return None

        food = self._create_food(name, plural_name)
        if food is not None:
            self.matcher.add_food(food)
        return food

    def _create_food(self, name: str, plural_name: str | None) -> IngredientFoodOut | None:
        if stored := self._stored_food(name):  # added after the catalogue was read
            return stored
        # The SQLite driver commits when a savepoint ends; it has a single writer, so there is no race to catch.
        is_sqlite = self.session.get_bind().dialect.name == "sqlite"
        try:
            with nullcontext() if is_sqlite else self.session.begin_nested():
                self.session.add(
                    IngredientFoodModel(
                        session=self.session, group_id=self.group_id, name=name, plural_name=plural_name, description=""
                    )
                )
                self.session.flush()
            self.foods_created += 1
        except IntegrityError:
            if is_sqlite:
                raise
            logger.info("Food was added by another request meanwhile; using that one")
        return self._stored_food(name)

    def _stored_food(self, name: str) -> IngredientFoodOut | None:
        return self.parser.repos.ingredient_foods.get_one(name, "name")

    def apply_exact(self, ingredient: RecipeIngredient, parsed: RecipeIngredient) -> bool:
        if not self.is_candidate(ingredient):
            return False

        original_text = (ingredient.original_text or "").strip()
        source = original_text or (ingredient.note or "").strip()
        parsed_food = parsed.food
        parsed_unit = parsed.unit

        if parsed.quantity is None or parsed.quantity <= 0 or parsed_food is None or parsed_unit is None:
            return False

        food = self.matcher.foods.get(IngredientFoodModel.normalize(parsed_food.name))
        unit = self.matcher.units.get(IngredientUnitModel.normalize(parsed_unit.name))
        if not isinstance(food, IngredientFoodOut) or not isinstance(unit, IngredientUnitOut):
            return False
        if self.hides_an_allergen(source, [parsed.note or "", self._own_note(ingredient, source)], food):
            return False

        self._apply(
            ingredient, source, quantity=parsed.quantity, unit=unit, food=food, note=(parsed.note or "").strip()
        )
        return True

    def apply_provider(self, ingredient: RecipeIngredient, parsed: RecipeIngredient) -> bool:
        """Use a line read by an AI provider, unless the line may name more than one food."""
        source = (ingredient.original_text or "").strip() or (ingredient.note or "").strip()
        note = (parsed.note or "").strip()
        if (
            SECOND_FOOD.search(source)
            or ANOTHER_FOOD.search(source)
            or OTHER_FOOD_NOTE.match(note)
            or parsed.substitutions
        ):
            return False
        return self.apply_exact(ingredient, parsed)

    @staticmethod
    def _apply(
        ingredient: RecipeIngredient,
        source: str,
        *,
        quantity: float | None,
        unit: IngredientUnitOut | None,
        food: IngredientFoodOut,
        note: str,
    ) -> None:
        # a note that says something else than the line itself was written by a person
        if not (ingredient.original_text or "").strip() or (ingredient.note or "").strip() in ("", source):
            ingredient.note = note
        ingredient.quantity = quantity
        ingredient.unit = unit
        ingredient.food = food
        ingredient.original_text = source

    def apply_selected(
        self,
        ingredient: RecipeIngredientModel,
        *,
        quantity: float,
        food_id: UUID,
        unit_id: UUID,
        expected_input: str,
    ) -> bool:
        source = (ingredient.original_text or "").strip() or (ingredient.note or "").strip()
        if quantity <= 0 or source != expected_input or ingredient.id is None:
            return False
        food = self.session.get(IngredientFoodModel, food_id)
        notes = [remark_of(source), self._own_note(ingredient, source)]
        if food is None or self.hides_an_allergen(source, notes, food):
            return False

        expected = (
            ingredient.original_text,
            ingredient.note,
            ingredient.quantity,
            ingredient.food_id,
            ingredient.unit_id,
            ingredient.title,
            ingredient.referenced_recipe_id,
        )
        food_exists = sa.exists().where(
            IngredientFoodModel.id == food_id,
            IngredientFoodModel.group_id == self.group_id,
        )
        unit_exists = sa.exists().where(
            IngredientUnitModel.id == unit_id,
            IngredientUnitModel.group_id == self.group_id,
        )
        recipe_exists = sa.exists().where(
            RecipeModel.id == RecipeIngredientModel.recipe_id,
            RecipeModel.group_id == self.group_id,
        )
        updated = self.session.execute(
            sa.update(RecipeIngredientModel)
            .where(
                RecipeIngredientModel.id == ingredient.id,
                RecipeIngredientModel.original_text.is_not_distinct_from(expected[0]),
                RecipeIngredientModel.note.is_not_distinct_from(expected[1]),
                RecipeIngredientModel.quantity.is_not_distinct_from(expected[2]),
                RecipeIngredientModel.food_id.is_not_distinct_from(expected[3]),
                RecipeIngredientModel.unit_id.is_not_distinct_from(expected[4]),
                RecipeIngredientModel.title.is_not_distinct_from(expected[5]),
                RecipeIngredientModel.referenced_recipe_id.is_not_distinct_from(expected[6]),
                ~RecipeIngredientModel.substitutions.any(),
                food_exists,
                unit_exists,
                recipe_exists,
            )
            .values(quantity=quantity, food_id=food_id, unit_id=unit_id)
            .execution_options(synchronize_session=False)
        ).rowcount
        if updated == 1:
            self.session.expire(ingredient)
            return True
        self.session.refresh(ingredient)
        return False
