"""Listing writes and stock changes. Every publish happens after a human Haan."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import LISTING_TTL_DAYS
from app.core.constants import (
    ALLOCATION_CONFIRMED,
    EVENT_EXPIRED,
    EVENT_LISTED,
    EVENT_REMOVED,
    EVENT_SOLD,
    EVENT_UPDATED,
    LISTING_ACTIVE,
    LISTING_EXPIRED,
    LISTING_REMOVED,
    ORDER_CONFIRMED,
)
from app.core.errors import CatalogueError, InsufficientStockError
from app.database.models import (
    Cluster,
    Listing,
    ListingEvent,
    Order,
    OrderAllocation,
    Product,
    Vendor,
)
from app.intelligence.units import price_per_kg
from app.services.pricing import recompute_flags


def _as_utc(value: datetime) -> datetime:
    """SQLite gives back naive timestamps. Treat those as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def log_event(
    session: Session,
    listing: Listing,
    kind: str,
    *,
    old_price_per_kg: Decimal | None = None,
    old_quantity_kg: Decimal | None = None,
    order_id: int | None = None,
) -> ListingEvent:
    """Write down one change. The "new" side is read from the listing as it is now."""
    gone = kind in {EVENT_REMOVED, EVENT_EXPIRED}
    event = ListingEvent(
        listing_id=listing.id,
        vendor_id=listing.vendor_id,
        product_id=listing.product_id,
        cluster_id=listing.vendor.cluster_id,
        kind=kind,
        old_price_per_kg=old_price_per_kg,
        new_price_per_kg=None if gone else listing.normalized_price_per_kg,
        old_quantity_kg=old_quantity_kg,
        new_quantity_kg=None if gone else listing.quantity_available_kg,
        package_size_kg=listing.package_size_kg,
        order_id=order_id,
    )
    session.add(event)
    return event


def expire_stale(session: Session, now: datetime | None = None) -> int:
    moment = now or datetime.now(UTC)
    rows = session.scalars(
        select(Listing).where(
            Listing.status == LISTING_ACTIVE,
            Listing.expires_at <= moment,
        )
    ).all()
    for listing in rows:
        listing.status = LISTING_EXPIRED
        log_event(
            session,
            listing,
            EVENT_EXPIRED,
            old_price_per_kg=listing.normalized_price_per_kg,
            old_quantity_kg=listing.quantity_available_kg,
        )
    return len(rows)


def get_cluster(session: Session, name: str) -> Cluster:
    cluster = session.scalar(select(Cluster).where(Cluster.name == name))
    if cluster is None:
        raise CatalogueError(f"Unknown cluster: {name}")
    return cluster


def get_product(session: Session, name: str) -> Product:
    product = session.scalar(select(Product).where(Product.canonical_name == name))
    if product is None:
        raise CatalogueError(name)
    return product


def ensure_vendor(session: Session, *, name: str, phone: str, cluster_name: str) -> Vendor:
    cluster = get_cluster(session, cluster_name)
    vendor = session.scalar(select(Vendor).where(Vendor.phone == phone))
    if vendor is None:
        vendor = Vendor(
            name=name,
            phone=phone,
            location_text=cluster_name,
            cluster_id=cluster.id,
        )
        session.add(vendor)
        session.flush()
        return vendor
    vendor.name = name
    vendor.cluster_id = cluster.id
    vendor.location_text = cluster_name
    vendor.is_active = True
    return vendor


def find_listing(session: Session, vendor_id: int, product_id: int) -> Listing | None:
    return session.scalar(
        select(Listing).where(
            Listing.vendor_id == vendor_id,
            Listing.product_id == product_id,
        )
    )


def active_listings_for_vendor(session: Session, vendor_id: int) -> list[Listing]:
    expire_stale(session)
    return session.scalars(
        select(Listing).where(
            Listing.vendor_id == vendor_id,
            Listing.status == LISTING_ACTIVE,
        )
    ).all()


def save_listing(
    session: Session,
    vendor: Vendor,
    *,
    product_name: str,
    price: Decimal,
    price_unit: str,
    package_size_kg: Decimal | None,
    quantity_kg: Decimal | None,
    keep_quantity: bool,
) -> Listing:
    """Create or rewrite the one listing this vendor may hold for the product."""
    if vendor.cluster_id is None:
        raise CatalogueError("Vendor has no cluster")
    product = get_product(session, product_name)
    per_kg = price_per_kg(price, price_unit, package_size_kg, product.canonical_name)
    if per_kg is None or per_kg <= 0 or price <= 0:
        raise CatalogueError("Price could not be converted to ₹/kg")

    listing = find_listing(session, vendor.id, product.id)
    expires_at = datetime.now(UTC) + timedelta(days=LISTING_TTL_DAYS)
    # What the board showed before this write; None when the listing was not on it.
    before = None
    if listing is not None and listing.status == LISTING_ACTIVE:
        before = (listing.normalized_price_per_kg, listing.quantity_available_kg)
    if listing is None:
        if quantity_kg is None or quantity_kg <= 0:
            raise CatalogueError("Stock is required for a new listing")
        listing = Listing(
            vendor_id=vendor.id,
            product_id=product.id,
            price=price,
            price_unit=price_unit,
            package_size_kg=package_size_kg,
            quantity_available_kg=quantity_kg,
            normalized_price_per_kg=per_kg,
            status=LISTING_ACTIVE,
            price_flag="unknown",
            expires_at=expires_at,
        )
        session.add(listing)
    else:
        listing.price = price
        listing.price_unit = price_unit
        listing.package_size_kg = package_size_kg
        listing.normalized_price_per_kg = per_kg
        listing.status = LISTING_ACTIVE
        listing.expires_at = expires_at
        if not keep_quantity:
            if quantity_kg is None or quantity_kg < 0:
                raise CatalogueError("Stock is required")
            listing.quantity_available_kg = quantity_kg
    session.flush()
    if before is None:
        log_event(session, listing, EVENT_LISTED)
    elif before != (listing.normalized_price_per_kg, listing.quantity_available_kg):
        log_event(
            session, listing, EVENT_UPDATED, old_price_per_kg=before[0], old_quantity_kg=before[1]
        )
    recompute_flags(session, product.id, vendor.cluster_id)
    return listing


