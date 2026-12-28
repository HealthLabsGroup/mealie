# ruff: noqa: E501
"""Written allergen rules: what the plain name of a food already says (English, Russian, Ukrainian).

They are the second opinion on an AI answer, so they only ever make it more careful. A name that
says nothing proves nothing.
"""

import re

from mealie.schema.healthlabs.dietary import HealthLabsAllergen as A
from mealie.schema.healthlabs.dietary import HealthLabsDiet as D

# Words that look like an allergen or meat and are something else. Removed before the rules run.
_LOOKALIKES = re.compile(
    r"butter ?beans?|butternut|butterhead|buttercup|cream of tartar|creamed corn|oyster mushrooms?|milk thistle|golden milk|"
    r"fish mint|eggplant|crab ?apple|beef tomato(?:es)?|lamb'?s lettuce|(?:chicken|duck|quail|goose) (?=eggs?)|"
    # not buckwheat or soba noodles: most of them have wheat flour in them
    r"(?:rice|glass|konjac)(?: vermicelli)? noodles|pasta (?:sauce|water)|water chestnuts?|nutmeg|"
    r"hamburger (?=buns?|rolls?|pickles?)|gelatine?[- ]free|"
    r"мускатн\w+ (?:орех|горіх)\w*|кедров\w+ (?:орех|горіх)\w*|курин\w+ (?=яйц|яиц|яєц)",
    re.IGNORECASE,
)
# "almond milk" names almonds, and its milk is not milk: only the first word stays.
_PLANT_VERSION = re.compile(
    r"\b(cacao|cocoa|shea|peanut|almond|cashew|hazelnut|pistachio|nut|seed|pine nut|hemp|pea|oat|rice|soya?|coconut|corn|"
    r"chickpea|gram|buckwheat|tapioca|potato|quinoa|millet|teff|amaranth|chestnut|creamed) "
    r"(?:milk|cream|cr[eè]me fra[iî]che|yogh?urt|butter|flour)\b",
    re.IGNORECASE,
)
_PLANT_WORD = (
    r"(?:миндал|мигдал|конопл|овсян|вівсян|кокос|соев|соєв|рисов|кешью|фундучн|гречнев|гречан|фисташ|фісташ|"
    r"кукуру[зд]|нутов|картоф|картоп|тапиок|льнян|лляна|амарант|киноа|кіноа)\w*"
)
_PLANT_VERSION_CYRILLIC = re.compile(
    # not after "or": in "коровье или миндальное молоко" the milk belongs to the cow as well
    rf"(?<!или )(?<!либо )(?<!або )(?<!чи )(?<!и )(?<!та )({_PLANT_WORD}(?: (?:или|либо|або|чи|и|та) {_PLANT_WORD})*) (?:молок|сливк|вершк|йогурт|мук|борошн)\w*",
    re.IGNORECASE,
)
# "мука рисовая", but not "мука рисовая или обычная"
_PLANT_FLOUR_CYRILLIC = re.compile(
    rf"\b(?:мук[аиіуо]й?|борошн\w*) ({_PLANT_WORD})\b(?! (?:или|либо|або|чи|и|та)\b)", re.IGNORECASE
)
# "plain or almond flour" is plain flour too: the first word shares the noun of the second.
_SHARED_NOUN = re.compile(
    r"\b(plain|regular|normal|ordinary|standard|white|whole|dairy|cow'?s?|goat'?s?|sheep'?s?|skimmed|unsalted|salted|"
    r"all[- ]purpose|self[- ]raising|коров\w*|обычн\w*|звичайн\w*|пшеничн\w*)"
    r"( or | and | ?/ ?| или | либо | або | чи | и | та )"
    rf"((?:vegan|plant[- ]based|\w+[- ]free|non-dairy|almond|cashew|hazelnut|nut|hemp|pea|oat|rice|soya?|coconut|corn|"
    rf"chickpea|gram|buckwheat|tapioca|potato|растительн\w*|рослинн\w*|безглютен\w*|безмолочн\w*|{_PLANT_WORD}) )(\w+)",
    re.IGNORECASE,
)
_LABEL = (
    r"(?:vegan|vegetarian|plant[- ]based|(?:dairy|gluten|egg|meat)[- ]free|non-dairy|"
    r"безглютен\w*|безмолочн\w*|растительн\w*|рослинн\w*)"
)
# "vegan and gluten-free bread": both labels belong to the bread.
_TWO_LABELS = re.compile(rf"\b({_LABEL})(?:,| and| и| та) (?={_LABEL}\b)", re.IGNORECASE)
# The foods that a name offers or adds up. A label after a comma ("cheese, vegan") belongs to the food before it.
_NEXT_FOOD = re.compile(
    rf"\b(?:or|and|with|plus|или|либо|або|чи|и|та|с|з|плюс)\b|[/&+;]|,(?!\s*{_LABEL}(?:\s+{_LABEL})*\s*(?:$|\bor\b|,))",
    re.IGNORECASE,
)
# "vegan cheese", "gluten-free bread": the name itself takes the allergen away.
_WITHOUT = {
    A.GLUTEN: re.compile(r"gluten[- ]free|безглютен|без глютен", re.IGNORECASE),
    A.MILK: re.compile(
        r"vegan|\bplants?\b|dairy[- ]free|non-dairy|растительн|рослинн|безмолочн|coconut|кокос", re.IGNORECASE
    ),
    A.EGGS: re.compile(r"vegan|\bplants?\b|egg[- ]free|растительн|рослинн", re.IGNORECASE),
    A.FISH: re.compile(r"vegan|\bplants?\b", re.IGNORECASE),
    A.CRUSTACEANS: re.compile(r"vegan|\bplants?\b", re.IGNORECASE),
    A.MOLLUSCS: re.compile(r"vegan|\bplants?\b", re.IGNORECASE),
}
_NAMES = {
    A.GLUTEN: r"\bwheat|\bbarley|\brye\b|\bspelt|\boats?\b|\bbread|\bflour\b|\bpasta\b|spaghetti|\bmac(?:aroni)?\b|noodles?\b|\budon\b|\bsoba\b|couscous|bulgh?ur|"
    r"semolina|seitan|\bnaan|\bpitt?as?\b|baguette|ciabatta|panko|\bfilo|puff pastry|crackers?\b|biscuits?\b|\bbeer\b|пшени[чц]|"
    r"ячмен|ячмін|ржан|житн|овсян|вівсян|манн|булгур|кускус|\bхлеб|\bхліб|макарон|\bпиво|\bмук[аиіуо]й?\b|борошн",
    A.MILK: r"\bmilk\b|butter\b|buttermilk|\bcream\b|chees|cheddar|parmesan|mozzarella|\bfeta\b|halloumi|ricotta|mascarpone|yogh?urt|"
    r"\bghee\b|cr[eè]me fra|paneer|labneh|whey|kefir|молок|сливк|вершк|сливочн|\bсыр\b|\bсир\b|творог|йогурт|кефир|кефір|"
    r"сметан|пармезан|моцарел",
    A.EGGS: r"\beggs?\b|\beggwhite|mayonnaise|\bmayo\b|meringue|omelet|frittata|\bяйц|\bяиц|\bяєц|яичн|яєчн|желтк|жовтк|майонез",
    A.FISH: r"\bfish|salmon|\btuna\b|\bcod\b|haddock|mackerel|anchov|trout|sea bass|sardine|herring|worcester|\bрыб|\bриб|"
    r"лосос|с[её]мг|\bтунец|\bтунець|\bтреск|\bтріск|скумбр|анчоус|форел|сельд|оселед",
    A.CRUSTACEANS: r"prawn|shrimp|\bcrab|lobster|langoustine|crayfish|scampi|креветк|\bкраб|омар",
    A.MOLLUSCS: r"mussel|\bclams?\b|squid|octopus|scallop|oyster|calamari|мидии|мидий|мідії|кальмар|осьминог|восьминіг|устриц|гребеш",
    A.PEANUTS: r"peanut|groundnut|арахис|арахіс",
    A.TREE_NUTS: r"almond|cashew|walnut|hazelnut|\bpecan|pistachio|macadamia|brazil nut|marzipan|praline|\bmixed nuts|"
    r"миндал|мигдал|кешью|кеш'ю|грецк\w+ орех|волоськ\w+ горіх|фундук|\bпекан|фисташ|фісташ",
    A.SOY: r"\bsoy|tofu|edamame|tempeh|\bmiso\b|tamari\b|teriyaki|\bсоев|\bсоя|\bсоє|тофу|темпе|эдамаме",
    A.SESAME: r"sesame|tahini|hou?mm?ous|\bhummus|dukkah|за.?атар|za.?atar|кунжут|тахин|тахін|хумус",
    A.CELERY: r"celery|celeriac|сельдере|селер",
    A.MUSTARD: r"mustard|горчи[чц]|гірчи",
    A.LUPIN: r"\blupin|люпин|люпін",
    A.SULPHITES: r"\bwine\b(?! vinegar)|sulphite|sulfite",
}
_RULES = {allergen: re.compile(pattern, re.IGNORECASE) for allergen, pattern in _NAMES.items()}
_MEAT = re.compile(
    r"\b(?:beef|pork|lamb|chicken(?! ?peas?)|turkey|duck|bacon|ham|chorizo|prosciutto|pancetta|salami|pepperoni|sausages?|hamburgers?|gelatine?|lard|venison|"
    r"veal|mutton|goose)\b|говядин|свинин|баранин|куриц|курин|индейк|ялович|курят|курк|бекон|желатин",
    re.IGNORECASE,
)


