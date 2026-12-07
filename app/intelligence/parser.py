"""Rule-based reading of vendor and buyer messages.

The pipeline is deliberate:

1. Decide the intent from verbs (hata do, chahiye, rate kya hai, available).
2. Find products and the district with a dictionary, longest alias first.
3. Inside each product's clause, assign numbers a job: package size, price, or stock.

A number is never trusted just because it is a number. "50 kg bag" is a pack
size. "1350" next to rupaye or "per bag" is a price. "200 bag" next to hai,
stock, or chahiye is quantity. Two bare measures in market shorthand
("1400 bag 50") are price then quantity.

This module does not create listings. Confirmation and stock live in services.
"""

import re
from decimal import Decimal

from app.intelligence.lexicon import (
    BAG,
    CURRENCY,
    KG,
    LOCATION_ALIASES,
    PRODUCT_ALIASES,
    QTY_CONTEXT,
    UNIT,
)
from app.intelligence.numbers import normalise_numbers
from app.intelligence.schemas import ExtractedItem, Extraction
from app.intelligence.units import unit_name

_PACKAGE_RE = re.compile(
    rf"(\d+(?:\.\d+)?)\s*{KG}\s*(?:ka|ke|wale|wala|wala)?\s*{BAG}",
    re.IGNORECASE,
)
_PAIRED_RE = re.compile(
    rf"(\d+(?:\.\d+)?)\s*(?:me|mein|में|ka|ke|का)\s*(\d+(?:\.\d+)?)\s*({UNIT})",
    re.IGNORECASE,
)
_PER_PRICE_RE = re.compile(
    rf"(?:{CURRENCY}\s*)?(\d+(?:\.\d+)?)\s*(?:{CURRENCY})?\s*(?:/|per)\s*({UNIT})",
    re.IGNORECASE,
)
_CURRENCY_PRICE_RE = re.compile(
    rf"(\d+(?:\.\d+)?)\s*{CURRENCY}\s*(?:/|per)?\s*({UNIT})?",
    re.IGNORECASE,
)
_LEADING_CURRENCY_RE = re.compile(
    rf"{CURRENCY}\s*(\d+(?:\.\d+)?)\s*(?:/|per)?\s*({UNIT})?",
    re.IGNORECASE,
)
_SHORTHAND_RE = re.compile(
    # (?!\d) stops "20 बैग" from backtracking into a quantity of 2. The second number must not
    # be a per-unit rate: in "200 bag 1350/bag" the 1350 is the price, not the quantity.
    rf"(\d+(?:\.\d+)?)\s*{BAG}\s+(\d+(?:\.\d+)?)(?!\d)(?!\s*(?:/|per\b)?\s*{UNIT})",
    re.IGNORECASE,
)
_MEASURE_RE = re.compile(rf"(\d+(?:\.\d+)?)\s*({UNIT})", re.IGNORECASE)
_BARE_NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)")
_NAME_RE = re.compile(
    r"(?:my name is|i am|naam hai|main)\s+([A-Za-z][a-z]+(?:\s+[A-Za-z][a-z]+)?)",
    re.IGNORECASE,
)


def extract_message(text: str) -> Extraction:
    cleaned = normalise_numbers(text)
    folded = cleaned.casefold()
    intent = _detect_intent(folded)
    items = _extract_items(cleaned, intent)
    return Extraction(
        intent=intent,
        language=detect_language(text),
        location=_find_location(folded),
        sender_name=_find_sender_name(text),
        items=items,
        raw_text=text,
    )


def detect_language(text: str) -> str:
    if re.search(r"[\u0900-\u097F]", text):
        return "hindi"
    tokens = set(re.findall(r"[a-z]+", text.casefold()))
    hinglish = {
        "hai",
        "hain",
        "ka",
        "ki",
        "ke",
        "mein",
        "me",
        "bhai",
        "kya",
        "wala",
        "kar",
        "chahiye",
        "rupaye",
        "paas",
        "mera",
        "mere",
        "hata",
        "khatam",
        "bhav",
        "aur",
        "namaste",
        "namaskar",
        "ji",
        "bhaiya",
        "kaise",
        "ho",
        "haal",
        "theek",
        "thik",
        "accha",
        "acha",
        "kal",
        "aaj",
        "baje",
        "nahi",
        "nhi",
        "mujhe",
        "hamko",
        "humko",
        "tum",
        "kyun",
        "kaun",
        "kitna",
        "kitne",
        "milega",
        "hoon",
        "karo",
        "bhejo",
        "lena",
        "dena",
        "haan",
    }
    if tokens & hinglish:
        return "hinglish"
    return "english"


