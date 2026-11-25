"""
diet_filter.py — which dietary preference (Settings → 3: all, vegetarian,
plant-based only) a food fits, from its name and, for a USDA food, its food
group. Used by Foods rich in… (Analysis → 6) to show only the foods that
fit the chosen preference.

kind() sorts a food into one of three:
  MEAT   — meat, poultry, fish, shellfish, and anything made from them
           (gelatin, lard, fish sauce): fits only "all";
  ANIMAL — dairy, eggs and honey: fits "all" and "vegetarian";
  PLANT  — everything else: fits all three.

The tables give no ingredient lists, so this reads names: a dish whose name
doesn't mention its animal ingredients (a cake made with eggs and butter)
counts as plant. Names that only look animal are handled first: kidney
beans, hearts of palm, oyster mushrooms, eggplant, peanut butter, soy milk,
lamb's lettuce, "vegan", "dairy-free" and the like.

Docs: README-numa-documentation.md, Architecture: "numa_app/services/diet_filter.py — dietary preference by food name"
"""
from __future__ import annotations

import re

MEAT, ANIMAL, PLANT = "meat", "animal", "plant"

# What each preference allows.
ALLOWED = {"all": {MEAT, ANIMAL, PLANT}, "vegetarian": {ANIMAL, PLANT}, "plant_only": {PLANT}}

# USDA food groups (usda_local.py records' "category").
_MEAT_GROUPS = frozenset({"Beef Products", "Pork Products", "Poultry Products",
                          "Lamb, Veal, and Game Products", "Finfish and Shellfish Products",
                          "Sausages and Luncheon Meats"})
_DAIRY_EGG_GROUP = "Dairy and Egg Products"

_PLANT_MARKERS = re.compile(r"\b(vegan|plant[- ]based|dairy[- ]free|non[- ]?dairy|egg[- ]free)\b", re.I)
_VEGETARIAN_MARKERS = re.compile(
    r"\b(vegetarian|meatless|veggie|meat (substitute|analog(ue)?|alternative)|imitation meat)\b", re.I)

# Phrases that look animal but aren't, removed before the word checks.
_NOT_ANIMAL = re.compile(
    r"\b(?:kidney beans?|beans?, (?:\w+ )?kidney|red kidney|hearts? of palm|palm hearts?|"
    r"artichokes?,? hearts?|artichoke hearts?|celery hearts?|lettuce hearts?|"
    r"oyster mushrooms?|mushrooms?, oyster|oyster plant|lamb'?s lettuce|lamb lettuce|"
    r"vegetable marrow|marrowfat|chick[- ]?peas?|chicken of the woods|"
    r"egg ?plants?|cream of tartar|cream crackers?|cream soda|butternut|buttercup|butterhead|"
    r"butter beans?|beans?, butter|"
    r"(?:peanut|nut|almond|cashew|sunflower(?: seed)?|cocoa|shea|apple|seed|soy|soya|hazelnut|"
    r"pistachio|macadamia|sesame|pumpkin seed|walnut|coconut) butter|"
    r"(?:coconut|soy|soya|almond|oat|rice|cashew|hemp|pea|hazelnut|macadamia|quinoa|walnut|flax|"
    r"plant|nut|grain|cereal) (?:milk|drink|beverage|cream|creamer|yog(?:h)?urt|cheese|ice cream)|"
    r"soymilk|milk, (?:soy|soya|almond|oat|rice|coconut|cashew|hemp)|coconut, milk|"
    r"bean curd|honey ?dew|milk thistle|milkweed|cream of (?:wheat|rice)|cream[- ]style|creamed corn|"
    r"turkish delight|bombay mix|meat extender)\b", re.I)
_MARROW_HEAD = re.compile(r"^marrows?\b", re.I)

# A bird's egg is an egg, not the bird: "Egg, duck" / "Quail eggs".
_BIRD_EGG = re.compile(
    r"\b(?:duck|goose|quail|hen|chicken|turkey|ostrich|emu)(?:'s)? eggs?\b|"
    r"\beggs?, (?:duck|goose|quail|hen|chicken|turkey|whole)\b", re.I)
# Animals whose milk is also eaten: meat only when no dairy word is present.
_MILK_ANIMALS = re.compile(r"\b(goat|sheep|ewe|buffalo|camel|yak|mare|donkey)s?\b", re.I)

