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

# What happened to a listing. Every change is one row in listing_events.
EVENT_LISTED = "listed"  # new on the board, or back after being removed or expired
EVENT_UPDATED = "updated"  # the seller changed the rate, the stock, or both
EVENT_SOLD = "sold"  # a confirmed deal cut the stock
EVENT_REMOVED = "removed"
EVENT_EXPIRED = "expired"
EVENT_KINDS = (EVENT_LISTED, EVENT_UPDATED, EVENT_SOLD, EVENT_REMOVED, EVENT_EXPIRED)

LISTING_ACTIVE = "active"
LISTING_REMOVED = "removed"
LISTING_EXPIRED = "expired"

ORDER_CONFIRMED = "confirmed"

ALLOCATION_CONFIRMED = "confirmed"

PRICE_OK = "ok"
PRICE_HIGH = "high"
PRICE_LOW = "low"
PRICE_UNKNOWN = "unknown"


def sql_in(column: str, values: tuple[str, ...]) -> str:
    """Build a CHECK expression: column IN ('a', 'b')."""
    choices = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({choices})"
