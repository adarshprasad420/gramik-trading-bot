"""Best three offers, a split fill, and the nearest cluster that actually has stock."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import WEIGHT_DISTANCE, WEIGHT_PRICE, WEIGHT_STOCK
from app.core.constants import LISTING_ACTIVE
from app.database.models import Cluster, Listing, Product, Vendor
from app.services.geo import distance_km
from app.services.inventory import expire_stale


@dataclass
class RankedOffer:
    listing: Listing
    distance_km: float
    score: float
    same_cluster: bool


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
) -> MatchResult:
    listings = [
        listing
        for listing in load_available(session, product.id)
        if listing.vendor.cluster is not None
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
    options = _rank(located)[:3]
    plan = _split(located, requested_kg)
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


def _rank(located: list[tuple[Listing, float, bool]]) -> list[RankedOffer]:
    if not located:
        return []
    prices = [listing.normalized_price_per_kg for listing, _, _ in located]
    distances = [distance for _, distance, _ in located]
    stocks = [listing.quantity_available_kg for listing, _, _ in located]
    offers = []
    for listing, distance, same in located:
        score = (
            WEIGHT_PRICE * _low_score(listing.normalized_price_per_kg, prices)
            + WEIGHT_DISTANCE
            * _low_score(
                Decimal(str(round(distance, 3))), [Decimal(str(round(d, 3))) for d in distances]
            )
            + WEIGHT_STOCK * _high_score(listing.quantity_available_kg, stocks)
        )
        offers.append(
            RankedOffer(listing=listing, distance_km=distance, score=score, same_cluster=same)
        )
    offers.sort(key=lambda offer: offer.score, reverse=True)
    return offers


def _split(located: list[tuple[Listing, float, bool]], requested_kg: Decimal) -> list[SplitLeg]:
    ordered = sorted(located, key=lambda row: (row[0].normalized_price_per_kg, row[1]))
    remaining = requested_kg
    legs: list[SplitLeg] = []
    for listing, distance, _same in ordered:
        if remaining <= 0:
            break
        take = min(listing.quantity_available_kg, remaining)
        if take <= 0:
            continue
        legs.append(SplitLeg(listing=listing, quantity_kg=take, distance_km=distance))
        remaining -= take
    return legs


def _low_score(value: Decimal, population: list[Decimal]) -> float:
    low, high = min(population), max(population)
    if high == low:
        return 1.0
    return float((high - value) / (high - low))


def _high_score(value: Decimal, population: list[Decimal]) -> float:
    low, high = min(population), max(population)
    if high == low:
        return 1.0
    return float((value - low) / (high - low))