# What a label rules out in its own food.
_VEGAN = re.compile(r"vegan|\bplants?\b|растительн|рослинн|веган", re.IGNORECASE)
_NO_MEAT = re.compile(r"vegetarian|\bveggie\b|meat[- ]free", re.IGNORECASE)
_NO_FISH = re.compile(r"vegetarian|\bveggie\b", re.IGNORECASE)


def _foods(name: str) -> list[str]:
    """Every food in the name on its own, without the words that only look like an allergen or meat."""
    plain = _LOOKALIKES.sub("", _SHARED_NOUN.sub(r"\1 \4\2\3\4", _TWO_LABELS.sub(r"\1 ", name)))
    for plant in (_PLANT_VERSION, _PLANT_VERSION_CYRILLIC, _PLANT_FLOUR_CYRILLIC):
        plain = plant.sub(r"\1", plain)
    return [food for part in _NEXT_FOOD.split(plain) if (food := part.strip())]


def _allergens(food: str) -> set[A]:
    return {
        allergen
        for allergen, rule in _RULES.items()
        if rule.search(food) and not (allergen in _WITHOUT and _WITHOUT[allergen].search(food))
    }


def _diets(food: str) -> set[D]:
    if _VEGAN.search(food):
        return set()
    if _MEAT.search(food) and not _NO_MEAT.search(food):
        return set(D)
    allergens = _allergens(food)
    if allergens & {A.FISH, A.CRUSTACEANS, A.MOLLUSCS} and not _NO_FISH.search(food):
        return {D.VEGETARIAN, D.VEGAN}
    return {D.VEGAN} if allergens & {A.MILK, A.EGGS} else set()


def named_allergens(name: str) -> set[A]:
    return {allergen for food in _foods(name) for allergen in _allergens(food)}


def broken_diets(name: str) -> set[D]:
    return {diet for food in _foods(name) for diet in _diets(food)}
