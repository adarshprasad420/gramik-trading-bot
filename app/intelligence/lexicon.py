"""Words the parser knows.

Aliases are matched longest-first with word boundaries. Spelling variants live
here so the parser itself stays a set of rules, not a list of full messages.
"""

# (alias, canonical cluster name). Canonical names match the clusters table.
LOCATION_ALIASES: tuple[tuple[str, str], ...] = (
    ("barabanki", "Barabanki"),
    ("barabaki", "Barabanki"),
    ("barabanky", "Barabanki"),
    ("bara banki", "Barabanki"),
    ("bbk", "Barabanki"),
    ("बाराबंकी", "Barabanki"),
    ("lucknow", "Lucknow"),
    ("lakhnau", "Lucknow"),
    ("lucknaw", "Lucknow"),
    ("lko", "Lucknow"),
    ("lkw", "Lucknow"),
    ("लखनऊ", "Lucknow"),
    ("sitapur", "Sitapur"),
    ("sitapurh", "Sitapur"),
    ("sita pur", "Sitapur"),
    ("सीतापुर", "Sitapur"),
    ("unnao", "Unnao"),
    ("unnau", "Unnao"),
    ("unnav", "Unnao"),
    ("उन्नाव", "Unnao"),
    ("hardoi", "Hardoi"),
    ("hardoy", "Hardoi"),
    ("हरदोई", "Hardoi"),
    ("raebareli", "Raebareli"),
    ("rae bareli", "Raebareli"),
    ("rai bareli", "Raebareli"),
    ("rbl", "Raebareli"),
    ("रायबरेली", "Raebareli"),
    ("sultanpur", "Sultanpur"),
    ("sultan pur", "Sultanpur"),
    ("सुल्तानपुर", "Sultanpur"),
)

# Longest alias must be listed so "wheat seed" wins over "wheat" and "gehu".
PRODUCT_ALIASES: tuple[tuple[str, str], ...] = (
    ("diammonium phosphate", "DAP"),
    ("di ammonium phosphate", "DAP"),
    ("डीएपी", "DAP"),
    ("डाप", "DAP"),
    ("dapp", "DAP"),
    ("dap", "DAP"),
    ("yuria", "Urea"),
    ("ureya", "Urea"),
    ("uriya", "Urea"),
    ("uria", "Urea"),
    ("यूरिया", "Urea"),
    ("urea", "Urea"),
    ("npk", "NPK"),
    ("एनपीके", "NPK"),
    ("muriate of potash", "MOP"),
    ("potash", "MOP"),
    ("पोटाश", "MOP"),
    ("mop", "MOP"),
    ("single super phosphate", "SSP"),
    ("ssp", "SSP"),
    ("zinc sulphate", "Zinc"),
    ("zinc sulfate", "Zinc"),
    ("जिंक", "Zinc"),
    ("zink", "Zinc"),
    ("zinc", "Zinc"),
    ("wheat seed", "Wheat Seed"),
    ("गेहूँ", "Wheat Seed"),
    ("गेहूं", "Wheat Seed"),
    ("gehun", "Wheat Seed"),
    ("gehhu", "Wheat Seed"),
    ("gehu", "Wheat Seed"),
    ("gahu", "Wheat Seed"),
    ("wheat", "Wheat Seed"),
    ("paddy seed", "Paddy Seed"),
    ("धान", "Paddy Seed"),
    ("dhan", "Paddy Seed"),
    ("paddy", "Paddy Seed"),
    ("glyphosate", "Glyphosate"),
    ("glyfosate", "Glyphosate"),
    ("glyphosat", "Glyphosate"),
    ("weedicide", "Glyphosate"),
)

# Default bag weight when a sender says "bag" and does not give kilograms.
# Urea in this market is packed in 45 kg bags. DAP is 50 kg. The bot repeats
# the assumption before anything is published.
DEFAULT_BAG_KG: dict[str, str] = {
    "DAP": "50",
    "Urea": "45",
    "NPK": "50",
    "MOP": "50",
    "SSP": "50",
    "Zinc": "25",
    "Wheat Seed": "40",
    "Paddy Seed": "30",
    "Glyphosate": "1",
}

BAG = r"(?:bags?|bori|boriyan|boriya|katta|kattas?|बैग|बोरी|बोरियां)"
KG = r"(?:kilograms?|kgs?|kilo|किलो)"
QTL = r"(?:quintals?|qtl|quintel|quantal|kuantal|क्विंटल)"
TON = r"(?:tonnes?|tons?|mt|टन)"
UNIT = rf"(?:{BAG}|{KG}|{QTL}|{TON})"
CURRENCY = r"(?:₹|rs\.?|inr|rupees?|rupaye?|rupaya|रुपये|रुपए|रुपया)"


def resolve_name(text: str | None, aliases: tuple[tuple[str, str], ...]) -> str | None:
    """Map a messy phrase onto one canonical name. Longest alias wins."""
    if not text:
        return None
    folded = text.casefold()
    best: tuple[int, str] | None = None
    for alias, canonical in aliases:
        token = alias.casefold()
        if token in folded and (best is None or len(token) > best[0]):
            best = (len(token), canonical)
    return None if best is None else best[1]


def resolve_product(text: str | None) -> str | None:
    return resolve_name(text, PRODUCT_ALIASES)


def resolve_location(text: str | None) -> str | None:
    return resolve_name(text, LOCATION_ALIASES)


QTY_CONTEXT = (
    "stock",
    "available",
    "availble",
    "avalable",
    "paas",
    "quantity",
    "qty",
    "chahiye",
    "chahie",
    "chaiye",
    "chaahiye",
    "chahye",
    "चाहिए",
    "hai",
    "है",
    "स्टॉक",
    "उपलब्ध",
    "want",
    "need",
    "required",
    "buy",
)