def _detect_intent(text: str) -> str:
    if re.search(
        r"khatam|khatham|katam|hata\s*do|hta\s*do|hatao|remove|delete|"
        r"out of stock|stock\s*nahi|listing\s*hata|खत्म|खतम|हटा\s*दो|हटाओ",
        text,
    ):
        return "remove_listing"
    if re.search(
        r"rate\s*change|change\s*kar|badal|badlo|revise|naya\s*rate|"
        r"price\s*change|\bupdate\b|बदल|अपडेट|रेट\s*बदल|kar\s*do|कर\s*दो",
        text,
    ):
        return "update_listing"
    if re.search(
        r"rate\s*kya|bhav\s*kya|what(?:'s| is) the (?:rate|price)|price\s*\?|"
        r"kitne\s*ka|kitna\s*(?:hai|bhav)|rate\s*bata|rate\s*please|bhav\s*bata|"
        r"भाव\s*क्या|रेट\s*क्या|कितने\s*का|price\s*check|\brate\b|\bbhav\b|भाव|रेट",
        text,
    ):
        return "price_check"
    if re.search(
        r"chahiye|chahie|chaiye|chaahiye|chahye|चाहिए|चहिए|\bneed\b|"
        r"\brequired\b|\bwant\b|looking to buy|lena\s*hai|kharid|mangta|maang",
        text,
    ):
        return "buy"
    if re.search(r"se\s+kam|se\s+zyada|se\s+sasta|under\s+\d|below\s+\d", text):
        return "price_check"
    if re.search(
        r"available|availble|avalable|uplabdh|उपलब्ध|mere\s*paas|"
        r"\bstock\b|for sale|selling|bechna|बेचना|स्टॉक",
        text,
    ):
        return "new_listing"
    if _find_alias_hits(text, PRODUCT_ALIASES) and re.search(
        r"₹|rs|rupay|रुप|/|\bper\b|me\s*\d|mein\s*\d|में\s*\d|"
        r"\bhai\b|है|available|stock|bechna|उपलब्ध",
        text,
    ):
        return "new_listing"
    if _find_alias_hits(text, PRODUCT_ALIASES) and _bag_order(text):
        return "buy"
    if _find_alias_hits(text, PRODUCT_ALIASES):
        return "price_check"
    return "unknown"


def _bag_order(text: str) -> bool:
    """'2000 dap bag' is an order. '1400 bag 50' is a rate plus a bag size."""
    for alias, _canonical in PRODUCT_ALIASES:
        pattern = rf"\d+(?:\.\d+)?\s+{re.escape(alias)}\s+(?:bag|bags|bori|boriyan)\b"
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


def _find_alias_hits(text: str, aliases: tuple[tuple[str, str], ...]) -> list[tuple[int, int, str]]:
    folded = text.casefold()
    hits: list[tuple[int, int, str]] = []
    occupied: list[tuple[int, int]] = []
    ordered = sorted(aliases, key=lambda item: len(item[0]), reverse=True)
    for alias, canonical in ordered:
        pattern = rf"(?<!\w){re.escape(alias.casefold())}(?!\w)"
        for match in re.finditer(pattern, folded):
            span = match.span()
            if _overlaps(span, occupied):
                continue
            hits.append((span[0], span[1], canonical))
            occupied.append(span)
    hits.sort(key=lambda item: item[0])
    return hits


def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in occupied)


def _find_location(text: str) -> str | None:
    hits = _find_alias_hits(text, LOCATION_ALIASES)
    if hits:
        return hits[0][2]
    blocked = {
        "available",
        "availble",
        "avalable",
        "quintal",
        "quintel",
        "please",
        "change",
        "looking",
        "kilogram",
        "quantity",
        "listing",
        "remove",
        "update",
        "rupees",
        "rupaye",
        "bag",
        "bags",
    }
    tokens = [token for token in re.findall(r"[a-z]{6,}", text.casefold()) if token not in blocked]
    aliases = [
        (alias.casefold(), canonical) for alias, canonical in LOCATION_ALIASES if len(alias) >= 6
    ]
    for token in tokens:
        best: tuple[int, str] | None = None
        for alias, canonical in aliases:
            if abs(len(alias) - len(token)) > 1:
                continue
            distance = _levenshtein(token, alias)
            if distance == 1 and (best is None or distance < best[0]):
                best = (distance, canonical)
        if best is not None:
            return best[1]
    return None


