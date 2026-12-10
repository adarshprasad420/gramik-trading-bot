"""Short display strings for chat replies and the rate board."""

from decimal import Decimal


def money(value: Decimal) -> str:
    quantized = value.quantize(Decimal("0.01"))
    if quantized == quantized.to_integral():
        return str(int(quantized))
    return f"{quantized:.2f}"


def inr(value: Decimal) -> str:
    """Indian grouping for a whole-rupee total: 333350 -> 3,33,350."""
    digits = str(int(value.quantize(Decimal("1"))))
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups + [tail])


def quantity_text(quantity_kg: Decimal, package_size_kg: Decimal | None) -> str:
    if package_size_kg and package_size_kg > 0:
        bags = quantity_kg / package_size_kg
        if bags == bags.to_integral_value() and bags > 0:
            return f"{int(bags)} bag"
    amount = format(quantity_kg.quantize(Decimal("0.001")).normalize(), "f")
    return f"{amount} kg"


def plain_decimal(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.001")).normalize(), "f")


def rate_text(per_kg: Decimal, bag_kg: Decimal | None) -> str:
    """One unit for every seller of a product: its standard bag, or kg when sold loose."""
    if bag_kg:
        return f"₹{money(per_kg * bag_kg)}/bag"
    return f"₹{money(per_kg)}/kg"
