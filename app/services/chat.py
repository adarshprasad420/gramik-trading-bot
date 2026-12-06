"""Chat turns. The parser proposes a structure. This module decides whether it is real."""

import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import (
    PRICE_HIGH,
    PRICE_LOW,
)
from app.core.errors import CatalogueError, GramikError, InsufficientStockError
from app.database.models import Message, Vendor
from app.intelligence.lexicon import LOCATION_ALIASES, resolve_location, resolve_product
from app.intelligence.parser import extract_message
from app.intelligence.reader import read_turn
from app.intelligence.schemas import ExtractedItem
from app.intelligence.units import default_bag_kg, price_per_kg, quantity_to_kg
from app.services.format import money, plain_decimal, quantity_text
from app.services.inventory import (
    active_listings_for_vendor,
    confirm_purchase,
    ensure_vendor,
    find_listing,
    get_cluster,
    get_product,
    remove_listing,
    save_listing,
    visible_listings,
)
from app.services.matching import match_product
from app.services.pricing import classify_price, peer_prices, suggestion_line

YES_WORDS = {
    "haan",
    "han",
    "ha",
    "yes",
    "y",
    "ok",
    "okay",
    "sahi",
    "sahi hai",
    "theek",
    "theek hai",
    "thik hai",
    "ji",
    "confirm",
    "हाँ",
    "हां",
    "हा",
    "सही",
    "सही है",
}
NO_WORDS = {
    "nahi",
    "nahin",
    "nhi",
    "no",
    "n",
    "na",
    "galat",
    "cancel",
    "नहीं",
    "नही",
    "ना",
}


@dataclass
class Speaker:
    name: str
    phone: str
    cluster_name: str