def _levenshtein(left: str, right: str) -> int:
    if left == right:
        return 0
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, start=1):
        current = [i]
        for j, right_char in enumerate(right, start=1):
            insert_cost = current[j - 1] + 1
            delete_cost = previous[j] + 1
            replace_cost = previous[j - 1] + (left_char != right_char)
            current.append(min(insert_cost, delete_cost, replace_cost))
        previous = current
    return previous[-1]


def _find_sender_name(text: str) -> str | None:
    match = _NAME_RE.search(text)
    if match is None:
        return None
    name = re.split(r"\b(hoon|hun|hai|here|from|bol|raha|looking)\b", match.group(1), flags=re.I)[0]
    cleaned = name.strip(" ,.")
    return cleaned or None


def _extract_items(text: str, intent: str) -> list[ExtractedItem]:
    hits = _collapse_adjacent(_find_alias_hits(text, PRODUCT_ALIASES))
    if not hits:
        hits = _typo_product_hits(text)
    if not hits:
        item = _parse_clause(text, None, intent)
        if item.has_commercial_value():
            return [item]
        return []

    items: list[ExtractedItem] = []
    for index, (start, _end, product) in enumerate(hits):
        # Numbers often sit before the product name: "200 kg urea".
        clause_start = 0 if index == 0 else start
        clause_end = hits[index + 1][0] if index + 1 < len(hits) else len(text)
        item = _parse_clause(text[clause_start:clause_end], product, intent)
        item.product = product
        items.append(item)
    share_quantity(text, items)
    return items


# "dono 20 bag", "both", "20 bags each", "500-500 bag": one quantity for every product named.
_SHARED_RE = re.compile(
    r"\b(?:dono|donon|both|each|har\s*ek|harek)\b|दोनों|दोनो|हर\s*एक|\b(\d+)\s*-\s*\1\b",
    re.IGNORECASE,
)


def share_quantity(text: str, items: list[ExtractedItem]) -> None:
    """Give the one written quantity to every product that has none, when the text says both."""
    if len(items) < 2 or _SHARED_RE.search(text) is None:
        return
    given = {(item.quantity, item.quantity_unit) for item in items if item.quantity is not None}
    if len(given) != 1:
        return
    quantity, unit = given.pop()
    for item in items:
        if item.quantity is None:
            item.quantity, item.quantity_unit = quantity, unit


def _typo_product_hits(text: str) -> list[tuple[int, int, str]]:
    """One wrong letter in a product name: "ures" is urea, "potsh" is potash."""
    for match in re.finditer(r"[a-z]{4,}", text.casefold()):
        word = match.group()
        for alias, canonical in PRODUCT_ALIASES:
            name = alias.casefold()
            if len(name) >= 4 and name[0] == word[0] and _levenshtein(word, name) == 1:
                return [(match.start(), match.end(), canonical)]
    return []


