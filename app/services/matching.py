"""Best three offers, a split fill, and the nearest cluster that actually has stock.

Ranking is landed cost per kg: the vendor's price plus freight to the buyer's district.
Price and distance become one rupee number, so there are no weights to defend.
Stock breaks ties (a vendor who can fill the order wins), then the older listing.
The split fills from the same order, so the top option is always the first leg.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import FREIGHT_RS_PER_KG_KM
from app.core.constants import LISTING_ACTIVE
from app.database.models import Cluster, Listing, Product, Vendor
from app.services.geo import distance_km
from app.services.inventory import expire_stale


@dataclass
class RankedOffer:
    listing: Listing
    distance_km: float
    landed_per_kg: Decimal
    same_cluster: bool

    @property
    def freight_per_kg(self) -> Decimal:
        return self.landed_per_kg - self.listing.normalized_price_per_kg


@dataclass
class SplitLeg:
    listing: Listing
    quantity_kg: Decimal
    distance_km: float


@dataclass
class MatchResult:
    product: Product
    buyer_cluster: Cluster
    requested_kg: Decimal
    options: list[RankedOffer]
    plan: list[SplitLeg]
    covered_kg: Decimal
    local_available: bool
    nearest_cluster: Cluster | None
    nearest_distance_km: float | None


def load_available(session: Session, product_id: int) -> list[Listing]:
    expire_stale(session)
    now = datetime.now(UTC)
    return session.scalars(
        select(Listing)
        .join(Listing.vendor)
        .where(
            Listing.product_id == product_id,
            Listing.status == LISTING_ACTIVE,
            Listing.quantity_available_kg > 0,
            Listing.expires_at > now,
        )
        .options(
            selectinload(Listing.vendor).selectinload(Vendor.cluster), selectinload(Listing.product)
        )
    ).all()


def match_product(
    session: Session,
    *,
    product: Product,
    buyer_cluster: Cluster,
    requested_kg: Decimal,
    exclude_phone: str | None = None,
) -> MatchResult:
    """exclude_phone drops the buyer's own listings, so nobody is offered his own stock."""
    listings = [
        listing
        for listing in load_available(session, product.id)
        if listing.vendor.cluster is not None and listing.vendor.phone != exclude_phone
    ]
    return _match_loaded(listings, product, buyer_cluster, requested_kg)


def _match_loaded(
    listings: list[Listing],
    product: Product,
    buyer_cluster: Cluster,
    requested_kg: Decimal,
) -> MatchResult:
    located = []
    for listing in listings:
        cluster = listing.vendor.cluster
        assert cluster is not None
        located.append(
            (listing, distance_km(buyer_cluster, cluster), cluster.id == buyer_cluster.id)
        )

    local_available = any(same for _, _, same in located)
    nearest_cluster, nearest_distance = _nearest_other(located, buyer_cluster)
    ranked = _rank(located, requested_kg)
    options = ranked[:3]
    plan = _split(ranked, requested_kg)
    covered = sum((leg.quantity_kg for leg in plan), Decimal("0"))
    return MatchResult(
        product=product,
        buyer_cluster=buyer_cluster,
        requested_kg=requested_kg,
        options=options,
        plan=plan,
        covered_kg=covered,
        local_available=local_available,
        nearest_cluster=nearest_cluster,
        nearest_distance_km=nearest_distance,
    )


def _nearest_other(
    located: list[tuple[Listing, float, bool]],
    buyer_cluster: Cluster,
) -> tuple[Cluster | None, float | None]:
    best: tuple[Cluster, float] | None = None
    for listing, distance, same in located:
        if same:
            continue
        cluster = listing.vendor.cluster
        assert cluster is not None
        if best is None or distance < best[1]:
            best = (cluster, distance)
    if best is None:
        return None, None
    return best


def landed_per_kg(listing: Listing, distance: float) -> Decimal:
    freight = FREIGHT_RS_PER_KG_KM * Decimal(str(round(distance, 1)))
    return (listing.normalized_price_per_kg + freight).quantize(Decimal("0.0001"))


def _rank(located: list[tuple[Listing, float, bool]], requested_kg: Decimal) -> list[RankedOffer]:
    offers = [
        RankedOffer(
            listing=listing,
            distance_km=distance,
            landed_per_kg=landed_per_kg(listing, distance),
            same_cluster=same,
        )
        for listing, distance, same in located
    ]
    offers.sort(
        key=lambda offer: (
            offer.landed_per_kg,
            -min(offer.listing.quantity_available_kg, requested_kg),
            offer.listing.id,
        )
    )
    return offers


def _split(ranked: list[RankedOffer], requested_kg: Decimal) -> list[SplitLeg]:
    """One vendor if someone can fill it; otherwise fill from the cheapest landed cost up."""
    whole = next(
        (offer for offer in ranked if offer.listing.quantity_available_kg >= requested_kg), None
    )
    if whole is not None:
        return [
            SplitLeg(listing=whole.listing, quantity_kg=requested_kg, distance_km=whole.distance_km)
        ]
    remaining = requested_kg
    legs: list[SplitLeg] = []
    for offer in ranked:
        if remaining <= 0:
            break
        take = min(offer.listing.quantity_available_kg, remaining)
        if take <= 0:
            continue
        legs.append(
            SplitLeg(listing=offer.listing, quantity_kg=take, distance_km=offer.distance_km)
        )
        remaining -= take
    return legs