def handle_message(session: Session, speaker: Speaker, text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return _phrase("unknown", "hinglish")
    if not speaker.phone.strip() or not speaker.name.strip():
        return "Set your name and phone in the sidebar first. That stands in for WhatsApp."

    pending = _pending(session, speaker.phone)
    if pending is not None and pending.processing_status == "awaiting_confirmation":
        answer = _normalise_answer(cleaned)
        if answer == "yes":
            return _apply_pending(session, speaker, pending)
        if answer == "no":
            return _reject_pending(session, speaker, pending, cleaned)
        choice = _option_index(cleaned)
        if choice is not None and (pending.extracted_data or {}).get("kind") == "deal":
            return _apply_pending(session, speaker, pending, option_index=choice)
        _close(pending, "rejected", "rejected", pending.reply_text or "")

    if pending is not None and pending.processing_status == "needs_input":
        return _continue_slot(session, speaker, pending, cleaned)

    history = _history(session, speaker.phone)
    read = read_turn(cleaned, history=history)
    jumped = _jump_out(session, speaker, cleaned, read.extraction)
    if jumped is not None:
        return jumped
    if not read.relevant:
        reply = read.reply or _phrase("unknown", read.extraction.language)
        _record(
            session,
            speaker,
            cleaned,
            "unknown",
            read.extraction.language,
            "completed",
            "not_required",
            reply,
            None,
        )
        return reply
    parsed = read.extraction
    if parsed.intent == "unknown":
        reply = read.reply or _phrase("unknown", parsed.language)
        _record(
            session,
            speaker,
            cleaned,
            parsed.intent,
            parsed.language,
            "completed",
            "not_required",
            reply,
            None,
        )
        return reply
    if parsed.intent == "price_check":
        return _price_check(session, speaker, cleaned, parsed)
    if parsed.intent == "buy":
        return _start_buy(session, speaker, cleaned, parsed)
    return _start_listing(session, speaker, cleaned, parsed)


def _start_listing(session: Session, speaker: Speaker, text: str, parsed) -> str:
    location = parsed.location or speaker.cluster_name
    items = [_serialise_item(item, location) for item in parsed.items] or [
        _serialise_item(ExtractedItem(), location)
    ]
    draft = {
        "kind": "listing",
        "intent": parsed.intent,
        "language": parsed.language,
        "items": items,
        "assumptions": [],
    }
    return _advance_listing(session, speaker, text, draft, parsed.intent, parsed.language)


def _advance_listing(session, speaker, text, draft, intent, language) -> str:
    assumptions: list[str] = []
    for item in draft["items"]:
        _apply_defaults(item, assumptions)
        if intent in {"update_listing", "remove_listing"} and not item.get("product"):
            inferred = _infer_single_product(session, speaker, item)
            if inferred is None and _vendor_listing_count(session, speaker) > 1:
                names = ", ".join(_vendor_product_names(session, speaker))
                reply = _phrase("ask_product", language).format(products=names)
                draft["slot"] = "product"
                return _record(
                    session, speaker, text, intent, language, "needs_input", "pending", reply, draft
                )
            if inferred is None:
                reply = _phrase("ask_product_plain", language)
                draft["slot"] = "product"
                return _record(
                    session, speaker, text, intent, language, "needs_input", "pending", reply, draft
                )
        slot = _missing_slot(intent, item)
        if slot is not None:
            draft["slot"] = slot
            draft["assumptions"] = assumptions
            reply = _phrase(f"ask_{slot}", language)
            return _record(
                session, speaker, text, intent, language, "needs_input", "pending", reply, draft
            )

    draft["assumptions"] = assumptions
    draft["slot"] = None
    warning = _warning(session, draft, language)
    suggestion = _suggestion(session, draft)
    echo = _listing_echo(draft["items"])
    extra = " ".join(part for part in [warning, suggestion, *assumptions] if part)
    reply = echo if not extra else f"{echo}\n{extra}"
    reply = f"{reply}\n{_phrase('confirm', language)}"
    return _record(
        session, speaker, text, intent, language, "awaiting_confirmation", "pending", reply, draft
    )


def _continue_slot(session, speaker, pending: Message, text: str) -> str:
    draft = dict(pending.extracted_data or {})
    if draft.get("kind") == "buy":
        return _continue_buy(session, speaker, pending, text, draft)
    language = draft.get("language", "hinglish")
    intent = draft.get("intent", pending.intent)
    slot = draft.get("slot")
    if slot == "product":
        parsed = extract_message(text)
        product = parsed.items[0].product if parsed.items else None
        if product is None:
            reply = _phrase("ask_product_plain", language)
            return _record(
                session, speaker, text, intent, language, "needs_input", "pending", reply, draft
            )
        for item in draft["items"]:
            if not item.get("product"):
                item["product"] = product
                break
    else:
        product = draft["items"][0].get("product") or ""
        parsed = extract_message(f"{product} {text} available")
        found = parsed.items[0] if parsed.items else None
        if (
            found is None
            or (slot == "quantity" and found.quantity is None)
            or (slot == "price" and found.price is None)
        ):
            reply = _phrase(f"ask_{slot}", language)
            return _record(
                session, speaker, text, intent, language, "needs_input", "pending", reply, draft
            )
        target = next(item for item in draft["items"] if _missing_slot(intent, item) == slot)
        if slot == "quantity":
            target["quantity"] = format(found.quantity, "f")
            target["quantity_unit"] = found.quantity_unit
        if slot == "price":
            target["price"] = format(found.price, "f")
            target["price_unit"] = found.price_unit or target.get("price_unit")
            if found.package_size_kg is not None:
                target["package_size_kg"] = format(found.package_size_kg, "f")
    _close(pending, "completed", "not_required", pending.reply_text or "")
    return _advance_listing(session, speaker, text, draft, intent, language)


def _apply_pending(session, speaker, pending: Message, option_index: int | None = None) -> str:
    draft = pending.extracted_data or {}
    language = draft.get("language", "hinglish")
    try:
        if draft.get("kind") == "deal":
            orders = draft.get("orders") or [draft]
            chosen = option_index if len(orders) == 1 else None
            replies = []
            order_id = None
            for order in orders:
                reply, order_id = _apply_deal(session, speaker, order, chosen)
                replies.append(reply)
            reply = "\n".join(replies)
            listing_id = None
        else:
            reply, listing_id = _apply_listing(session, speaker, draft)
            order_id = None
    except (CatalogueError, InsufficientStockError, GramikError):
        reply = _phrase("changed", language)
        listing_id = None
        order_id = None
        _close(pending, "failed", "rejected", reply)
        _record(
            session,
            speaker,
            _original_or_blank(pending, speaker),
            pending.intent,
            language,
            "failed",
            "rejected",
            reply,
            draft,
        )
        return reply
    _close(pending, "completed", "confirmed", reply)
    _record(
        session,
        speaker,
        "haan" if option_index is None else str(option_index + 1),
        pending.intent,
        language,
        "completed",
        "confirmed",
        reply,
        draft,
        listing_id=listing_id,
        order_id=order_id,
    )
    return reply


def _apply_listing(session, speaker, draft: dict) -> tuple[str, int | None]:
    language = draft.get("language", "hinglish")
    intent = draft["intent"]
    lines = []
    listing_id = None
    for item in draft["items"]:
        vendor = ensure_vendor(
            session,
            name=speaker.name,
            phone=speaker.phone,
            cluster_name=item["location"],
        )
        if intent == "remove_listing":
            listing = remove_listing(session, vendor, item["product"])
            if listing is None:
                lines.append(_phrase("not_found", language).format(product=item["product"]))
            else:
                listing_id = listing_id or listing.id
                lines.append(_phrase("removed", language).format(product=item["product"]))
            continue
        existing = None
        if intent == "update_listing":
            product = get_product(session, item["product"])
            existing = find_listing(session, vendor.id, product.id)
        price, price_unit, package, quantity_kg, keep_quantity = _resolved_numbers(item, existing)
        listing = save_listing(
            session,
            vendor,
            product_name=item["product"],
            price=price,
            price_unit=price_unit,
            package_size_kg=package,
            quantity_kg=quantity_kg,
            keep_quantity=keep_quantity,
        )
        listing_id = listing_id or listing.id
        verb = "updated" if intent == "update_listing" else "listed"
        lines.append(_phrase(verb, language).format(summary=_listing_echo([item])))
    return "\n".join(lines), listing_id


def _continue_buy(session, speaker, pending: Message, text: str, draft: dict) -> str:
    language = draft.get("language", "hinglish")
    slot = draft.get("slot")
    names = [item.get("product") or "" for item in draft["items"]]
    history = _history(session, speaker.phone)
    read = read_turn(
        text,
        context=f"Buyer still owes {slot}. Products: {', '.join(names)}",
        history=history,
    )
    fresh = read.extraction
    current = next(
        (item.get("location") for item in draft["items"] if item.get("location")),
        None,
    )
    desired = _desired_place(text)
    if desired is not None and desired != current:
        for item in draft["items"]:
            item["location"] = desired
        _close(pending, "completed", "not_required", "")
        if all(item.get("quantity") for item in draft["items"] if item.get("product")):
            return _offer_saved_items(session, speaker, text, draft["items"], language)
        reply = _buy_need_question(draft)
        return _record(
            session, speaker, text, "buy", language, "needs_input", "pending", reply, draft
        )
    jumped = _jump_out(session, speaker, text, fresh, pending)
    if jumped is not None:
        return jumped
    if any(item.product and item.quantity for item in fresh.items):
        _close(pending, "completed", "not_required", "")
        return _start_buy(session, speaker, text, fresh)
    has_number = re.search(r"\d", text) is not None
    if not read.relevant and not has_number:
        reply = read.reply or _buy_need_question(draft)
        return _record(
            session, speaker, text, "buy", language, "needs_input", "pending", reply, draft
        )
    parsed = read.extraction
    if slot == "product":
        product = parsed.items[0].product if parsed.items else None
        if product is None:
            reply = read.reply or _phrase("ask_product_plain", language)
            return _record(
                session, speaker, text, "buy", language, "needs_input", "pending", reply, draft
            )
        draft["items"][0]["product"] = product
    else:
        if not _fill_buy_quantities(draft, text, parsed):
            reply = "Theek, kharidna hai. " + _buy_need_question(draft)
            return _record(
                session, speaker, text, "buy", language, "needs_input", "pending", reply, draft
            )
    _close(pending, "completed", "not_required", "")
    return _offer_saved_items(session, speaker, text, draft["items"], language)


def _start_buy(session, speaker, text, parsed) -> str:
    items = [
        _serialise_item(item, parsed.location or speaker.cluster_name)
        for item in parsed.items
        if item.product
    ]
    if not items:
        reply = _phrase("ask_product_plain", parsed.language)
        draft = {
            "kind": "buy",
            "language": parsed.language,
            "intent": "buy",
            "items": [{}],
            "slot": "product",
        }
        return _record(
            session, speaker, text, "buy", parsed.language, "needs_input", "pending", reply, draft
        )
    if any(not item.get("quantity") for item in items):
        draft = {
            "kind": "buy",
            "intent": "buy",
            "language": parsed.language,
            "items": items,
            "slot": "quantity",
        }
        reply = _buy_need_question(draft)
        return _record(
            session, speaker, text, "buy", parsed.language, "needs_input", "pending", reply, draft
        )
    return _offer_saved_items(session, speaker, text, items, parsed.language)


def _offer_saved_items(session, speaker, text: str, items: list[dict], language: str) -> str:
    if any(not item.get("quantity") for item in items):
        draft = {
            "kind": "buy",
            "intent": "buy",
            "language": language,
            "items": items,
            "slot": "quantity",
        }
        return _record(
            session,
            speaker,
            text,
            "buy",
            language,
            "needs_input",
            "pending",
            _buy_need_question(draft),
            draft,
        )
    deals = []
    blocks = []
    for item in items:
        assumptions: list[str] = []
        _apply_defaults(item, assumptions)
        try:
            deal = _deal_from_item(session, item)
        except CatalogueError as exc:
            blocks.append(_phrase("unknown_product", language).format(product=exc))
            continue
        if not deal["options"]:
            blocks.append(_phrase("none", language).format(product=item["product"]))
            continue
        blocks.append(_deal_reply(deal, language, assumptions, ""))
        deals.append(deal)
    if not deals:
        reply = "\n".join(blocks) or _phrase("unknown", language)
        return _record(
            session, speaker, text, "buy", language, "completed", "not_required", reply, None
        )
    if len(deals) == 1:
        stored = deals[0]
        stored["kind"] = "deal"
        stored["language"] = language
        stored["intent"] = "buy"
    else:
        stored = {"kind": "deal", "language": language, "intent": "buy", "orders": deals}
    return _record(
        session,
        speaker,
        text,
        "buy",
        language,
        "awaiting_confirmation",
        "pending",
        "\n\n".join(blocks),
        stored,
    )


def _fill_buy_quantities(draft: dict, text: str, parsed) -> bool:
    """True when every product in the open buy now has a quantity."""
    named = " ".join(item.get("product") or "" for item in draft["items"])
    ruled = extract_message(f"{named} {text} chahiye")
    filled = [item for item in ruled.items if item.quantity is not None]
    if not filled:
        filled = [item for item in parsed.items if item.quantity is not None]
    if not filled:
        return False
    if len(filled) == 1 and resolve_product(text) is None:
        quantity = format(filled[0].quantity, "f")
        unit = filled[0].quantity_unit or "kg"
        for item in draft["items"]:
            item["quantity"] = quantity
            item["quantity_unit"] = unit
        return True
    by_name = {item.product: item for item in filled if item.product}
    for item in draft["items"]:
        found = by_name.get(item.get("product"))
        if found is not None and found.quantity is not None:
            item["quantity"] = format(found.quantity, "f")
            item["quantity_unit"] = found.quantity_unit
    return all(item.get("quantity") for item in draft["items"])


def _buy_need_question(draft: dict) -> str:
    waiting = [
        item for item in draft.get("items", []) if item.get("product") and not item.get("quantity")
    ]
    if not waiting:
        waiting = [item for item in draft.get("items", []) if item.get("product")]
    names = " aur ".join(item["product"] for item in waiting) or "Saman"
    place = next(
        (item.get("location") for item in draft.get("items", []) if item.get("location")),
        "",
    )
    price = ""
    for item in waiting:
        if item.get("price") and item.get("price_unit"):
            price = f"₹{money(Decimal(item['price']))}/{item['price_unit']}"
            break
    bits = [names]
    if price:
        bits.append(price)
    if place:
        bits.append(place)
    return f"{', '.join(bits)}. Kitna kg chahiye? Jaise: 100 kg"


def _deal_from_item(session, item: dict) -> dict:
    product = get_product(session, item["product"])
    cluster = get_cluster(session, item["location"])
    package = Decimal(item["package_size_kg"]) if item.get("package_size_kg") else None
    requested = quantity_to_kg(
        Decimal(item["quantity"]),
        item.get("quantity_unit"),
        package,
        product.canonical_name,
    )
    if requested is None or requested <= 0:
        raise CatalogueError(item["product"])
    result = match_product(session, product=product, buyer_cluster=cluster, requested_kg=requested)
    return {
        "product": product.canonical_name,
        "product_id": product.id,
        "cluster": cluster.name,
        "cluster_id": cluster.id,
        "requested_kg": format(requested, "f"),
        "package_size_kg": item.get("package_size_kg"),
        "quantity_label": (
            f"{plain_decimal(Decimal(item['quantity']))} {item.get('quantity_unit') or 'kg'}"
        ),
        "local_available": result.local_available,
        "nearest_name": None if result.nearest_cluster is None else result.nearest_cluster.name,
        "nearest_km": None
        if result.nearest_distance_km is None
        else round(result.nearest_distance_km),
        "covered_kg": format(result.covered_kg, "f"),
        "options": [
            {
                "listing_id": offer.listing.id,
                "vendor": offer.listing.vendor.name,
                "phone": offer.listing.vendor.phone,
                "cluster": offer.listing.vendor.cluster.name,
                "price": format(offer.listing.price, "f"),
                "price_unit": offer.listing.price_unit,
                "stock": quantity_text(
                    offer.listing.quantity_available_kg, offer.listing.package_size_kg
                ),
                "distance_km": round(offer.distance_km),
                "flag": offer.listing.price_flag,
            }
            for offer in result.options
            if offer.listing.vendor.cluster is not None
        ],
        "plan": [
            {
                "listing_id": leg.listing.id,
                "vendor": leg.listing.vendor.name,
                "phone": leg.listing.vendor.phone,
                "quantity_kg": format(leg.quantity_kg, "f"),
                "label": quantity_text(leg.quantity_kg, leg.listing.package_size_kg),
            }
            for leg in result.plan
        ],
    }


def _apply_deal(session, speaker, draft: dict, option_index: int | None) -> tuple[str, int]:
    language = draft.get("language", "hinglish")
    if option_index is None:
        legs = draft["plan"]
    else:
        offer = draft["options"][option_index]
        listing_qty = _listing_quantity(session, offer["listing_id"])
        take = min(listing_qty, Decimal(draft["requested_kg"]))
        legs = [
            {
                "listing_id": offer["listing_id"],
                "vendor": offer["vendor"],
                "phone": offer["phone"],
                "quantity_kg": format(take, "f"),
                "label": quantity_text(
                    take,
                    Decimal(draft["package_size_kg"]) if draft.get("package_size_kg") else None,
                ),
            }
        ]
    order = confirm_purchase(
        session,
        buyer_name=speaker.name,
        buyer_phone=speaker.phone,
        buyer_location=draft["cluster"],
        cluster_id=draft["cluster_id"],
        product_id=draft["product_id"],
        requested_kg=Decimal(draft["requested_kg"]),
        legs=legs,
    )
    parts = [f"{leg['vendor']} {leg['label']} ({leg['phone']})" for leg in legs]
    reply = _phrase("deal_ok", language).format(product=draft["product"], parts=", ".join(parts))
    covered = sum((Decimal(leg["quantity_kg"]) for leg in legs), Decimal("0"))
    if covered < Decimal(draft["requested_kg"]):
        reply = f"{reply}\n{_phrase('partial', language)}"
    return reply, order.id


def _price_check(session, speaker, text, parsed) -> str:
    language = parsed.language
    if not parsed.items:
        reply = _phrase("ask_product_plain", language)
        return _record(
            session,
            speaker,
            text,
            "price_check",
            language,
            "completed",
            "not_required",
            reply,
            None,
        )
    blocks = []
    for item in parsed.items:
        if item.product is None:
            continue
        cluster_name = parsed.location or speaker.cluster_name
        try:
            product = get_product(session, item.product)
            cluster = get_cluster(session, cluster_name)
        except CatalogueError:
            blocks.append(_phrase("unknown_product", language).format(product=item.product))
            continue
        rows = [
            listing
            for listing in visible_listings(session, cluster_name)
            if listing.product_id == product.id
        ]
        ceiling = _ceiling_per_kg(text)
        if ceiling is not None and rows:
            under = [row for row in rows if row.normalized_price_per_kg <= ceiling]
            if not under:
                cheapest = min(rows, key=lambda row: row.normalized_price_per_kg)
                rate = money(cheapest.normalized_price_per_kg)
                blocks.append(
                    f"{product.canonical_name}: ₹{money(ceiling)}/kg se kam nahi. "
                    f"Sabse sasta {cheapest.vendor.name}, ₹{rate}/kg."
                )
                continue
            rows = under
        if not rows:
            result = match_product(
                session,
                product=product,
                buyer_cluster=cluster,
                requested_kg=Decimal("1"),
            )
            if result.nearest_cluster is None:
                blocks.append(_phrase("none", language).format(product=product.canonical_name))
            else:
                blocks.append(
                    _phrase("no_local", language).format(
                        product=product.canonical_name,
                        cluster=cluster.name,
                        nearest=result.nearest_cluster.name,
                        km=round(result.nearest_distance_km or 0),
                    )
                )
            continue
        if ceiling is not None:
            lines = [
                f"{product.canonical_name} ₹{money(ceiling)}/kg se kam, {cluster.name}"
            ]
        else:
            lines = [f"{product.canonical_name} @ {cluster.name}"]
        for listing in rows:
            flag = ""
            if listing.price_flag == PRICE_HIGH:
                flag = " HIGH"
            elif listing.price_flag == PRICE_LOW:
                flag = " LOW"
            lines.append(
                f"{listing.vendor.name}, ₹{money(listing.price)}/{listing.price_unit}, "
                f"{quantity_text(listing.quantity_available_kg, listing.package_size_kg)}{flag}"
            )
        blocks.append("\n".join(lines))
    reply = "\n".join(blocks) if blocks else _phrase("ask_product_plain", language)
    return _record(
        session, speaker, text, "price_check", language, "completed", "not_required", reply, None
    )


def _deal_reply(deal: dict, language: str, assumptions: list[str], note: str) -> str:
    lines = [f"{deal['product']}, {deal['quantity_label']}, {deal['cluster']}."]
    if not deal["local_available"] and deal.get("nearest_name"):
        lines.append(
            _phrase("no_local", language).format(
                product=deal["product"],
                cluster=deal["cluster"],
                nearest=deal["nearest_name"],
                km=deal["nearest_km"],
            )
        )
    for index, offer in enumerate(deal["options"], start=1):
        flag = " HIGH" if offer["flag"] == PRICE_HIGH else ""
        lines.append(
            f"{index}) {offer['vendor']}, {offer['cluster']}, "
            f"₹{money(Decimal(offer['price']))}/{offer['price_unit']}, "
            f"{offer['stock']}, {offer['distance_km']} km{flag}"
        )
    if len(deal["plan"]) > 1:
        split = " + ".join(f"{leg['vendor']} {leg['label']}" for leg in deal["plan"])
        lines.append(_phrase("split", language).format(split=split))
    elif deal["plan"] and Decimal(deal["covered_kg"]) < Decimal(deal["requested_kg"]):
        lines.append(_phrase("partial", language))
    if assumptions:
        lines.extend(assumptions)
    if note:
        lines.append(note)
    lines.append(_phrase("confirm", language))
    return "\n\n".join(lines)


def _resolved_numbers(item: dict, existing):
    package = Decimal(item["package_size_kg"]) if item.get("package_size_kg") else None
    if existing is not None and package is None:
        package = existing.package_size_kg
    price_unit = item.get("price_unit")
    if price_unit is None and existing is not None:
        price_unit = existing.price_unit
    if item.get("price") is None:
        if existing is None:
            raise CatalogueError("Missing price")
        price = existing.price
        price_unit = price_unit or existing.price_unit
    else:
        price = Decimal(item["price"])
    keep_quantity = item.get("quantity") is None and existing is not None
    quantity_kg = None
    if not keep_quantity:
        quantity_kg = quantity_to_kg(
            Decimal(item["quantity"]),
            item.get("quantity_unit"),
            package,
            item.get("product"),
        )
    return price, price_unit or "kg", package, quantity_kg, keep_quantity


def _listing_quantity(session: Session, listing_id: int) -> Decimal:
    from app.database.models import Listing

    listing = session.get(Listing, listing_id)
    if listing is None:
        return Decimal("0")
    return listing.quantity_available_kg


def _apply_defaults(item: dict, assumptions: list[str]) -> None:
    if item.get("price_unit") == "bag" and not item.get("package_size_kg"):
        default = default_bag_kg(item.get("product"))
        if default is not None:
            item["package_size_kg"] = format(default, "f")
            assumptions.append(f"{item['product']} bag = {format(default, 'f')} kg.")
    if item.get("quantity") and not item.get("quantity_unit"):
        item["quantity_unit"] = "kg"


def _missing_slot(intent: str, item: dict) -> str | None:
    if not item.get("product"):
        return "product"
    if intent == "remove_listing":
        return None
    if intent == "update_listing":
        if item.get("price") is None and item.get("quantity") is None:
            return "price"
        return None
    if item.get("price") is None:
        return "price"
    if item.get("price_unit") is None:
        return "price"
    if item.get("quantity") is None:
        return "quantity"
    return None


def _warning(session, draft: dict, language: str) -> str | None:
    if draft["intent"] != "new_listing" and draft["intent"] != "update_listing":
        return None
    item = draft["items"][0]
    if not item.get("price") or not item.get("product"):
        return None
    try:
        product = get_product(session, item["product"])
        cluster = get_cluster(session, item["location"])
    except CatalogueError:
        return None
    package = Decimal(item["package_size_kg"]) if item.get("package_size_kg") else None
    per_kg = price_per_kg(
        Decimal(item["price"]), item.get("price_unit"), package, product.canonical_name
    )
    if per_kg is None:
        return None
    flag = classify_price(per_kg, peer_prices(session, product.id, cluster.id, None))
    if flag == PRICE_HIGH:
        return _phrase("high", language)
    if flag == PRICE_LOW:
        return _phrase("low", language)
    return None


def _suggestion(session, draft: dict) -> str | None:
    if draft["intent"] == "remove_listing":
        return None
    item = draft["items"][0]
    if not item.get("product") or not item.get("price_unit"):
        return None
    try:
        product = get_product(session, item["product"])
        cluster = get_cluster(session, item["location"])
    except CatalogueError:
        return None
    package = Decimal(item["package_size_kg"]) if item.get("package_size_kg") else None
    return suggestion_line(session, product.id, cluster.id, item["price_unit"], package)


def _infer_single_product(session, speaker: Speaker, item: dict) -> str | None:
    names = _vendor_product_names(session, speaker)
    if len(names) == 1:
        item["product"] = names[0]
        return names[0]
    return None


def _vendor_product_names(session, speaker: Speaker) -> list[str]:
    vendor = session.scalar(select(Vendor).where(Vendor.phone == speaker.phone))
    if vendor is None:
        return []
    return [
        listing.product.canonical_name for listing in active_listings_for_vendor(session, vendor.id)
    ]


def _vendor_listing_count(session, speaker: Speaker) -> int:
    return len(_vendor_product_names(session, speaker))


def _serialise_item(item: ExtractedItem, location: str | None) -> dict:
    return {
        "product": item.product,
        "price": None if item.price is None else format(item.price, "f"),
        "price_unit": item.price_unit,
        "package_size_kg": None
        if item.package_size_kg is None
        else format(item.package_size_kg, "f"),
        "quantity": None if item.quantity is None else format(item.quantity, "f"),
        "quantity_unit": item.quantity_unit,
        "location": location,
    }


def _listing_echo(items: list[dict]) -> str:
    lines = []
    for item in items:
        parts = [item.get("product") or ""]
        if item.get("package_size_kg"):
            parts.append(f"{plain_decimal(Decimal(item['package_size_kg']))} kg")
        if item.get("price"):
            parts.append(f"₹{money(Decimal(item['price']))}/{item.get('price_unit') or 'unit'}")
        if item.get("quantity"):
            amount = plain_decimal(Decimal(item["quantity"]))
            unit = item.get("quantity_unit") or ""
            parts.append(f"{amount} {unit}".strip())
        if item.get("location"):
            parts.append(item["location"])
        lines.append(", ".join(part for part in parts if part))
    return "\n".join(lines)


_COVERED = "Lucknow, Barabanki, Sitapur, Unnao, Hardoi, Raebareli, Sultanpur"


def _history(session: Session, phone: str, limit: int = 8) -> str:
    rows = session.scalars(
        select(Message)
        .where(Message.sender_phone == phone)
        .order_by(Message.id.desc())
        .limit(limit)
    ).all()
    lines = []
    for row in reversed(rows):
        lines.append(f"User: {row.original_message}")
        if row.reply_text:
            reply = " ".join(row.reply_text.split())
            if len(reply) > 180:
                reply = reply[:180] + "..."
            lines.append(f"Bot: {reply}")
    return "\n".join(lines)


def _place_phrases(text: str) -> list[str]:
    return re.findall(r"([A-Za-z\u0900-\u097F]{4,})\s+me\b", text, re.IGNORECASE)


def _unknown_place(text: str) -> str | None:
    for token in _place_phrases(text):
        if resolve_location(token) is None:
            return token
    return None


def _rejected_place(text: str) -> str | None:
    folded = text.casefold()
    for alias, canonical in LOCATION_ALIASES:
        name = re.escape(alias.casefold())
        if re.search(rf"(?<!\w){name}(?!\w)\s+(?:nahi|nhi|nai)\b", folded):
            return canonical
        if re.search(rf"(?:nahi|nhi|nai)\b.{{0,30}}(?<!\w){name}(?!\w)", folded):
            return canonical
    return None


def _desired_place(text: str) -> str | None:
    rejected = _rejected_place(text)
    for token in _place_phrases(text):
        canonical = resolve_location(token)
        if canonical is not None and canonical != rejected:
            return canonical
    return None


def _is_price_question(text: str) -> bool:
    return re.search(r"se\s+kam|se\s+zyada|se\s+sasta", text, re.IGNORECASE) is not None


def _ceiling_per_kg(text: str) -> Decimal | None:
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*/\s*kg\s+se\s+kam",
        text,
        re.IGNORECASE,
    )
    if match is None:
        return None
    return Decimal(match.group(1))


