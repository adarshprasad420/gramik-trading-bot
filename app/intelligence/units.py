"""Convert bag, quintal, and tonne quantities into kilograms, and prices into ₹/kg."""

from decimal import Decimal

from app.intelligence.lexicon import DEFAULT_BAG_KG

QUINTAL_KG = Decimal("100")
TON_KG = Decimal("1000")


def unit_name(raw: str | None) -> str | None:
    if raw is None:
        return None
    token = raw.casefold()
    if token in {
        "bag",
        "bags",
        "bori",
        "boriyan",
        "boriya",
        "katta",
        "kattas",
        "bora",
        "nag",
        "बैग",
        "बोरी",
        "बोरियां",
    }:
        return "bag"
    if token in {"kg", "kgs", "kilo", "kilogram", "kilograms", "किलो"}:
        return "kg"
    if token in {
        "quintal",
        "quintals",
        "qtl",
        "quintel",
        "quantal",
        "kuantal",
        "kunttal",
        "kuntal",
        "क्विंटल",
    }:
        return "quintal"
    if token in {"ton", "tons", "tonne", "tonnes", "mt", "टन"}:
        return "ton"
    return None


def default_bag_kg(product: str | None) -> Decimal | None:
    if product is None or product not in DEFAULT_BAG_KG:
        return None
    return Decimal(DEFAULT_BAG_KG[product])


def quantity_to_kg(
    quantity: Decimal | None,
    quantity_unit: str | None,
    package_size_kg: Decimal | None,
    product: str | None,
) -> Decimal | None:
    if quantity is None:
        return None
    unit = quantity_unit or "kg"
    if unit == "kg":
        return quantity
    if unit == "quintal":
        return quantity * QUINTAL_KG
    if unit == "ton":
        return quantity * TON_KG
    if unit == "bag":
        size = package_size_kg or default_bag_kg(product)
        if size is None:
            return None
        return quantity * size
    return None


def price_per_kg(
    price: Decimal | None,
    price_unit: str | None,
    package_size_kg: Decimal | None,
    product: str | None,
) -> Decimal | None:
    if price is None:
        return None
    unit = price_unit or "kg"
    if unit == "kg":
        per_kg = price
    elif unit == "quintal":
        per_kg = price / QUINTAL_KG
    elif unit == "ton":
        per_kg = price / TON_KG
    elif unit == "bag":
        size = package_size_kg or default_bag_kg(product)
        if size is None or size == 0:
            return None
        per_kg = price / size
    else:
        return None
    return per_kg.quantize(Decimal("0.0001"))
