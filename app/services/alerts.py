"""Who is told when a listing changes, and what they are told.

On WhatsApp there is no screen to refresh: for a trader, "real time" is a message. A message
costs attention, and outside WhatsApp's 24-hour window it costs money, so the rules are narrow.

Rival sellers: the same product, in the seller's district or within ALERT_RADIUS_KM, and only
when their own position changed or the lowest rate moved. Three sellers ₹50 apart trading
small cuts would otherwise message each other all day.

Buyers: asked for the product in the last INTEREST_HOURS, have not bought it, and the changed
listing is now the cheapest one for them with freight counted.

Gramik sees every change on the live screen. That needs no rule.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import config
from app.core.constants import (
    EVENT_EXPIRED,
    EVENT_LISTED,
    EVENT_REMOVED,
    EVENT_SOLD,
    EVENT_UPDATED,
)
from app.core.errors import CatalogueError
from app.database.models import Cluster, Interest, Listing, ListingEvent, Message, Product, Vendor
from app.intelligence.units import default_bag_kg
from app.services.format import money, quantity_text, rate_text
from app.services.geo import distance_km
from app.services.matching import load_available, match_product
from app.services.places import buyer_origin


@dataclass(frozen=True)
class Standing:
    """One seller's place in the market for a product: who, where, at what ₹/kg."""

    listing_id: int
    vendor_id: int
    cluster_id: int
    per_kg: Decimal


@dataclass(frozen=True)
class Snapshot:
    """The sellers with stock for one product, taken just before a change."""

    product_id: int
    last_event_id: int
    standings: tuple[Standing, ...]


def snapshot(session: Session, product_id: int) -> Snapshot:
    last = session.scalar(select(func.max(ListingEvent.id))) or 0
    standings = tuple(
        Standing(row.id, row.vendor_id, row.vendor.cluster_id, row.normalized_price_per_kg)
        for row in load_available(session, product_id)
        if row.vendor.cluster_id is not None
    )
    return Snapshot(product_id, last, standings)


def fan_out(session: Session, before: Snapshot) -> int:
    """Send the alerts for everything that changed since `before`. Returns how many went out.

    Each person gets at most one message per call, for the first change that concerns them.
    """
    events = session.scalars(
        select(ListingEvent)
        .where(
            ListingEvent.product_id == before.product_id,
            ListingEvent.id > before.last_event_id,
            ListingEvent.kind != EVENT_EXPIRED,
        )
        .order_by(ListingEvent.id)
    ).all()
    if not events:
        return 0
    after = snapshot(session, before.product_id)
    told: set[str] = set()
    for event in events:
        sent = _tell_rivals(session, event, before, after, told)
        sent += _tell_buyers(session, event, told)
        event.notified = sent or None
    return len(told)


# ---------------------------------------------------------------- rival sellers


def _tell_rivals(
    session: Session, event: ListingEvent, before: Snapshot, after: Snapshot, told: set[str]
) -> list[dict]:
    if event.cluster is None:
        return []
    if event.kind == EVENT_SOLD and (event.new_quantity_kg or 0) > 0:
        return []  # a sale that leaves stock on the board moves nobody
    near = _nearby(session, event.cluster)
    was = [row for row in before.standings if row.cluster_id in near]
    now = [row for row in after.standings if row.cluster_id in near]
    lowest_moved = _lowest(was) != _lowest(now)
    product = event.product.canonical_name
    bag = default_bag_kg(product)
    sent = []
    for mine in now:
        if mine.vendor_id == event.vendor_id:
            continue
        rank = _rank(now, mine)
        if rank == _rank(was, mine) and not lowest_moved:
            continue  # nothing changed for this seller
        vendor = session.get(Vendor, mine.vendor_id)
        if vendor is None or vendor.phone in told or _cooling(session, vendor.phone, product):
            continue
        language = chat_language(session, vendor.phone)
        lines = [
            _headline(event, language),
            _text("position", language).format(
                mine=rate_text(mine.per_kg, bag), rank=rank, count=len(now)
            ),
        ]
        if rank > 1:
            lines.append(_text("lowest", language).format(low=rate_text(_lowest(now), bag)))
        _send(session, vendor.phone, vendor.name, language, " ".join(lines), event, "seller")
        told.add(vendor.phone)
        sent.append({"name": vendor.name, "role": "seller"})
    return sent


def _nearby(session: Session, centre: Cluster) -> set[int]:
    """The seller's district and every market close enough to share its buyers."""
    return {
        cluster.id
        for cluster in session.scalars(select(Cluster)).all()
        if cluster.id == centre.id or distance_km(centre, cluster) <= config.ALERT_RADIUS_KM
    }


def _lowest(standings: list[Standing]) -> Decimal | None:
    return min((row.per_kg for row in standings), default=None)


def _rank(standings: list[Standing], mine: Standing) -> int | None:
    """1 = cheapest. Sellers at the same rate share a place. None = was not on the board."""
    if all(row.listing_id != mine.listing_id for row in standings):
        return None
    own = next(row.per_kg for row in standings if row.listing_id == mine.listing_id)
    return 1 + sum(1 for row in standings if row.per_kg < own)


