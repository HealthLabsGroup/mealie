import pytest

from mealie.schema.healthlabs.dietary import HealthLabsAllergen as A
from mealie.schema.healthlabs.dietary import HealthLabsDiet as D
from mealie.services.healthlabs.food_dietary_rules import broken_diets, named_allergens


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
