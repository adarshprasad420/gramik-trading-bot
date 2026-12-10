"""What the live screens show, as plain rows. No Streamlit here, so every number is testable.

Sellers of a product are compared in one unit: its standard bag (DAP 50 kg, urea 45 kg), or
kg for goods sold loose. A seller who quoted per kg sits in the same column as the rest.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.constants import (
    EVENT_EXPIRED,
    EVENT_LISTED,
    EVENT_REMOVED,
    EVENT_SOLD,
    EVENT_UPDATED,
    PRICE_HIGH,
    PRICE_LOW,
    PRICE_OK,
    PRICE_UNKNOWN,
)
from app.database.models import Listing, ListingEvent, Order, OrderAllocation, Vendor
from app.intelligence.units import default_bag_kg
from app.services.alerts import waiting_interests
from app.services.format import inr, money, quantity_text, rate_text
from app.services.inventory import sold_out_listings, visible_listings

_FLAGS = {PRICE_HIGH: "HIGH", PRICE_LOW: "LOW"}


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def ago(moment: datetime | None, now: datetime | None = None) -> str:
    """ "just now", "20 s ago", "3 min ago". Coarse, so the screen is not redrawn every tick."""
    if moment is None:
        return ""
    seconds = int(((now or datetime.now(UTC)) - _as_utc(moment)).total_seconds())
    if seconds < 10:
        return "just now"
    if seconds < 60:
        return f"{seconds // 10 * 10} s ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


# ---------------------------------------------------------------- one change, in words


def _repriced(event: ListingEvent) -> bool:
    return (
        event.old_price_per_kg is not None
        and event.new_price_per_kg is not None
        and event.old_price_per_kg != event.new_price_per_kg
    )


def _step(event: ListingEvent) -> str:
    """ "↓ ₹20": how far the rate moved, in the product's bag unit."""
    bag = default_bag_kg(event.product.canonical_name) or Decimal("1")
    change = (event.new_price_per_kg - event.old_price_per_kg) * bag
    return f"{'↓' if change < 0 else '↑'} ₹{money(abs(change))}"


def describe(event: ListingEvent) -> str:
    """The change as one line for the feed: what it was, what it is."""
    name = event.product.canonical_name
    bag = default_bag_kg(name)
    size = event.package_size_kg or bag

    def stock(kg: Decimal | None) -> str:
        return "0" if not kg or kg <= 0 else quantity_text(kg, size)

    if event.kind == EVENT_LISTED:
        return f"Listed {stock(event.new_quantity_kg)} at {rate_text(event.new_price_per_kg, bag)}"
    if event.kind == EVENT_SOLD:
        sold = (event.old_quantity_kg or Decimal("0")) - (event.new_quantity_kg or Decimal("0"))
        left = event.new_quantity_kg or Decimal("0")
        rest = "sold out" if left <= 0 else f"{stock(left)} left"
        return f"Sold {stock(sold)}, {rest}"
    if event.kind == EVENT_REMOVED:
        return (
            f"Removed ({stock(event.old_quantity_kg)} at {rate_text(event.old_price_per_kg, bag)})"
        )
    if event.kind == EVENT_EXPIRED:
        return f"Expired, not refreshed in 7 days ({rate_text(event.old_price_per_kg, bag)})"
    parts = []
    if _repriced(event):
        old = rate_text(event.old_price_per_kg, bag).split("/")[0]
        parts.append(f"Rate {old} → {rate_text(event.new_price_per_kg, bag)} ({_step(event)})")
    if event.old_quantity_kg != event.new_quantity_kg:
        parts.append(f"Stock {stock(event.old_quantity_kg)} → {stock(event.new_quantity_kg)}")
    return ", ".join(parts)


def short(event: ListingEvent, now: datetime | None = None) -> str:
    """The same change in a table cell: "↓ ₹20 · 20 s ago"."""
    if event.kind == EVENT_UPDATED and _repriced(event):
        what = _step(event)
    elif event.kind == EVENT_UPDATED:
        what = "stock changed"
    elif event.kind == EVENT_SOLD:
        what = "sold"
    else:
        what = event.kind
    return f"{what} · {ago(event.created_at, now)}"


def _told(event: ListingEvent) -> str:
    people = event.notified or []
    groups = []
    for role, word in (("seller", "sellers"), ("buyer", "buyers")):
        names = [row["name"] for row in people if row.get("role") == role]
        if names:
            groups.append(f"{', '.join(names)} ({word if len(names) > 1 else role})")
    return "; ".join(groups)


# ---------------------------------------------------------------- the feed


def latest_event_id(session: Session) -> int:
    return session.scalar(select(func.max(ListingEvent.id))) or 0


