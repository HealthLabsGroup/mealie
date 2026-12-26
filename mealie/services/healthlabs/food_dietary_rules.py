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
    r"(?:rice|glass|buckwheat|konjac|soba)(?: vermicelli)? noodles|pasta (?:sauce|water)|water chestnuts?|nutmeg|"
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
_PLANT_WORD = r"(?:миндал|мигдал|конопл|овсян|вівсян|кокос|соев|соєв|рисов|кешью|фундучн|гречнев|фисташ|фісташ)\w*"
_PLANT_VERSION_CYRILLIC = re.compile(
    # not after "or": in "коровье или миндальное молоко" the milk belongs to the cow as well
    rf"(?<!или )(?<!либо )(?<!або )(?<!чи )(?<!и )(?<!та )({_PLANT_WORD}(?: (?:или|либо|або|чи|и|та) {_PLANT_WORD})*) (?:молок|сливк|вершк|йогурт)\w*",
    re.IGNORECASE,
)
# "vegan cheese", "gluten-free bread": the name itself takes the allergen away.
_WITHOUT = {
    A.GLUTEN: re.compile(r"gluten[- ]free|безглютен|без глютен", re.IGNORECASE),
    A.MILK: re.compile(
        r"vegan|plant|dairy[- ]free|non-dairy|растительн|рослинн|безмолочн|coconut|кокос", re.IGNORECASE
    ),
    A.EGGS: re.compile(r"vegan|plant|egg[- ]free|растительн|рослинн", re.IGNORECASE),
    A.FISH: re.compile(r"vegan|plant", re.IGNORECASE),
    A.CRUSTACEANS: re.compile(r"vegan|plant", re.IGNORECASE),
    A.MOLLUSCS: re.compile(r"vegan|plant", re.IGNORECASE),
}
_NAMES = {
    A.GLUTEN: r"\bwheat|\bbarley|\brye\b|\bspelt|\boats?\b|\bbread|\bflour\b|\bpasta\b|spaghetti|noodles?\b|couscous|bulgh?ur|"
    r"semolina|seitan|\bnaan|pitta|baguette|ciabatta|panko|\bfilo|puff pastry|crackers?\b|biscuits?\b|\bbeer\b|пшени[чц]|"
    r"ячмен|ячмін|ржан|житн|овсян|вівсян|манн|булгур|кускус|\bхлеб|\bхліб|макарон|\bпиво",
    A.MILK: r"\bmilk\b|butter\b|\bcream\b|chees|cheddar|parmesan|mozzarella|\bfeta\b|halloumi|ricotta|mascarpone|yogh?urt|"
    r"\bghee\b|cr[eè]me fra|paneer|labneh|whey|kefir|молок|сливк|вершк|сливочн|\bсыр\b|\bсир\b|творог|йогурт|кефир|кефір|"
    r"сметан|пармезан|моцарел",
    A.EGGS: r"\beggs?\b|\beggwhite|mayonnaise|\bmayo\b|meringue|\bяйц|\bяиц|\bяєц|яичн|яєчн|желтк|жовтк|майонез",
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
    r"\b(?:beef|pork|lamb|chicken(?! ?peas?)|turkey|duck|bacon|ham|chorizo|prosciutto|pancetta|salami|gelatine|lard|venison|"
    r"veal|mutton|goose)\b|говядин|свинин|баранин|куриц|курин|индейк|ялович|курят|курк|бекон|желатин",
    re.IGNORECASE,
)


def named_allergens(name: str) -> set[A]:
    plain = _PLANT_VERSION_CYRILLIC.sub(r"\1", _PLANT_VERSION.sub(r"\1", _LOOKALIKES.sub("", name)))
    return {
        allergen
        for allergen, rule in _RULES.items()
        if rule.search(plain) and not (allergen in _WITHOUT and _WITHOUT[allergen].search(name))
    }


def broken_diets(name: str) -> set[D]:
    if re.search(r"vegan|vegetarian|plant|meat[- ]free|растительн|рослинн|веган", name, re.IGNORECASE):
        return set()
    allergens = named_allergens(name)
    if _MEAT.search(_LOOKALIKES.sub("", name)):
        return set(D)
    if allergens & {A.FISH, A.CRUSTACEANS, A.MOLLUSCS}:
        return {D.VEGETARIAN, D.VEGAN}
    return {D.VEGAN} if allergens & {A.MILK, A.EGGS} else set()
