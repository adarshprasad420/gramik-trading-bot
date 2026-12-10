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
    """Other sellers' ₹/kg for the product in the cluster.

    A district with fewer than two other sellers is no market to judge by, so the rate is
    then compared with every district: ₹40/kg DAP alone in Barabanki is still far too high.
    """
    rows = _active(session, product_id)
    local = [
        row.normalized_price_per_kg
        for row in rows
        if row.vendor.cluster_id == cluster_id and row.id != exclude_listing_id
    ]
    if len(local) >= MIN_PEER_LISTINGS:
        return local
    return [row.normalized_price_per_kg for row in rows if row.id != exclude_listing_id]


def _active(session: Session, product_id: int) -> list[Listing]:
    return list(
        session.scalars(
            select(Listing)
            .join(Vendor)
            .where(Listing.product_id == product_id, Listing.status == LISTING_ACTIVE)
        ).all()
    )


def recompute_flags(session: Session, product_id: int, cluster_id: int | None = None) -> None:
    """Re-flag every active listing of the product; one district's change can move another's."""
    for listing in _active(session, product_id):
        others = peer_prices(session, product_id, listing.vendor.cluster_id, listing.id)
        listing.price_flag = classify_price(listing.normalized_price_per_kg, others)


def suggestion_line(
    session: Session,
    product_id: int,
    cluster_id: int,
    price_unit: str,
    package_size_kg: Decimal | None,
    exclude_listing_id: int | None = None,
) -> str | None:
    """The middle rate of the other sellers.

    The seller's own listing is left out, and so is any rate flagged HIGH or LOW: one seller
    at ₹2000 must not pull the suggestion for a ₹1350 product up to ₹1665.
    """
    fair = [
        row
        for row in _active(session, product_id)
        if row.id != exclude_listing_id and row.price_flag not in {PRICE_HIGH, PRICE_LOW}
    ]
    local = [row for row in fair if row.vendor.cluster_id == cluster_id]
    near = len(local) >= MIN_PEER_LISTINGS
    prices = [row.normalized_price_per_kg for row in (local if near else fair)]
    if len(prices) < MIN_PEER_LISTINGS:
        return None
    label = "Cluster median" if near else "Median, all districts"
    midpoint = median(prices)
    if price_unit == "bag" and package_size_kg:
        shown = midpoint * package_size_kg
        return f"{label} ₹{money(shown)}/bag."
    if price_unit == "quintal":
        return f"{label} ₹{money(midpoint * Decimal('100'))}/quintal."
    if price_unit == "ton":
        return f"{label} ₹{money(midpoint * Decimal('1000'))}/ton."
    return f"{label} ₹{money(midpoint)}/kg."