def _headline(event: ListingEvent, language: str) -> str:
    product = event.product.canonical_name
    bag = default_bag_kg(product)
    place = event.cluster.name if event.cluster is not None else ""
    seller = event.vendor.name
    common = {"place": place, "product": product, "seller": seller}
    if event.kind == EVENT_REMOVED:
        return _text("gone", language).format(**common)
    if event.kind == EVENT_SOLD:
        return _text("sold_out", language).format(**common)
    new = rate_text(event.new_price_per_kg, bag)
    repriced = (
        event.kind == EVENT_UPDATED
        and event.old_price_per_kg is not None
        and event.old_price_per_kg != event.new_price_per_kg
    )
    if repriced:
        old = rate_text(event.old_price_per_kg, bag).split("/")[0]  # "₹1330 → ₹1310/bag"
        return _text("repriced", language).format(old=old, new=new, **common)
    stock = quantity_text(event.new_quantity_kg, event.package_size_kg or bag)
    return _text("listed", language).format(new=new, stock=stock, **common)


# ---------------------------------------------------------------- buyers who asked


def remember_interest(
    session: Session,
    *,
    phone: str,
    name: str,
    product: Product,
    district: str,
    quantity_kg: Decimal | None = None,
) -> None:
    """A buyer asked for this product or its rate. Asking again restarts the 24 hours."""
    row = session.scalar(
        select(Interest).where(Interest.buyer_phone == phone, Interest.product_id == product.id)
    )
    if row is None:
        row = Interest(buyer_phone=phone, product_id=product.id, district=district)
        session.add(row)
    row.buyer_name = name
    row.district = district
    row.asked_at = datetime.now(UTC)
    if quantity_kg is not None:
        row.quantity_kg = quantity_kg


def forget_interest(session: Session, phone: str, product_id: int) -> None:
    """The buyer bought it. No more alerts for this product."""
    row = session.scalar(
        select(Interest).where(Interest.buyer_phone == phone, Interest.product_id == product_id)
    )
    if row is not None:
        session.delete(row)


def waiting_interests(session: Session, product_id: int | None = None) -> list[Interest]:
    """Buyers who asked in the last INTEREST_HOURS and have not bought. Newest first."""
    cutoff = datetime.now(UTC) - timedelta(hours=config.INTEREST_HOURS)
    query = select(Interest).where(Interest.asked_at >= cutoff).order_by(Interest.asked_at.desc())
    if product_id is not None:
        query = query.where(Interest.product_id == product_id)
    return list(session.scalars(query).all())


def _tell_buyers(session: Session, event: ListingEvent, told: set[str]) -> list[dict]:
    news = _good_news(event)
    if news is None:
        return []
    listing = session.get(Listing, event.listing_id)
    if listing is None or listing.quantity_available_kg <= 0:
        return []
    product = event.product
    bag = default_bag_kg(product.canonical_name)
    sent = []
    for interest in waiting_interests(session, product.id):
        phone = interest.buyer_phone
        if phone == listing.vendor.phone or phone in told:
            continue
        try:
            origin = buyer_origin(session, interest.district)
        except CatalogueError:
            continue
        result = match_product(
            session,
            product=product,
            buyer_cluster=origin,
            requested_kg=interest.quantity_kg or bag or Decimal("1"),
            exclude_phone=phone,
        )
        best = result.options[0] if result.options else None
        if best is None or best.listing.id != listing.id:
            continue  # someone else is still cheaper for this buyer
        if _cooling(session, phone, product.canonical_name):
            continue
        language = chat_language(session, phone)
        freight = best.freight_per_kg * (bag or Decimal("1"))
        want = quantity_text(interest.quantity_kg, bag) if interest.quantity_kg else "20 bag"
        text = _text(news, language).format(
            product=product.canonical_name,
            rate=rate_text(listing.normalized_price_per_kg, bag),
            freight=f" +₹{money(freight)} bhaada" if freight >= Decimal("0.5") else "",
            seller=listing.vendor.name,
            place=listing.vendor.cluster.name,
            km="" if best.same_cluster else f" ({round(best.distance_km)} km)",
            stock=quantity_text(listing.quantity_available_kg, listing.package_size_kg or bag),
            want=want,
        )
        name = interest.buyer_name or "Buyer"
        _send(session, phone, name, language, text, event, "buyer")
        told.add(phone)
        sent.append({"name": name, "role": "buyer"})
    return sent


def _good_news(event: ListingEvent) -> str | None:
    """What a waiting buyer wants to hear: "drop" (a lower rate) or "fresh" (new stock)."""
    if event.kind == EVENT_LISTED:
        return "fresh"
    if event.kind != EVENT_UPDATED:
        return None
    if (
        event.old_price_per_kg is not None
        and event.new_price_per_kg is not None
        and event.new_price_per_kg < event.old_price_per_kg
    ):
        return "drop"
    restocked = (event.old_quantity_kg or Decimal("0")) <= 0 < (event.new_quantity_kg or 0)
    return "fresh" if restocked else None