def _jump_out(session, speaker, text: str, parsed, pending: Message | None = None):
    """Leave an open question when the new line corrects it. None means stay."""
    unknown = _unknown_place(text)
    rejected = _rejected_place(text)
    if unknown or (rejected and _desired_place(text) is None):
        if pending is not None:
            _close(pending, "completed", "not_required", "")
        return _board_reply(session, speaker, text, unknown, rejected)
    if _is_price_question(text) or parsed.intent == "price_check":
        if pending is not None:
            _close(pending, "completed", "not_required", "")
        if not any(item.product for item in parsed.items):
            parsed = extract_message(text)
        parsed.intent = "price_check"
        return _price_check(session, speaker, text, parsed)
    if pending is not None and any(item.product and item.quantity for item in parsed.items):
        _close(pending, "completed", "not_required", "")
        return _start_buy(session, speaker, text, parsed)
    return None


def _board_reply(session, speaker, text, unknown, rejected) -> str:
    if unknown:
        reply = f"{unknown} board pe nahi hai. Districts: {_COVERED}."
    else:
        reply = f"{rejected} nahi. Districts: {_COVERED}."
    return _record(
        session,
        speaker,
        text,
        "buy",
        "hinglish",
        "completed",
        "not_required",
        reply,
        None,
    )


