import re
from itertools import product
from time import perf_counter

import pytest

from mealie.schema.healthlabs.dietary import HealthLabsAllergen as A
from mealie.schema.healthlabs.dietary import HealthLabsDiet as D
from mealie.services.healthlabs import (
    food_dietary_rules,
    food_names,
    ingredient_line_worker,
    ingredient_structure_service,
)
from mealie.services.healthlabs.food_dietary_rules import broken_diets, named_allergens
from mealie.services.healthlabs.food_names import foods_in, remark_of


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("olive oil or ghee", {A.MILK}),
        ("almond milk", {A.TREE_NUTS}),
        ("cashew butter", {A.TREE_NUTS}),
        ("butter beans", set()),
        ("coconut milk", set()),
        ("oyster mushroom", set()),
        ("oyster sauce", {A.MOLLUSCS}),
        ("gluten-free bread", set()),
        ("vegan mayonnaise", set()),
        ("nutmeg", set()),
        ("tamarind paste", set()),
        ("миндальное молоко", {A.TREE_NUTS}),
        ("Миндальное или конопляное молоко", {A.TREE_NUTS}),
        ("коровье или миндальное молоко", {A.TREE_NUTS, A.MILK}),
        ("миндальное или обычное молоко", {A.TREE_NUTS, A.MILK}),
        ("кокосовые сливки", set()),
        ("кунжутна паста", {A.SESAME}),
        ("rice", set()),
    ],
)
def test_nut_16_2_rules_read_the_name(name, expected):
    assert named_allergens(name) == expected


