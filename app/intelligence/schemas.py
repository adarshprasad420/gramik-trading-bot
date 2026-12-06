"""The structured result of reading one message. No database types here."""

from decimal import Decimal

from pydantic import BaseModel, Field


class ExtractedItem(BaseModel):
    product: str | None = None
    price: Decimal | None = None
    price_unit: str | None = None
    package_size_kg: Decimal | None = None
    quantity: Decimal | None = None
    quantity_unit: str | None = None

    def has_commercial_value(self) -> bool:
        return any(
            value is not None
            for value in (
                self.price,
                self.quantity,
                self.package_size_kg,
                self.product,
            )
        )


class Extraction(BaseModel):
    intent: str
    language: str
    location: str | None = None
    sender_name: str | None = None
    items: list[ExtractedItem] = Field(default_factory=list)
    # 1, 2 or 3 when the message picks one of the numbered offers the bot just sent.
    option: int | None = None
    raw_text: str
