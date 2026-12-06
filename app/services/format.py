"""Short display strings for chat replies and the rate board."""

from decimal import Decimal


def money(value: Decimal) -> str:
    quantized = value.quantize(Decimal("0.01"))
    if quantized == quantized.to_integral():
        return str(int(quantized))
    return f"{quantized:.2f}"


def quantity_text(quantity_kg: Decimal, package_size_kg: Decimal | None) -> str:
    if package_size_kg and package_size_kg > 0:
        bags = quantity_kg / package_size_kg
        if bags == bags.to_integral_value() and bags > 0:
            return f"{int(bags)} bag"
    amount = format(quantity_kg.quantize(Decimal("0.001")).normalize(), "f")
    return f"{amount} kg"


def plain_decimal(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.001")).normalize(), "f")