def feed(session: Session, limit: int = 40, after_id: int = 0) -> list[dict]:
    """The newest changes first. `after_id` gives only what arrived since the last look."""
    events = session.scalars(
        select(ListingEvent)
        .where(ListingEvent.id > after_id)
        .options(
            selectinload(ListingEvent.vendor),
            selectinload(ListingEvent.product),
            selectinload(ListingEvent.cluster),
        )
        .order_by(ListingEvent.id.desc())
        .limit(limit)
    ).all()
    now = datetime.now(UTC)
    return [
        {
            "id": event.id,
            "When": ago(event.created_at, now),
            "Seller": event.vendor.name,
            "District": event.cluster.name if event.cluster is not None else "",
            "Product": event.product.canonical_name,
            "Change": describe(event),
            "Alert sent to": _told(event),
        }
        for event in events
    ]


def last_changes(session: Session) -> dict[int, ListingEvent]:
    """The most recent event of every listing: the board's "Last change" column."""
    newest = select(func.max(ListingEvent.id)).group_by(ListingEvent.listing_id)
    events = session.scalars(
        select(ListingEvent)
        .where(ListingEvent.id.in_(newest))
        .options(selectinload(ListingEvent.product))
    ).all()
    return {event.listing_id: event for event in events}


# ---------------------------------------------------------------- one product: the ladder


def products_on_board(session: Session) -> list[str]:
    names = {row.product.canonical_name for row in visible_listings(session)}
    names |= {row.product.canonical_name for row in sold_out_listings(session)}
    return sorted(names)


def ladder(session: Session, product: str, district: str | None = None) -> list[dict]:
    """Every seller of the product, cheapest first, with the gap to the lowest rate."""
    rows = [
        row for row in visible_listings(session, district) if row.product.canonical_name == product
    ]
    bag = default_bag_kg(product)
    changes = last_changes(session)
    now = datetime.now(UTC)
    lowest = min((row.normalized_price_per_kg for row in rows), default=Decimal("0"))
    out = []
    for row in rows:
        gap = (row.normalized_price_per_kg - lowest) * (bag or Decimal("1"))
        cheaper = sum(
            1 for other in rows if other.normalized_price_per_kg < row.normalized_price_per_kg
        )
        event = changes.get(row.id)
        out.append(
            {
                "#": 1 + cheaper,
                "Seller": row.vendor.name,
                "District": row.vendor.cluster.name,
                "Rate": rate_text(row.normalized_price_per_kg, bag),
                "Above lowest": "lowest" if gap == 0 else f"+₹{money(gap)}",
                "Stock": quantity_text(row.quantity_available_kg, row.package_size_kg or bag),
                "Last change": "" if event is None else short(event, now),
                "Flag": _FLAGS.get(row.price_flag, ""),
            }
        )
    for row in sold_out_listings(session, district):
        if row.product.canonical_name != product:
            continue
        event = changes.get(row.id)
        out.append(
            {
                "#": None,
                "Seller": row.vendor.name,
                "District": row.vendor.cluster.name,
                "Rate": rate_text(row.normalized_price_per_kg, bag),
                "Above lowest": "",
                "Stock": "0 (sold out)",
                "Last change": "" if event is None else short(event, now),
                "Flag": "",
            }
        )
    return out


def spread(session: Session, product: str, district: str | None = None) -> dict | None:
    """Lowest, highest and the gap between them, leaving out rates flagged HIGH or LOW."""
    bag = default_bag_kg(product)
    rates = [
        row.normalized_price_per_kg
        for row in visible_listings(session, district)
        if row.product.canonical_name == product and row.price_flag in {PRICE_OK, PRICE_UNKNOWN}
    ]
    if not rates:
        return None
    return {
        "sellers": len(rates),
        "lowest": rate_text(min(rates), bag),
        "highest": rate_text(max(rates), bag),
        "gap": f"₹{money((max(rates) - min(rates)) * (bag or Decimal('1')))}",
    }


def rate_history(session: Session, product: str, district: str | None = None) -> list[dict]:
    """Points for the rate chart: one per change, per seller, in ₹ per bag.

    Flagged rates are left out, or one ₹2000 outlier flattens a ₹30 contest into a line.
    A seller's line ends where the listing left the board.
    """
    bag = default_bag_kg(product) or Decimal("1")
    shown = {
        row.id: row
        for row in visible_listings(session, district)
        if row.product.canonical_name == product and row.price_flag in {PRICE_OK, PRICE_UNKNOWN}
    }
    if not shown:
        return []
    events = session.scalars(
        select(ListingEvent)
        .where(ListingEvent.listing_id.in_(shown), ListingEvent.new_price_per_kg.is_not(None))
        .order_by(ListingEvent.id)
    ).all()
    points = []
    last: dict[int, Decimal] = {}
    for event in events:
        if last.get(event.listing_id) == event.new_price_per_kg:
            continue  # a stock change: the rate did not move
        last[event.listing_id] = event.new_price_per_kg
        points.append(
            {
                "time": _as_utc(event.created_at),
                "seller": shown[event.listing_id].vendor.name,
                "seller_id": shown[event.listing_id].vendor_id,
                "rate": float(event.new_price_per_kg * bag),
                "change": True,
            }
        )
    # Carry every line to the present. Rounded to the minute so the chart is not redrawn
    # on every refresh.
    now = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for row in shown.values():
        points.append(
            {
                "time": now,
                "seller": row.vendor.name,
                "seller_id": row.vendor_id,
                "rate": float(row.normalized_price_per_kg * bag),
                "change": False,
            }
        )
    return points