def _pending(session: Session, phone: str) -> Message | None:
    return session.scalar(
        select(Message)
        .where(
            Message.sender_phone == phone,
            Message.processing_status.in_(("awaiting_confirmation", "needs_input")),
        )
        .order_by(Message.id.desc())
    )


def _record(
    session,
    speaker: Speaker,
    text: str,
    intent: str,
    language: str,
    processing: str,
    confirmation: str,
    reply: str,
    data: dict | None,
    listing_id: int | None = None,
    order_id: int | None = None,
) -> str:
    session.add(
        Message(
            original_message=text,
            sender_phone=speaker.phone,
            sender_name=speaker.name,
            language=language,
            intent=intent
            if intent
            in {
                "new_listing",
                "update_listing",
                "remove_listing",
                "buy",
                "price_check",
                "unknown",
            }
            else "unknown",
            extracted_data=data,
            processing_status=processing,
            confirmation_status=confirmation,
            reply_text=reply,
            listing_id=listing_id,
            order_id=order_id,
        )
    )
    session.flush()
    return reply


def _close(message: Message, processing: str, confirmation: str, reply: str) -> None:
    message.processing_status = processing
    message.confirmation_status = confirmation
    del reply


def _reject_pending(session, speaker, pending: Message, text: str) -> str:
    language = (pending.extracted_data or {}).get("language", "hinglish")
    reply = _phrase("rejected", language)
    _close(pending, "rejected", "rejected", reply)
    _record(
        session,
        speaker,
        text,
        pending.intent,
        language,
        "rejected",
        "rejected",
        reply,
        pending.extracted_data,
    )
    return reply


