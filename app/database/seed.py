"""Made-up vendors and the listings from the assignment examples.

Lucknow has three DAP rates so the board can flag a price that sits far from
the other two. Anita is slightly dearer than Ramesh in Barabanki, so a 250 bag
DAP order splits as Imran (80) then Ramesh (170), which is the brief's example.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.constants import EVENT_LISTED, LISTING_ACTIVE, LISTING_EXPIRED
from app.database.models import Cluster, Listing, Product, Vendor
from app.services.inventory import log_event
from app.services.pricing import recompute_flags

CLUSTERS = (
    ("Lucknow", "26.846700", "80.946200"),
    ("Barabanki", "26.925000", "81.195000"),
    ("Sitapur", "27.570000", "80.682000"),
    ("Unnao", "26.547000", "80.487000"),
    ("Hardoi", "27.394300", "80.131100"),
    ("Raebareli", "26.230900", "81.233000"),
    ("Sultanpur", "26.264000", "82.072700"),
)

PRODUCTS = (
    ("DAP", "fertilizer"),
    ("Urea", "fertilizer"),
    ("NPK", "fertilizer"),
    ("MOP", "fertilizer"),
    ("SSP", "fertilizer"),
    ("Zinc", "fertilizer"),
    ("Wheat Seed", "seed"),
    ("Paddy Seed", "seed"),
    ("Glyphosate", "crop_protection"),
)


def seed_demo(session: Session) -> None:
    existing = session.scalar(select(func.count()).select_from(Cluster))
    if existing:
        return

    clusters = {}
    for name, latitude, longitude in CLUSTERS:
        cluster = Cluster(
            name=name,
            district=name,
            state="Uttar Pradesh",
            latitude=Decimal(latitude),
            longitude=Decimal(longitude),
        )
        session.add(cluster)
        clusters[name] = cluster

    products = {}
    for name, category in PRODUCTS:
        product = Product(canonical_name=name, category=category, base_unit="kg")
        session.add(product)
        products[name] = product
    session.flush()

    vendors = {
        "A": _vendor(session, "Ramesh Yadav", "9810000001", clusters["Barabanki"]),
        "B": _vendor(session, "Imran Ali", "9810000002", clusters["Lucknow"]),
        "C": _vendor(session, "Suresh Pal", "9810000003", clusters["Sitapur"]),
        "D": _vendor(session, "Abdul Khan", "9810000004", clusters["Lucknow"]),
        "E": _vendor(session, "Anita Sharma", "9810000005", clusters["Lucknow"]),
        "F": _vendor(session, "Deepak Verma", "9810000006", clusters["Lucknow"]),
        "G": _vendor(session, "Mahesh Gupta", "9810000007", clusters["Raebareli"]),
        "H": _vendor(session, "Mohan Lal", "9810000008", clusters["Sitapur"]),
    }
    session.flush()

    fresh = datetime.now(UTC) + timedelta(days=7)
    _offer(session, vendors["A"], products["DAP"], "1350", "50", "200", fresh)
    _offer(session, vendors["B"], products["DAP"], "1330", "50", "80", fresh)
    _offer(session, vendors["E"], products["DAP"], "1360", "50", "60", fresh)
    _offer(session, vendors["F"], products["DAP"], "2000", "50", "15", fresh)
    _offer(session, vendors["C"], products["Urea"], "270", "45", "500", fresh)
    _offer(session, vendors["D"], products["Urea"], "265", "45", "150", fresh)
    _offer(session, vendors["G"], products["MOP"], "1700", "50", "40", fresh)
    expired = _offer(
        session,
        vendors["H"],
        products["NPK"],
        "1500",
        "50",
        "20",
        datetime.now(UTC) - timedelta(days=1),
    )
    expired.status = LISTING_EXPIRED
    session.flush()

    seen: set[tuple[int, int]] = set()
    for listing in session.scalars(select(Listing)).all():
        cluster_id = listing.vendor.cluster_id
        if cluster_id is None or listing.status != LISTING_ACTIVE:
            continue
        log_event(session, listing, EVENT_LISTED)  # the price history starts here
        seen.add((listing.product_id, cluster_id))
    for product_id, cluster_id in seen:
        recompute_flags(session, product_id, cluster_id)


def _vendor(session: Session, name: str, phone: str, cluster: Cluster) -> Vendor:
    vendor = Vendor(name=name, phone=phone, location_text=cluster.name, cluster_id=cluster.id)
    session.add(vendor)
    return vendor


def _offer(
    session: Session,
    vendor: Vendor,
    product: Product,
    price_per_bag: str,
    package_kg: str,
    bags: str,
    expires_at: datetime,
) -> Listing:
    price = Decimal(price_per_bag)
    package = Decimal(package_kg)
    quantity = Decimal(bags) * package
    listing = Listing(
        vendor_id=vendor.id,
        product_id=product.id,
        price=price,
        price_unit="bag",
        package_size_kg=package,
        quantity_available_kg=quantity,
        normalized_price_per_kg=(price / package).quantize(Decimal("0.0001")),
        status=LISTING_ACTIVE,
        price_flag="unknown",
        expires_at=expires_at,
    )
    session.add(listing)
    return listing