# ---------------------------------------------------------------- the whole market


def overview(session: Session) -> list[dict]:
    """One row per product per district: how many sellers, the range of rates, the stock."""
    groups: dict[tuple[str, str], list[Listing]] = {}
    for row in visible_listings(session):
        groups.setdefault((row.product.canonical_name, row.vendor.cluster.name), []).append(row)
    changes = last_changes(session)
    now = datetime.now(UTC)
    out = []
    for (product, district), rows in sorted(groups.items()):
        bag = default_bag_kg(product)
        # Flagged rates are counted in their own column, not in the range.
        fair = [row for row in rows if row.price_flag not in _FLAGS] or rows
        rates = [row.normalized_price_per_kg for row in fair]
        newest = max(
            (changes[row.id] for row in rows if row.id in changes),
            key=lambda event: event.id,
            default=None,
        )
        out.append(
            {
                "Product": product,
                "District": district,
                "Sellers": len(rows),
                "Lowest": rate_text(min(rates), bag),
                "Middle": rate_text(Decimal(str(median(rates))), bag),
                "Highest": rate_text(max(rates), bag),
                "Gap": f"₹{money((max(rates) - min(rates)) * (bag or Decimal('1')))}",
                "Stock": quantity_text(sum(row.quantity_available_kg for row in rows), bag),
                "Flagged": sum(1 for row in rows if row.price_flag in _FLAGS),
                "Last change": "" if newest is None else ago(newest.created_at, now),
            }
        )
    return out


def numbers(session: Session) -> dict[str, str]:
    """The headline figures at the top of the Gramik screen."""
    live = visible_listings(session)
    hour_ago = datetime.now(UTC) - timedelta(hours=1)
    day_ago = datetime.now(UTC) - timedelta(hours=24)
    recent = session.scalars(
        select(ListingEvent).where(
            ListingEvent.kind == EVENT_UPDATED, ListingEvent.created_at >= hour_ago
        )
    ).all()
    deals = session.scalars(
        select(OrderAllocation)
        .join(Order)
        .where(Order.created_at >= day_ago)
        .options(selectinload(OrderAllocation.order))
    ).all()
    value = sum(
        (row.allocated_quantity_kg * row.agreed_price_per_kg for row in deals), Decimal("0")
    )
    return {
        "Sellers live": str(len({row.vendor_id for row in live})),
        "Listings live": str(len(live)),
        "Sold out": str(len(sold_out_listings(session))),
        "Rate changes (1 h)": str(sum(1 for event in recent if _repriced(event))),
        "Deals (24 h)": f"{len({row.order_id for row in deals})} · ₹{inr(value)}",
        "Buyers waiting": str(len(waiting_interests(session))),
    }


def waiting(session: Session) -> list[dict]:
    """Buyers who asked and have not bought: demand Gramik can see before it becomes a deal."""
    live = visible_listings(session)
    now = datetime.now(UTC)
    out = []
    for row in waiting_interests(session):
        name = row.product.canonical_name
        bag = default_bag_kg(name)
        rates = [item.normalized_price_per_kg for item in live if item.product_id == row.product_id]
        out.append(
            {
                "Buyer": row.buyer_name or row.buyer_phone,
                "District": row.district,
                "Product": name,
                "Wants": quantity_text(row.quantity_kg, bag)
                if row.quantity_kg
                else "asked the rate",
                "Lowest rate now": rate_text(min(rates), bag) if rates else "no seller",
                "Asked": ago(row.asked_at, now),
            }
        )
    return out


def seller_slots(session: Session, product: str) -> dict[str, int]:
    """A fixed colour slot per seller of the product, by who listed first.

    The slot follows the seller, never the rank, so a filter or a price cut does not repaint him.
    """
    vendors = session.scalars(
        select(Vendor)
        .join(Listing)
        .where(Listing.product.has(canonical_name=product))
        .order_by(Vendor.id)
    ).all()
    return {vendor.name: index for index, vendor in enumerate(vendors)}