def test_nut_16_2_rules_know_diets():
    assert broken_diets("chicken stock") == set(D)
    assert broken_diets("smoked salmon") == {D.VEGETARIAN, D.VEGAN}
    assert broken_diets("feta") == {D.VEGAN}
    assert broken_diets("vegan sausage") == broken_diets("beef tomato") == broken_diets("carrot") == set()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # gluten
        ("soba noodles", {A.GLUTEN}),
        ("soba", {A.GLUTEN}),
        ("buckwheat noodles", {A.GLUTEN}),
        ("macaroni", {A.GLUTEN}),
        ("udon", {A.GLUTEN}),
        ("pita", {A.GLUTEN}),
        ("pittas", {A.GLUTEN}),
        ("мука", {A.GLUTEN}),
        ("пшеничная мука", {A.GLUTEN}),
        ("овсяная мука", {A.GLUTEN}),
        ("рисовая или обычная мука", {A.GLUTEN}),
        ("обычная или рисовая мука", {A.GLUTEN}),
        ("мука рисовая или обычная", {A.GLUTEN}),
        ("борошно", {A.GLUTEN}),
        ("buckwheat", set()),
        ("buckwheat flour", set()),
        ("rice noodles", set()),
        ("glass noodles", set()),
        ("gluten-free pita", set()),
        ("pitaya", set()),
        ("рисовая мука", set()),
        ("мука рисовая", set()),
        ("кукурузная мука", set()),
        ("гречневая мука", set()),
        ("миндальная мука", {A.TREE_NUTS}),
        # milk and eggs
        ("buttermilk", {A.MILK}),
        ("vegan buttermilk", set()),
        ("butternut squash", set()),
        ("omelette", {A.EGGS}),
        ("cheese omelet", {A.EGGS, A.MILK}),
        ("frittata", {A.EGGS}),
        ("vegan omelette", set()),
        # an exemption belongs to its own alternative
        ("vegan cheese", set()),
        ("cheese, vegan", set()),
        ("vegan and gluten-free bread", set()),
        ("vegan, dairy-free cheese", set()),
        ("vegan cheese or ghee", {A.MILK}),
        ("ghee or vegan cheese", {A.MILK}),
        ("ghee, vegan cheese", {A.MILK}),
        ("vegan or regular cheese", {A.MILK}),
        ("regular or vegan cheese", {A.MILK}),
        ("coconut milk or cream", {A.MILK}),
        ("dairy or coconut milk", {A.MILK}),
        ("cow's or oat milk", {A.MILK, A.GLUTEN}),
        ("коровье или кокосовое молоко", {A.MILK}),
        ("кокосовое молоко или сливки", {A.MILK}),
        ("gluten-free bread or wheat flour", {A.GLUTEN}),
        ("plain or gluten-free flour", {A.GLUTEN}),
        ("vegan mayo or egg", {A.EGGS}),
        ("almond or coconut milk", {A.TREE_NUTS}),
        # "plant" inside another word is no exemption
        ("eggplant parmesan", {A.MILK}),
        ("plantain with cheese", {A.MILK}),
        ("plant-based cheese", set()),
        ("plant milk", set()),
    ],
)
def test_nut_16_2_rules_do_not_miss_or_invent_an_allergen(name: str, expected: set[A]) -> None:
    assert named_allergens(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gelatin", set(D)),
        ("gelatine", set(D)),
        ("hamburger", set(D)),
        ("hamburgers", set(D)),
        ("sausage", set(D)),
        ("pork sausages", set(D)),
        ("pepperoni", set(D)),
        ("eggplant with beef", set(D)),
        ("hamburger buns", set()),
        ("gelatin-free sweets", set()),
        ("pepperoncini", set()),
        ("vegan sausages", set()),
        ("vegetarian sausage", set()),
        ("veggie sausage", set()),
        ("meat-free sausage", set()),
        ("plant-based burger", set()),
        # a label rules out only what it names
        ("vegetarian feta", {D.VEGAN}),
        ("meat-free omelette", {D.VEGAN}),
        ("vegetarian lasagne with cheese", {D.VEGAN}),
        ("meat-free fish pie", {D.VEGETARIAN, D.VEGAN}),
        ("vegan feta", set()),
        ("vegan cheese or ghee", {D.VEGAN}),
        ("vegan sausage or ham", set(D)),
        ("vegetarian or pork sausages", set(D)),
        ("buttermilk", {D.VEGAN}),
        ("buckwheat noodles", set()),
    ],
)
def test_nut_16_2_labels_and_meat_names(name: str, expected: set[D]) -> None:
    assert broken_diets(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("лапша", {A.GLUTEN}),
        ("локшина", {A.GLUTEN}),
        ("рисовая лапша", set()),
        ("half and half", {A.MILK}),
        ("half-and-half", {A.MILK}),
        ("half & half", {A.MILK}),
        ("vegan half and half", set()),
        ("shell fish", {A.CRUSTACEANS, A.MOLLUSCS}),
        ("сельдь", {A.FISH}),
        ("селедка", {A.FISH}),
        ("ржаной хлеб", {A.GLUTEN}),
        # flour and milk of something else, also with the noun first
        ("мука зеленой гречки", set()),
        ("мука из зелёной гречки", set()),
        ("мука пшенная", set()),
        ("пшенная мука", set()),
        ("мука пшеничная", {A.GLUTEN}),
        ("мука из пшеницы", {A.GLUTEN}),
        ("мука амаранта или нутовая", set()),
        ("мука нутовая или из киноа", set()),
        ("мука из киноа", set()),
        ("мука из киноа или обычная", {A.GLUTEN}),
        ("мука овсяная", {A.GLUTEN}),
        ("мука (нутовая или миндальная)", {A.TREE_NUTS}),
        ("кедровое молоко", set()),
        ("кедровое или миндальное молоко", {A.TREE_NUTS}),
        ("молоко кешью", {A.TREE_NUTS}),
        ("молоко из тыквенных семян", set()),
        ("молоко из черного кунжута", {A.SESAME}),
        ("молоко миндальное или обычное", {A.TREE_NUTS, A.MILK}),
        ("молоко из холодильника", {A.MILK}),
        ("растительный йогурт", set()),
        ("oat double cream", {A.GLUTEN}),
        ("almond milk yogurt", {A.TREE_NUTS}),
        ("milk alternative", set()),
        ("grated gruyere (or vegetarian hard cheese alternative)", {A.MILK}),
        ("egg substitute", {A.EGGS}),
        ("double cream alternative", {A.MILK}),  # often buttermilk with vegetable oil
        ("alternative to cream", {A.MILK}),
        ("hazelnut whipped cream", {A.TREE_NUTS, A.MILK}),
        ("молоко кокосовое, коровье", {A.MILK}),
        ("молоко миндальное, обычное", {A.TREE_NUTS, A.MILK}),
        ("butter or runner beans", {A.MILK}),
        ("cashew cheese", {A.TREE_NUTS}),
        # eggs that are none
        ("льняное яйцо", set()),
        ("чиа яйцо", set()),
        ("egg alternative", set()),
        ("potatoes in egg-sized pieces", set()),
        # words inside other words
        ("сельдерей", {A.CELERY}),
        ("пажитник", set()),
        ("вода комнатной температуры", set()),
        ("темпе", {A.SOY}),
        ("rice noodle nests", set()),
        ("100% buckwheat soba noodles", set()),
    ],
)
def test_nut_16_2_rules_on_names_from_real_recipes(name: str, expected: set[A]) -> None:
    assert named_allergens(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("колбаса", set(D)),
        ("ковбаса", set(D)),
        ("веганская колбаса", set()),
        ("вегетарианская колбаса", set()),
        ("курка", set(D)),
        ("куриное филе", set(D)),
        ("куркума", set()),
        ("яйцо куриное", {D.VEGAN}),
        ("яйца перепелиные или куриные", {D.VEGAN}),
        ("яйца вареные и куриное филе", set(D)),
        ("яйца перепелиные или куриное филе", set(D)),
        ("яйцо куриное филе", set(D)),
        ("яйцо, куриное филе", set(D)),
        ("lamb’s lettuce", set()),
        ("half and half", {D.VEGAN}),
    ],
)
def test_nut_16_2_diets_of_names_from_real_recipes(name: str, expected: set[D]) -> None:
    assert broken_diets(name) == expected


