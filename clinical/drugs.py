"""Turn a drug description into its generic ingredient names."""

import re

# Packs and devices whose description holds no ingredient at all.
BRANDS = {
    "camila": "norethindrone",
    "errin": "norethindrone",
    "jolivette": "norethindrone",
    "estrostep fe": "ethinyl estradiol / norethindrone",
    "kyleena": "levonorgestrel",
    "levora": "ethinyl estradiol / levonorgestrel",
    "liletta": "levonorgestrel",
    "mirena": "levonorgestrel",
    "natazia": "dienogest / estradiol valerate",
    "norinyl": "mestranol / norethindrone",
    "nuvaring": "ethinyl estradiol / etonogestrel",
    "ortho tri-cyclen": "ethinyl estradiol / norgestimate",
    "pulmozyme": "dornase alfa",
    "seasonique": "ethinyl estradiol / levonorgestrel",
    "trinessa": "ethinyl estradiol / norgestimate",
    "verzenio": "abemaciclib",
    "yaz": "drospirenone / ethinyl estradiol",
    "glucophage": "metformin",
}

SAME_DRUG = {"regular insulin human": "insulin human"}

# Salts and variants that do not change the active ingredient, removed from the end of a name.
SALTS = (
    "hydrochloride|hydrocholoride|hcl|hydrobromide|bromide|sodium|potassium|sulfate|succinate|propionate|"
    "acetate|bitartrate|maleate|monohydrate|porcine|modified|macrocrystals"
)
KEEP_WHOLE = {"ferrous sulfate"}  # here the salt is the drug

STRENGTH = r"\b[\d.]+ ?(mg|mcg|unt)\b(/(ml|actuat|hr)\b)?"
SIZE = r"^(nda\d+ )?(abuse-deterrent )?([\d.]+ ?(hr|ml|actuat) )*"
FORM = (
    r"\b(chewable|delayed|dry|extended|metered|oral|injection|injectable|intrauterine|inhalant|inhalation|"
    r"transdermal|topical|mucosal|prefilled|pen injector|auto-injector|drug implant|tablet|capsule)\b.*"
)


def generic_name(description: str) -> str:
    """'24 HR Metformin hydrochloride 500 MG Tablet' -> 'metformin'. Combinations: 'a / b', sorted."""
    text = re.sub(r"\[.*?\]|\(.*?\)", "", description.lower())
    text = re.sub(r"\s+", " ", text).strip()
    for brand, ingredients in BRANDS.items():
        if re.match(rf"{re.escape(brand)}\b", text):
            return ingredients
    without_strength = re.sub(STRENGTH, "", text)  # first, or the slash in MG/ML looks like a combination
    names = {_ingredient(part) for part in without_strength.split("/")}
    return " / ".join(sorted(names - {""})) or text


def _ingredient(part: str) -> str:
    name = re.sub(SIZE, "", part.strip())
    name = re.sub(r"\s+", " ", re.sub(FORM, "", name)).strip()
    while name not in KEEP_WHOLE and (shorter := re.sub(rf"(?<=\w) ({SALTS})$", "", name)) != name:
        name = shorter
    return SAME_DRUG.get(name, name)