def remove_listing(session: Session, vendor: Vendor, product_name: str) -> Listing | None:
    product = get_product(session, product_name)
    listing = find_listing(session, vendor.id, product.id)
    if listing is None or listing.status == LISTING_REMOVED:
        return None
    if listing.status == LISTING_ACTIVE:
        log_event(
            session,
            listing,
            EVENT_REMOVED,
            old_price_per_kg=listing.normalized_price_per_kg,
            old_quantity_kg=listing.quantity_available_kg,
        )
    listing.status = LISTING_REMOVED
    if vendor.cluster_id is not None:
        recompute_flags(session, product.id, vendor.cluster_id)
    return listing


def visible_listings(session: Session, cluster_name: str | None = None) -> list[Listing]:
    """Active, unexpired offers with stock. This is the rate board."""
    expire_stale(session)
    now = datetime.now(UTC)
    query = (
        select(Listing)
        .join(Listing.vendor)
        .join(Vendor.cluster)
        .join(Listing.product)
        .where(
            Listing.status == LISTING_ACTIVE,
            Listing.quantity_available_kg > 0,
            Listing.expires_at > now,
        )
        .options(
            selectinload(Listing.vendor).selectinload(Vendor.cluster),
            selectinload(Listing.product),
        )
        .order_by(Product.canonical_name, Listing.normalized_price_per_kg)
    )
    if cluster_name:
        query = query.where(Cluster.name == cluster_name)
    return session.scalars(query).all()


def sold_out_listings(session: Session, cluster_name: str | None = None) -> list[Listing]:
    """Live listings whose stock was all bought. Shown on the board, never offered to buyers."""
    now = datetime.now(UTC)
    query = (
        select(Listing)
        .join(Listing.vendor)
        .join(Vendor.cluster)
        .join(Listing.product)
        .where(
            Listing.status == LISTING_ACTIVE,
            Listing.quantity_available_kg <= 0,
            Listing.expires_at > now,
        )
        .options(
            selectinload(Listing.vendor).selectinload(Vendor.cluster),
            selectinload(Listing.product),
        )
        .order_by(Product.canonical_name)
    )
    if cluster_name:
        query = query.where(Cluster.name == cluster_name)
    return session.scalars(query).all()


def confirm_purchase(
    session: Session,
    *,
    buyer_name: str,
    buyer_phone: str,
    buyer_location: str,
    cluster_id: int,
    product_id: int,
    requested_kg: Decimal,
    legs: list[dict],
) -> Order:
    """Write the order, the allocations, and the stock cut in one savepoint."""
    if requested_kg <= 0:
        raise CatalogueError("Quantity must be positive")
    if not legs:
        raise InsufficientStockError("No stock to allocate")

    with session.begin_nested():
        order = Order(
            buyer_name=buyer_name,
            buyer_phone=buyer_phone,
            buyer_location=buyer_location,
            cluster_id=cluster_id,
            product_id=product_id,
            requested_quantity_kg=requested_kg,
            status=ORDER_CONFIRMED,
        )
        session.add(order)
        session.flush()
        now = datetime.now(UTC)
        for leg in legs:
            listing = session.get(Listing, leg["listing_id"])
            quantity = Decimal(leg["quantity_kg"])
            if (
                listing is None
                or listing.status != LISTING_ACTIVE
                or _as_utc(listing.expires_at) <= now
                or listing.quantity_available_kg < quantity
                or quantity <= 0
            ):
                raise InsufficientStockError("Stock changed before confirmation")
            had = listing.quantity_available_kg
            listing.quantity_available_kg -= quantity
            log_event(
                session,
                listing,
                EVENT_SOLD,
                old_price_per_kg=listing.normalized_price_per_kg,
                old_quantity_kg=had,
                order_id=order.id,
            )
            session.add(
                OrderAllocation(
                    order_id=order.id,
                    listing_id=listing.id,
                    allocated_quantity_kg=quantity,
                    agreed_price_per_kg=listing.normalized_price_per_kg,
                    status=ALLOCATION_CONFIRMED,
                )
            )
        session.flush()
    return order
