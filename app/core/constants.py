"""Shared status values.

The database checks and the service layer both import these tuples, so a
status cannot be invented in only one place.
"""

LISTING_STATUSES = ("active", "removed", "expired")
ORDER_STATUSES = ("pending", "confirmed", "cancelled")
ALLOCATION_STATUSES = ("confirmed", "cancelled")
MESSAGE_PROCESSING_STATUSES = (
    "extracted",
    "needs_input",
    "awaiting_confirmation",
    "completed",
    "rejected",
    "failed",
)
MESSAGE_CONFIRMATION_STATUSES = ("pending", "confirmed", "rejected", "not_required")
INTENTS = (
    "new_listing",
    "update_listing",
    "remove_listing",
    "buy",
    "price_check",
    "unknown",
)

LISTING_ACTIVE = "active"
LISTING_REMOVED = "removed"
LISTING_EXPIRED = "expired"

ORDER_PENDING = "pending"
ORDER_CONFIRMED = "confirmed"
ORDER_CANCELLED = "cancelled"

ALLOCATION_CONFIRMED = "confirmed"

PRICE_OK = "ok"
PRICE_HIGH = "high"
PRICE_LOW = "low"
PRICE_UNKNOWN = "unknown"


def sql_in(column: str, values: tuple[str, ...]) -> str:
    """Build a CHECK expression: column IN ('a', 'b')."""
    choices = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({choices})"
