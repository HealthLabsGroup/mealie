"""Names under which one food or unit may already be stored."""

import json
import re
from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import Any

from mealie.db.models.recipe import IngredientFoodModel
from mealie.repos.seed.resources import foods

# "for the yoghurt" says what the food is used for; the yoghurt has its own line. "plus butter for greasing" does not.
USED_FOR = re.compile(r"\b(?:for|для)\b(?:(?!\bplus\b|\bплюс\b)[^,;()+])*", re.IGNORECASE)
# Where a remark after the food starts: "1 cup oats, plus pesto"
_REMARK = re.compile(r"[,;(+&/]|\b(?:plus|in|and|or|with|плюс|и|та|й|или|либо|або|чи|с|з)\b", re.IGNORECASE)
# No other food by themselves: a form ("cut into chips", "seeds removed"), a colour, a tool, "without vinegar".
# A longer name that has such a word still counts: "sesame seeds", "peanut oil from the jar".
_NO_FOOD = re.compile(
    r"\b(?:flakes?|pulp|seeds?|chips?|juice|slices?|powder)\b|\boils? from the (?:jar|tin|can|pot|pack(?:et)?)\b"
    r"|\bwhites? and greens?\b|\bgreens? and whites?\b|\bgreen\b|\bvegetable peeler\b|\bsalad onions?\b"
    r"|\bwithout \w+",
    re.IGNORECASE,
)
MAX_FOOD_WORDS = 4
_WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")


def remark_of(text: str) -> str:
    """What a line says after its food."""
    return " ".join(_REMARK.split(text, maxsplit=1)[1:])


def foods_in[T](text: str, own_names: Iterable[str], lookup: Callable[[str], T | None]) -> list[T]:
    """What `lookup` knows of the foods that the text names.

    A name within a longer one does not count: "butter beans" are no butter. Names that only overlap both count.
    Words of the food's own names are not another food.
    """
    own_words = {word for name in own_names for word in _WORD.findall(name.lower())}
    text = USED_FOR.sub(" ", text).lower()
    ignored = {place for match in _NO_FOOD.finditer(text) for place in range(*match.span())}
    words = [(match[0], match.start() in ignored) for match in _WORD.finditer(text)]
    found: list[T] = []
    covered = 0
    for start in range(len(words)):
        # Only what reaches further than the last name is not within it.
        for end in range(min(start + MAX_FOOD_WORDS, len(words)), max(start, covered), -1):
            phrase = [word for word, _ in words[start:end]]
            if all(no_food for _, no_food in words[start:end]):
                break  # and so are the shorter ones
            hit = lookup(" ".join(phrase))
            if hit is not None:
                if not own_words.issuperset(phrase):
                    found.append(hit)
                covered = end
                break
    return found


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