_MEAT_WORDS = re.compile(
    r"\b(?:"
    # meats and meat products
    r"beef|veal|pork|ham|hams|bacon|gammon|sausages?|salami|pepperoni|chorizo|prosciutto|pastrami|"
    r"bologna|frankfurters?|hot ?dogs?|wieners?|lamb|mutton|goat|chicken|turkey|duck|goose|poultry|"
    r"quail|pheasant|partridge|grouse|pigeon|game|venison|deer|elk|moose|caribou|bison|buffalo|"
    r"rabbit|hare|horse|kangaroo|emu|ostrich|crocodile|alligator|frogs?|snails?|escargots?|whale|"
    r"seal|walrus|squirrel|opossum|beaver|muskrat|bear|boar|raccoon|"
    r"meats?|meatballs?|meatloaf|burgers?|hamburgers?|cheeseburgers?|steaks?|mince|minced|jerky|"
    r"p[aâ]t[eé]s?|terrine|haggis|black pudding|white pudding|"
    r"liver|livers|kidneys?|hearts?|tongue|tripe|brains?|sweetbreads?|gizzards?|giblets|blood|"
    r"chitterlings|oxtail|bone marrow|marrow|suet|lard|tallow|drippings?|gelatin|gelatine|collagen|"
    r"bone broth|"
    # fish and shellfish
    r"fish|fishes|salmon|tuna|cod|haddock|halibut|pollock|pollack|hake|sole|plaice|flounder|trout|"
    r"mackerel|herring|sardines?|anchov(?:y|ies)|sprats?|pilchards?|kippers?|bloaters?|eels?|carp|"
    r"catfish|tilapia|bass|perch|pike|snapper|grouper|swordfish|shark|monkfish|mullet|whiting|coley|"
    r"skate|roe|caviar|taramasalata|surimi|smelt|whitefish|steelhead|roughy|pompano|croaker|cisco|"
    r"burbot|drum|butterfish|turbot|brill|dab|bream|barramundi|dory|ling|tusk|"
    r"crabs?|lobsters?|crayfish|crawfish|shrimps?|prawns?|scampi|langoustines?|clams?|oysters?|"
    r"mussels?|scallops?|cockles?|whelks?|winkles?|squid|calamari|octopus|cuttlefish|abalone|"
    r"sea urchin|conch|krill|nuoc mam|bonito|dashi|oogruk|oopah"
    r")\b", re.I)
_ANIMAL_WORDS = re.compile(
    r"\b(?:milk|milks|cheeses?|butter|buttermilk|cream|creams|creamer|yog(?:h)?urts?|kefir|whey|"
    r"casein|curds?|ghee|ice cream|custards?|eggs?|yolks?|omelets?|omelettes?|quiche|mayonnaise|mayo|"
    r"meringues?|eggnog|paneer|ricotta|mozzarella|cheddar|parmesan|brie|feta|gouda|halloumi|"
    r"camembert|quark|fromage|skyr|lactose|honey|royal jelly|"
    r"latte|cappuccino|mocha|milkshakes?|milk shakes?)\b", re.I)


def kind(name: str, category: str | None = None) -> str:
    """MEAT, ANIMAL (dairy, eggs, honey) or PLANT for one food."""
    name = name or ""
    if _PLANT_MARKERS.search(name):
        return PLANT
    text = _NOT_ANIMAL.sub(" ", name)
    if _MARROW_HEAD.search(text):
        text = text[text.index(",") + 1:] if "," in text else ""
    text = _BIRD_EGG.sub(" egg ", text)
    has_dairy_egg = bool(_ANIMAL_WORDS.search(text))
    if has_dairy_egg:
        text = _MILK_ANIMALS.sub(" ", text)
    if _VEGETARIAN_MARKERS.search(name):
        return ANIMAL if has_dairy_egg else PLANT
    if _MEAT_WORDS.search(text) or category in _MEAT_GROUPS:
        return MEAT
    if has_dairy_egg or category == _DAIRY_EGG_GROUP:
        return ANIMAL
    return PLANT


def allowed(food_kind: str, diet_pref: str) -> bool:
    return food_kind in ALLOWED.get(diet_pref, ALLOWED["all"])