@pytest.mark.parametrize(
    ("remark", "foods"),
    [
        ("halved, seeds removed", []),
        ("white and green parts separated", []),
        ("cut into strips with a vegetable peeler", []),
        ("for the pesto", []),
        ("cut into chips", []),
        ("seeds and pulp discarded", []),
        ("seeds only", []),
        ("shredded into flakes", []),
        ("plus 2 tbsp oil from the jar", []),
        ("plus oils from the tin", []),
        ("plus oil", ["oil"]),
        ("plus sesame seeds", ["sesame seeds"]),
        ("plus fish flakes", ["fish flakes"]),
        ("plus peanut oil from the jar", ["peanut oil"]),
        ("plus milk powder", ["milk"]),
        ("plus pesto for greasing", ["pesto"]),
        ("seeds removed, plus green pesto", ["pesto"]),
        ("with pesto sauce", ["pesto sauce"]),
        ("plus green curry paste", ["green curry paste"]),
        ("without pesto", []),
        ("without pesto, plus butter", ["butter"]),
        ("plus almond milk chocolate", ["almond milk", "milk chocolate"]),
        ("plus butter beans", ["butter beans"]),
    ],
)
def test_nut_16_18_other_foods_of_a_remark(remark: str, foods: list[str]) -> None:
    known = {
        "seeds",
        "green",
        "greens",
        "vegetable",
        "pesto",
        "pesto sauce",
        "green curry paste",
        "almond milk",
        "milk",
    }
    known |= {"flakes", "pulp", "chips", "juice", "powder", "oil", "sesame seeds", "fish flakes", "peanut oil"}
    known |= {"milk chocolate", "butter", "butter beans"}
    assert foods_in(remark, ["red chilli"], lambda name: name if name in known else None) == foods


@pytest.mark.parametrize("word", ["flakes", "pulp", "seeds", "chips", "juice", "slices", "powder", "oil from the jar"])
def test_nut_16_18_a_bare_form_has_no_allergen_but_its_food_does(word: str) -> None:
    assert foods_in(word, [], lambda name: name) == []
    assert not named_allergens(word) and not broken_diets(word)
    assert named_allergens(f"sesame {word}") == {A.SESAME}


_BLOCKS = [
    "миндал", "рисовая или ", "рисовая, ", "из рисовая и ", "из зеленой ", "мука рисовая или ",
    "мука (рисовая, ", "молоко из ", "грецк", "волоськ", "мускатн", "кедров", "курин", "льнян", "кокосов",
    "рисов", "стеклян", "вегетариан", "яйца перепелиные или ", "яйцо курин", "яйц", "plain or ", "white and ",
    "regular/", "cow ", "обычная или ", "vegan, ", "vegan and ", ", vegan ", ",", " ", "half and ", "half",
    "coconut ", "almond milk ", "rice ", "butter ", "egg alternative ", "alternative to ", "100% buckwheat ",
    "nut ", "a", "for ", "для ", "1", "'", "-", "or ", "/", "seeds and ", "green ", "remove the ",
]  # fmt: skip
_ENDS = ["", "обычная", " или обычная", "x!", ", обычное", "куриное филе", "milk", " free"]


def _patterns() -> list[re.Pattern[str]]:
    found = []
    for module in (food_dietary_rules, food_names, ingredient_structure_service, ingredient_line_worker):
        for value in vars(module).values():
            values = value.values() if isinstance(value, dict) else [value]
            found += [pattern for pattern in values if isinstance(pattern, re.Pattern)]
    return found


def test_nut_16_2_no_text_keeps_the_rules_busy() -> None:
    """The texts of recipe lines come from people, and every read of a recipe runs the rules over them."""
    patterns = _patterns()
    assert len(patterns) > 40
    for size in (250, 4000):  # the short ones first: a pattern that explodes fails here and does not hang
        for start, block, end in product(("", "мука "), _BLOCKS, _ENDS):
            text = start + (block * size)[:size] + end
            for pattern in patterns:
                began = perf_counter()
                pattern.sub(" ", text)
                assert perf_counter() - began < 0.5, (pattern.pattern[:60], start, block, end, size)
        began = perf_counter()
        named_allergens(text), broken_diets(text), foods_in(text, [], lambda name: None), remark_of(text)
        assert perf_counter() - began < 0.5