def _original_or_blank(pending: Message, speaker: Speaker) -> str:
    return pending.original_message or speaker.phone


def _normalise_answer(text: str) -> str | None:
    token = text.strip().casefold().strip(" .!।")
    token = re.sub(r"\s+", " ", token)
    if token in YES_WORDS:
        return "yes"
    if token in NO_WORDS:
        return "no"
    return None


def _option_index(text: str) -> int | None:
    token = text.strip()
    if token in {"1", "2", "3"}:
        return int(token) - 1
    return None


def _phrase(key: str, language: str) -> str:
    table = PHRASES[key]
    return table.get(language, table["hinglish"])


PHRASES = {
    "confirm": {
        "english": "Is this correct? Haan / Nahi",
        "hindi": "क्या यह सही है? हाँ / नहीं",
        "hinglish": "Sahi hai? Haan / Nahi",
    },
    "listed": {
        "english": "Listed. {summary}",
        "hindi": "लिस्टिंग लग गई. {summary}",
        "hinglish": "Lag gaya. {summary}",
    },
    "updated": {
        "english": "Updated. {summary}",
        "hindi": "अपडेट हो गया. {summary}",
        "hinglish": "Update ho gaya. {summary}",
    },
    "removed": {
        "english": "{product} removed.",
        "hindi": "{product} हटा दिया.",
        "hinglish": "{product} hata diya.",
    },
    "not_found": {
        "english": "No {product} listing found.",
        "hindi": "{product} की लिस्टिंग नहीं मिली.",
        "hinglish": "{product} listing nahi mili.",
    },
    "rejected": {
        "english": "Okay, nothing was published.",
        "hindi": "ठीक है, कुछ पब्लिश नहीं हुआ.",
        "hinglish": "Theek hai, kuch publish nahi hua.",
    },
    "ask_quantity": {
        "english": "How much stock? Example: 200 bag",
        "hindi": "कितना स्टॉक है? जैसे: 200 बैग",
        "hinglish": "Kitna stock hai? Jaise: 200 bag",
    },
    "ask_price": {
        "english": "What is the rate? Example: 1350 per bag",
        "hindi": "रेट क्या है? जैसे: 1350 प्रति बैग",
        "hinglish": "Rate kya hai? Jaise: 1350 per bag",
    },
    "ask_product": {
        "english": "Which product? {products}",
        "hindi": "कौन सा प्रोडक्ट? {products}",
        "hinglish": "Kaun sa product? {products}",
    },
    "ask_product_plain": {
        "english": "Which product? Example: DAP",
        "hindi": "कौन सा प्रोडक्ट? जैसे: DAP",
        "hinglish": "Kaun sa product? Jaise: DAP",
    },
    "unknown": {
        "english": "Send a listing, a rate check, or a buy. Example: DAP 1350 me 200 bag hai",
        "hindi": "लिस्टिंग, रेट, या खरीद लिखो. जैसे: DAP 1350 में 200 बैग है",
        "hinglish": "Listing, rate, ya kharid likho. Jaise: DAP 1350 me 200 bag hai",
    },
    "unknown_product": {
        "english": "{product} is not in the catalogue.",
        "hindi": "{product} कैटलॉग में नहीं है.",
        "hinglish": "{product} catalogue me nahi hai.",
    },
    "none": {
        "english": "No {product} listing in any cluster.",
        "hindi": "{product} किसी क्लस्टर में नहीं है.",
        "hinglish": "{product} kisi cluster me nahi hai.",
    },
    "no_local": {
        "english": "No {product} in {cluster}. Nearest: {nearest} ({km} km).",
        "hindi": "{cluster} में {product} नहीं है. सबसे पास: {nearest} ({km} km).",
        "hinglish": "{cluster} me {product} nahi hai. Sabse paas: {nearest} ({km} km).",
    },
    "split": {
        "english": "Nobody has the full quantity. Split: {split}",
        "hindi": "पूरा स्टॉक एक जगह नहीं है. बांटो: {split}",
        "hinglish": "Poora stock ek jagah nahi hai. Split: {split}",
    },
    "partial": {
        "english": "This does not cover the full quantity.",
        "hindi": "यह पूरी मात्रा कवर नहीं करता.",
        "hinglish": "Yeh poori quantity cover nahi karta.",
    },
    "deal_ok": {
        "english": "Deal confirmed for {product}: {parts}.",
        "hindi": "{product} का सौदा पक्का: {parts}.",
        "hinglish": "{product} deal pakka: {parts}.",
    },
    "changed": {
        "english": "Stock changed. Ask again.",
        "hindi": "स्टॉक बदल गया. दोबारा पूछो.",
        "hinglish": "Stock badal gaya. Dobara poochho.",
    },
    "high": {
        "english": "This rate is high for the cluster.",
        "hindi": "यह रेट क्लस्टर से ज्यादा है.",
        "hinglish": "Yeh rate cluster se high hai.",
    },
    "low": {
        "english": "This rate is low for the cluster.",
        "hindi": "यह रेट क्लस्टर से कम है.",
        "hinglish": "Yeh rate cluster se low hai.",
    },
    "one_product": {
        "english": "Send {products} in a separate message.",
        "hindi": "{products} अलग संदेश में भेजो.",
        "hinglish": "{products} alag message me bhejo.",
    },
}