def _collapse_adjacent(hits: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    collapsed: list[tuple[int, int, str]] = []
    for start, end, name in hits:
        if collapsed and collapsed[-1][2] == name:
            collapsed[-1] = (collapsed[-1][0], end, name)
            continue
        collapsed.append((start, end, name))
    return collapsed


def _parse_clause(clause: str, product: str | None, intent: str) -> ExtractedItem:
    item = ExtractedItem(product=product)
    working = clause

    package = _PACKAGE_RE.search(working)
    if package is not None:
        item.package_size_kg = Decimal(package.group(1))
        working = _mask(working, package.span())

    paired = _PAIRED_RE.search(working)
    if paired is not None:
        unit = unit_name(paired.group(3))
        item.price = Decimal(paired.group(1))
        item.price_unit = unit
        item.quantity = Decimal(paired.group(2))
        item.quantity_unit = unit
        working = _mask(working, paired.span())

    shorthand = _SHORTHAND_RE.search(working)
    if shorthand is not None and item.price is None:
        item.price = Decimal(shorthand.group(1))
        item.price_unit = "bag"
        item.quantity = Decimal(shorthand.group(2))
        item.quantity_unit = "bag"
        working = _mask(working, shorthand.span())

    for pattern in (_PER_PRICE_RE, _CURRENCY_PRICE_RE, _LEADING_CURRENCY_RE):
        if item.price is not None:
            break
        match = pattern.search(working)
        if match is None:
            continue
        item.price = Decimal(match.group(1))
        unit_group = match.group(2) if match.lastindex and match.lastindex >= 2 else None
        item.price_unit = unit_name(unit_group) if unit_group else None
        working = _mask(working, match.span())

    measures = []
    for match in _MEASURE_RE.finditer(working):
        measures.append(
            {
                "value": Decimal(match.group(1)),
                "unit": unit_name(match.group(2)),
                "span": match.span(),
                "role": _measure_role(working, match.span()),
            }
        )

    known_qty = [row for row in measures if row["role"] == "qty"]
    known_price = [row for row in measures if row["role"] == "price"]
    unknown = [row for row in measures if row["role"] == "unknown"]

    if item.quantity is None and known_qty:
        item.quantity = known_qty[0]["value"]
        item.quantity_unit = known_qty[0]["unit"]
    if item.price is None and known_price:
        item.price = known_price[0]["value"]
        item.price_unit = known_price[0]["unit"]

    if unknown:
        _assign_unknowns(item, unknown, intent)

    if item.quantity is None and intent == "buy":
        # "DAP 3 chahiye": a bare number in a buy is the quantity. Unit stays empty unless
        # bags are named; chat then counts fertiliser in bags.
        bare = _BARE_NUMBER_RE.search(working)
        if bare is not None:
            item.quantity = Decimal(bare.group(1))
            bagged = re.search(r"\b(?:bag|bags|bori|boriyan)\b", clause, re.IGNORECASE)
            item.quantity_unit = "bag" if bagged else None
    if item.price is None:
        bare = _BARE_NUMBER_RE.search(working)
        if bare is not None and intent in {"new_listing", "update_listing"}:
            item.price = Decimal(bare.group(1))

    if item.price is not None and item.price_unit is None and item.package_size_kg is not None:
        item.price_unit = "bag"
    return item


def _assign_unknowns(item: ExtractedItem, unknown: list[dict], intent: str) -> None:
    if len(unknown) == 2 and unknown[0]["unit"] == unknown[1]["unit"]:
        if item.price is None:
            item.price = unknown[0]["value"]
            item.price_unit = unknown[0]["unit"]
        if item.quantity is None:
            item.quantity = unknown[1]["value"]
            item.quantity_unit = unknown[1]["unit"]
        return

    if len(unknown) == 1:
        row = unknown[0]
        if item.price is None and item.quantity is not None:
            item.price = row["value"]
            item.price_unit = row["unit"]
            return
        if item.quantity is None and item.price is not None:
            item.quantity = row["value"]
            item.quantity_unit = row["unit"]
            return
        if intent == "buy" and item.quantity is None:
            item.quantity = row["value"]
            item.quantity_unit = row["unit"]
            return
        if (
            intent in {"new_listing", "update_listing"}
            and item.price is None
            and row["unit"] != "bag"
        ):
            item.price = row["value"]
            item.price_unit = row["unit"]
            return
        if intent == "new_listing" and item.quantity is None:
            item.quantity = row["value"]
            item.quantity_unit = row["unit"]


def _measure_role(text: str, span: tuple[int, int]) -> str:
    before = text[max(0, span[0] - 20) : span[0]]
    after = text[span[1] : span[1] + 20]
    # Stop at the neighbouring number so "5 ton stock" does not paint "2400 quintal".
    before = re.split(r"\d", before)[-1]
    after = re.split(r"\d", after, maxsplit=1)[0]
    before_folded = before.casefold()
    window = f"{before} {after}".casefold()
    if re.search(rf"{CURRENCY}|/|per\b|rate|bhav|भाव|रेट|रुप", before_folded):
        return "price"
    if _has_word(window, QTY_CONTEXT):
        return "qty"
    return "unknown"


def _has_word(window: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", window) for word in words)


def _mask(text: str, span: tuple[int, int]) -> str:
    start, end = span
    return text[:start] + (" " * (end - start)) + text[end:]
