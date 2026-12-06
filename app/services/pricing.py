"""Cluster price flags and a suggested rate. Comparison is always ₹ per kg."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import MIN_PEER_LISTINGS, OUTLIER_HIGH_RATIO, OUTLIER_LOW_RATIO
from app.core.constants import LISTING_ACTIVE, PRICE_HIGH, PRICE_LOW, PRICE_OK, PRICE_UNKNOWN
from app.database.models import Listing, Vendor
from app.services.format import money


def median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    if count % 2 == 1:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def classify_price(candidate_per_kg: Decimal, peer_prices: list[Decimal]) -> str:
    """Flag a rate against other active listings in the same cluster and product.

    Two peers are required. One other listing is not a market.
    """
    if len(peer_prices) < MIN_PEER_LISTINGS:
        return PRICE_UNKNOWN
    midpoint = median(peer_prices)
    if midpoint <= 0:
        return PRICE_UNKNOWN
    ratio = candidate_per_kg / midpoint
    if ratio > OUTLIER_HIGH_RATIO:
        return PRICE_HIGH
    if ratio < OUTLIER_LOW_RATIO:
        return PRICE_LOW
    return PRICE_OK


def peer_prices(
    session: Session, product_id: int, cluster_id: int, exclude_listing_id: int | None
) -> list[Decimal]:
    rows = session.scalars(
        select(Listing)
        .join(Vendor)
        .where(
            Listing.product_id == product_id,
            Listing.status == LISTING_ACTIVE,
            Vendor.cluster_id == cluster_id,
        )
    ).all()
    return [row.normalized_price_per_kg for row in rows if row.id != exclude_listing_id]


def recompute_flags(session: Session, product_id: int, cluster_id: int) -> None:
    rows = session.scalars(
        select(Listing)
        .join(Vendor)
        .where(
            Listing.product_id == product_id,
            Listing.status == LISTING_ACTIVE,
            Vendor.cluster_id == cluster_id,
        )
    ).all()
    for listing in rows:
        others = [row.normalized_price_per_kg for row in rows if row.id != listing.id]
        listing.price_flag = classify_price(listing.normalized_price_per_kg, others)


def suggestion_line(
    session: Session,
    product_id: int,
    cluster_id: int,
    price_unit: str,
    package_size_kg: Decimal | None,
) -> str | None:
    prices = peer_prices(session, product_id, cluster_id, exclude_listing_id=None)
    if len(prices) < MIN_PEER_LISTINGS:
        return None
    midpoint = median(prices)
    if price_unit == "bag" and package_size_kg:
        shown = midpoint * package_size_kg
        return f"Cluster median ₹{money(shown)}/bag."
    if price_unit == "quintal":
        return f"Cluster median ₹{money(midpoint * Decimal('100'))}/quintal."
    if price_unit == "ton":
        return f"Cluster median ₹{money(midpoint * Decimal('1000'))}/ton."
    return f"Cluster median ₹{money(midpoint)}/kg."
