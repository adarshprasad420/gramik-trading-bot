"""Turn the ways traders write numbers into plain digits, before anything reads them.

Used by the rule parser and by the check on what the LLM returns, so both agree on
which numbers a message contains.

    "2k kilo"           -> "2000 kilo"
    "1.5k"              -> "1500"
    "dhai sau bori"     -> "250 bori"
    "3 hazar"           -> "3000"
    "१२००"              -> "1200"
    "1,350"             -> "1350"

Variety and grade codes are not prices or quantities, so their digits are removed:
"HD-2967", "1121 basmati", "NPK 12:32:16", "zinc 33%".
"""

import re
from decimal import Decimal

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_WORD_VALUES = {
    "ek": "1",
    "do": "2",
    "teen": "3",
    "tin": "3",
    "char": "4",
    "chaar": "4",
    "paanch": "5",
    "panch": "5",
    "chhe": "6",
    "che": "6",
    "saat": "7",
    "aath": "8",
    "nau": "9",
    "das": "10",
    "sava": "1.25",
    "sawa": "1.25",
    "dedh": "1.5",
    "dhai": "2.5",
    "dhaai": "2.5",
    "adhai": "2.5",
}
_SCALES = {
    "sau": 100,
    "सौ": 100,
    "hazar": 1000,
    "hazaar": 1000,
    "hajar": 1000,
    "hz": 1000,
    "हजार": 1000,
    "हज़ार": 1000,
}
_SCALE = "|".join(sorted((re.escape(word) for word in _SCALES), key=len, reverse=True))
_WORD = "|".join(sorted(_WORD_VALUES, key=len, reverse=True))

# "3 hazar", "5 sau".
_DIGIT_SCALE = re.compile(rf"(\d+(?:\.\d+)?)\s*({_SCALE})(?![a-z])", re.IGNORECASE)
# "2k", "1.5k": the k is attached. "1350 k rate" is "ke", and "50kg" is a unit.
_DIGIT_K = re.compile(r"(\d+(?:\.\d+)?)k(?![a-z])", re.IGNORECASE)
# "dhai sau", "do hazar", "dedh sau".
_WORD_SCALE = re.compile(rf"(?<![a-z])({_WORD})\s+({_SCALE})(?![a-z])", re.IGNORECASE)

_VARIETY = (
    # Seed varieties: HD-2967, PBW 343, DBW-187, pusa 1509, PB1121.
    re.compile(r"(?<![a-z])(?:hd|pbw|dbw|wh|pb|pusa)[-\s]?\d+", re.IGNORECASE),
    # "1121 basmati": the number names the variety.
    re.compile(r"\d+(?=\s*basmati)", re.IGNORECASE),
    # Fertiliser grades: 12:32:16, 10-26-26, 19-19-19.
    re.compile(r"\d+(?:\s*[:\-]\s*\d+){2,}"),
    # Strength: zinc 33%, glyphosate 41%.
    re.compile(r"\d+(?:\.\d+)?\s*%"),
)


# "chchiye", "chiye", "chahie", "chaiye": typed fast on a phone, all mean "chahiye".
# Needs an i or y, so the number word "chhe" (six) is left alone.
_WANT_TYPO = re.compile(r"(?<![a-z])ch(?:c?h)?a{0,2}h?(?:iy|i|y)e+(?![a-z])", re.IGNORECASE)


def normalise_want(text: str) -> str:
    return _WANT_TYPO.sub("chahiye", text)


def normalise_numbers(text: str) -> str:
    plain = normalise_want(text).translate(_DEVANAGARI_DIGITS)
    plain = re.sub(r"(?<=\d),(?=\d)", "", plain)
    for pattern in _VARIETY:
        plain = pattern.sub(" ", plain)
    plain = _DIGIT_K.sub(lambda m: _times(m.group(1), 1000), plain)
    plain = _DIGIT_SCALE.sub(lambda m: _times(m.group(1), _SCALES[m.group(2).casefold()]), plain)
    plain = _WORD_SCALE.sub(
        lambda m: _times(_WORD_VALUES[m.group(1).casefold()], _SCALES[m.group(2).casefold()]),
        plain,
    )
    return plain


def numbers_in(text: str) -> set[Decimal]:
    """Every number the sender actually wrote, after normalising."""
    return {Decimal(raw) for raw in re.findall(r"\d+(?:\.\d+)?", normalise_numbers(text))}


def _times(number: str, scale: int) -> str:
    return format((Decimal(number) * scale).normalize(), "f")