# ---------------------------------------------------------------- sending


def chat_language(session: Session, phone: str) -> str:
    """The language most of the last 5 messages were in. A tie goes to Hinglish, then Hindi:
    the users are UP retailers. One English question in a Hinglish chat does not turn the
    next "buy" into English.
    """
    recent = session.scalars(
        select(Message.language)
        .where(Message.sender_phone == phone, Message.original_message != "")
        .order_by(Message.id.desc())
        .limit(5)
    ).all()
    if not recent:
        return "hinglish"
    order = ["english", "hindi", "hinglish"]  # later wins a tie
    return max(recent, key=lambda language: (recent.count(language), order.index(language)))


def _cooling(session: Session, phone: str, product: str) -> bool:
    """This person was already alerted about this product inside the cooldown."""
    if config.ALERT_COOLDOWN_SECONDS <= 0:
        return False
    cutoff = datetime.now(UTC) - timedelta(seconds=config.ALERT_COOLDOWN_SECONDS)
    recent = session.scalars(
        select(Message.extracted_data).where(
            Message.sender_phone == phone,
            Message.original_message == "",
            Message.created_at >= cutoff,
        )
    ).all()
    return any(
        (data or {}).get("kind") == "alert" and (data or {}).get("product") == product
        for data in recent
    )


def _send(
    session: Session,
    phone: str,
    name: str,
    language: str,
    text: str,
    event: ListingEvent,
    role: str,
) -> None:
    """In the demo an alert lands in the person's chat. On WhatsApp it is a message to them."""
    session.add(
        Message(
            original_message="",
            sender_phone=phone,
            sender_name=name,
            language=language,
            intent="unknown",
            extracted_data={
                "kind": "alert",
                "role": role,
                "product": event.product.canonical_name,
                "event_id": event.id,
            },
            processing_status="completed",
            confirmation_status="not_required",
            reply_text=text,
        )
    )


def _text(key: str, language: str) -> str:
    return _TEXTS[key].get(language) or _TEXTS[key]["hinglish"]


_TEXTS: dict[str, dict[str, str]] = {
    "repriced": {
        "english": "{place} {product}: {seller} changed the rate {old} → {new}.",
        "hindi": "{place} {product}: {seller} ने रेट {old} → {new} किया.",
        "hinglish": "{place} {product}: {seller} ne rate {old} → {new} kiya.",
    },
    "listed": {
        "english": "{place} {product}: {seller} listed {stock} at {new}.",
        "hindi": "{place} {product}: {seller} ने {new} पर {stock} लगाया.",
        "hinglish": "{place} {product}: {seller} ne {new} par {stock} lagaya.",
    },
    "sold_out": {
        "english": "{place} {product}: {seller} is sold out.",
        "hindi": "{place} {product}: {seller} का स्टॉक बिक गया.",
        "hinglish": "{place} {product}: {seller} ka stock bik gaya.",
    },
    "gone": {
        "english": "{place} {product}: {seller} removed the listing.",
        "hindi": "{place} {product}: {seller} ने लिस्टिंग हटा दी.",
        "hinglish": "{place} {product}: {seller} ne listing hata di.",
    },
    "position": {
        "english": "Your rate is {mine}. You are now #{rank} of {count} sellers.",
        "hindi": "आपका रेट {mine}. अब आप {count} विक्रेताओं में #{rank} पर हैं.",
        "hinglish": "Aapka rate {mine}. Ab aap {count} sellers me #{rank} par ho.",
    },
    "lowest": {
        "english": "The lowest rate is now {low}.",
        "hindi": "सबसे कम रेट अब {low}.",
        "hinglish": "Sabse kam rate ab {low}.",
    },
    "drop": {
        "english": (
            "Rate drop: {product} is now {rate}{freight} from {seller}, {place}{km}. "
            "Stock {stock}. To buy, send: {product} {want} chahiye"
        ),
        "hindi": (
            "रेट कम हुआ: {product} अब {rate}{freight}, {seller}, {place}{km}. "
            "स्टॉक {stock}. लेना हो तो लिखो: {product} {want} chahiye"
        ),
        "hinglish": (
            "Rate kam hua: {product} ab {rate}{freight}, {seller}, {place}{km}. "
            "Stock {stock}. Lena ho to likho: {product} {want} chahiye"
        ),
    },
    "fresh": {
        "english": (
            "Now in stock: {product} at {rate}{freight} from {seller}, {place}{km}. "
            "Stock {stock}. To buy, send: {product} {want} chahiye"
        ),
        "hindi": (
            "नया स्टॉक: {product} {rate}{freight}, {seller}, {place}{km}. "
            "स्टॉक {stock}. लेना हो तो लिखो: {product} {want} chahiye"
        ),
        "hinglish": (
            "Naya stock: {product} {rate}{freight}, {seller}, {place}{km}. "
            "Stock {stock}. Lena ho to likho: {product} {want} chahiye"
        ),
    },
}
