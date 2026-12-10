"""Chat turns. The parser proposes a structure. This module decides whether it is real."""

import re
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.constants import (
    LISTING_ACTIVE,
    PRICE_HIGH,
    PRICE_LOW,
)
from app.core.errors import (
    CatalogueError,
    GramikError,
    InsufficientStockError,
    PriceChangedError,
)
from app.database.models import Listing, Message, Order, OrderAllocation, Vendor
from app.intelligence.lexicon import LOCATION_ALIASES, resolve_location, resolve_product
from app.intelligence.parser import extract_message
from app.intelligence.reader import read_turn
from app.intelligence.schemas import ExtractedItem
from app.intelligence.units import default_bag_kg, price_per_kg, quantity_to_kg
from app.services import alerts
from app.services.alerts import chat_language as _last_language
from app.services.format import inr, money, plain_decimal, quantity_text, rate_text
from app.services.geo import distance_km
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
from app.services.places import (
    buyer_origin,
    find_district,
    find_districts,
    is_market,
    nearest_market,
)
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
    history = _history(session, speaker.phone)
    context = None if pending is None else (pending.reply_text or None)
    read = read_turn(cleaned, context=context, history=history)
    read.extraction.language = _reply_language(
        session, speaker.phone, cleaned, read.extraction.language
    )
    _settle_place(speaker, cleaned, read.extraction)
    if pending is not None and pending.extracted_data:
        # "Which product?" asked in English, answered in Hinglish: reply in Hinglish.
        pending.extracted_data = {**pending.extracted_data, "language": read.extraction.language}
    if read.relevant:
        # Off-topic text borrows nothing from earlier turns.
        read.extraction = _carry_context(session, speaker.phone, read.extraction)
    _bare_product_is_not_a_listing(cleaned, read.extraction)
    _keep_trade_from_history(cleaned, read)
    named = _named_vendor(session, cleaned)
    if read.extraction.intent == "deal_status" or _asks_about_deal(cleaned, named):
        # Answer and leave any open question open.
        return _deal_status(session, speaker, cleaned, read.extraction.language, named, pending)
    if _is_cancel(cleaned):
        if pending is not None and pending.processing_status == "awaiting_confirmation":
            return _reject_pending(session, speaker, pending, cleaned)
        if pending is not None:
            _close(pending, "rejected", "rejected", pending.reply_text or "")
        reply = "Theek hai."
        return _record(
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
    if pending is not None and pending.processing_status == "awaiting_confirmation":
        answer = _normalise_answer(cleaned)
        if answer == "yes":
            return _apply_pending(session, speaker, pending)
        if answer == "no":
            return _reject_pending(session, speaker, pending, cleaned)
        choice = _option_index(cleaned)
        if choice is not None and (pending.extracted_data or {}).get("kind") == "deal":
            return _apply_pending(session, speaker, pending, option_index=choice)
        chosen = _chosen_vendor(session, pending, read.extraction, named, cleaned)
        if chosen is not None:
            requested = _new_quantity(read.extraction)
            return _narrow_deal(session, speaker, pending, chosen, cleaned, requested)
        _close(pending, "rejected", "rejected", pending.reply_text or "")

    if named is not None and _asks_stock(cleaned):
        return _vendor_stock(session, speaker, cleaned, named)
    if (pending is None or pending.processing_status != "awaiting_confirmation") and (
        _normalise_answer(cleaned) == "yes"
    ):
        reply = _phrase("nothing_open", read.extraction.language)
        return _record(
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
    browse = _browse_request(session, speaker.phone, cleaned, pending)
    if browse is not None:
        # Answer and leave an open question open: "20 bag" next still answers it.
        return _catalogue(session, speaker, cleaned, browse, read.extraction.language)
    if pending is not None and pending.processing_status == "needs_input":
        if _answers_open_slot(pending.extracted_data or {}, read, cleaned):
            return _continue_slot(session, speaker, pending, cleaned, read)
        _close(pending, "rejected", "rejected", pending.reply_text or "")

    if named is not None and _only_this_vendor(cleaned):
        _fill_remembered_qty(session, speaker.phone, read.extraction)
        return _start_buy(session, speaker, cleaned, read.extraction, named)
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
    if location and resolve_location(location) is None and find_district(location):
        # Stock is listed in a market; the reply names it (see _record).
        location = nearest_market(find_district(location))[0]
    if not location:
        # Keep the listing; the next message only has to name the district.
        reply = _phrase("ask_listing_place", parsed.language)
        draft = {
            "kind": "listing",
            "intent": parsed.intent,
            "language": parsed.language,
            "items": [_serialise_item(item, None) for item in parsed.items]
            or [_serialise_item(ExtractedItem(), None)],
            "assumptions": [],
            "slot": "location",
        }
        return _record(
            session,
            speaker,
            text,
            parsed.intent,
            parsed.language,
            "needs_input",
            "pending",
            reply,
            draft,
        )
    items = [_serialise_item(item, location) for item in parsed.items] or [
        _serialise_item(ExtractedItem(), location)
    ]
    if _ADD_STOCK_RE.search(text):
        for item in items:
            item["add"] = True
    draft = {
        "kind": "listing",
        "intent": parsed.intent,
        "language": parsed.language,
        "items": items,
        "assumptions": [],
    }
    return _advance_listing(session, speaker, text, draft, parsed.intent, parsed.language)


def _listing_place(text: str) -> str | None:
    """The market a seller's stock is listed in: the named one, or the nearest to their district."""
    market = resolve_location(text)
    if market:
        return market
    district = find_district(text)
    return nearest_market(district)[0] if district else None


def _advance_listing(session, speaker, text, draft, intent, language) -> str:
    assumptions: list[str] = []
    for item in draft["items"]:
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
        if intent == "update_listing" and not _keep_listing_units(session, speaker, item):
            # "rate 1300 kar do" with nothing listed yet: a new listing, so ask for the stock.
            intent = draft["intent"] = "new_listing"
        if item.get("price") and not item.get("price_unit") and default_bag_kg(item.get("product")):
            item["price_unit"] = "bag"
        _apply_defaults(item, assumptions)
        slot = _missing_slot(intent, item)
        if slot is not None:
            draft["slot"] = slot
            draft["assumptions"] = assumptions
            reply = _phrase(_slot_phrase(slot), language)
            return _record(
                session, speaker, text, intent, language, "needs_input", "pending", reply, draft
            )

    draft["assumptions"] = assumptions
    draft["slot"] = None
    if intent == "remove_listing":
        mine = [item for item in draft["items"] if _has_listing(session, speaker, item["product"])]
        if not mine:
            names = ", ".join(item["product"] for item in draft["items"])
            reply = _phrase("not_yours", language).format(product=names)
            return _record(
                session, speaker, text, intent, language, "completed", "not_required", reply, None
            )
        draft["items"] = mine
    warning = _warning(session, speaker, draft, language)
    suggestion = _suggestion(session, speaker, draft)
    already = _already_listed(session, speaker, draft, intent, language)
    echo = _listing_echo(draft["items"])
    extra = " ".join(part for part in [already, warning, suggestion, *assumptions] if part)
    reply = echo if not extra else f"{echo}\n{extra}"
    reply = f"{reply}\n{_phrase('confirm', language)}"
    return _record(
        session, speaker, text, intent, language, "awaiting_confirmation", "pending", reply, draft
    )


# "more DAP 100 bag", "50 bag extra", "aur 20 bag": stock added to what is listed.
_ADD_STOCK_RE = re.compile(
    r"\b(?:more|extra|add|added|adding|jodo|jod\s*do)\b|\baur\s+\d|और\s*\d|जोड़",
    re.IGNORECASE,
)


def _already_listed(session, speaker, draft: dict, intent: str, language: str) -> str | None:
    """Say what a Haan does to the listing this seller already has for the product.

    A seller holds one listing per product, so "DAP 40/kg 100 bag" from someone with DAP on
    the board replaces it; with "more" or "extra" the bags are added to it.
    """
    if intent == "remove_listing":
        return None
    vendor = session.scalar(select(Vendor).where(Vendor.phone == speaker.phone))
    if vendor is None:
        return None
    lines = []
    for item in draft["items"]:
        try:
            product = get_product(session, item.get("product") or "")
        except CatalogueError:
            continue
        existing = find_listing(session, vendor.id, product.id)
        if existing is None or existing.status != LISTING_ACTIVE:
            item.pop("add", None)
            continue
        before = (
            f"₹{money(existing.price)}/{existing.price_unit}, "
            f"{quantity_text(existing.quantity_available_kg, existing.package_size_kg)}"
        )
        if item.get("add") and item.get("quantity"):
            package = existing.package_size_kg or default_bag_kg(item.get("product"))
            if item.get("package_size_kg"):
                package = Decimal(item["package_size_kg"])
            added = quantity_to_kg(
                Decimal(item["quantity"]), item.get("quantity_unit"), package, item.get("product")
            )
            if added is not None:
                total = quantity_text(existing.quantity_available_kg + added, package)
                item["total"] = total
                lines.append(
                    _phrase("adds_stock", language).format(
                        product=item["product"], before=before, total=total
                    )
                )
                continue
        item.pop("add", None)
        if intent == "new_listing":
            lines.append(
                _phrase("replaces", language).format(product=item["product"], before=before)
            )
    return " ".join(lines) or None


def _has_listing(session, speaker, product_name: str | None) -> bool:
    """This person has a live (not removed) listing of the product."""
    vendor = session.scalar(select(Vendor).where(Vendor.phone == speaker.phone))
    if vendor is None or not product_name:
        return False
    return any(
        row.product.canonical_name == product_name
        for row in active_listings_for_vendor(session, vendor.id)
    )


def _is_cancel(text: str) -> bool:
    if resolve_product(text) or _desired_place(text) or _unknown_place(text):
        return False
    return (
        re.search(
            r"\b(nhi|nahi|nahin|mat)\s+chahiye\b|\b(cancel|chhod|rehne de)\b",
            text,
            re.IGNORECASE,
        )
        is not None
    )


def _bare_product_is_not_a_listing(text: str, parsed) -> None:
    """A product name with no rate is a price check. A listing says the rate or the stock."""
    if parsed.intent != "new_listing":
        return
    if any(item.price is not None for item in parsed.items):
        return
    if re.search(
        r"bech|available|stock|mere\s*paas|selling|\bhai\b|बेच|उपलब्ध",
        text,
        re.IGNORECASE,
    ):
        return
    if any(item.product for item in parsed.items):
        parsed.intent = "price_check"
    else:
        parsed.intent = "unknown"


def _keep_trade_from_history(text: str, read) -> None:
    """The words decide a buy or a rate check. A wrong model label does not."""
    if _is_cancel(text):
        return
    if _is_price_question(text) or re.search(r"\bmilega\b", text, re.IGNORECASE):
        read.extraction.intent = "price_check"
        read.relevant = True
        return
    if re.search(r"chahiye|kharid", text, re.IGNORECASE) and any(
        item.product for item in read.extraction.items
    ):
        read.extraction.intent = "buy"
        read.relevant = True


_LISTING_INTENTS = {"new_listing", "update_listing", "remove_listing"}


def _answers_open_slot(draft: dict, read, text: str) -> bool:
    if draft.get("kind") == "buy":
        # A vendor posting stock is not answering "how much do you want?".
        return read.extraction.intent not in _LISTING_INTENTS
    if _is_price_question(text) or re.search(r"chahiye|kharid|\bmilega\b", text, re.IGNORECASE):
        return False
    slot = draft.get("slot")
    if slot == "product":
        return any(item.product for item in read.extraction.items)
    if slot == "location":
        return _listing_place(text) is not None
    if re.search(r"\d", text):
        return True
    if slot == "price":
        return any(item.price is not None for item in read.extraction.items)
    if slot == "quantity":
        return any(item.quantity is not None for item in read.extraction.items)
    return False


def _model_slot(read, slot: str):
    if read is None:
        return None
    for item in read.extraction.items:
        if slot == "quantity" and item.quantity is not None:
            return item
        if slot == "price" and item.price is not None:
            return item
    return None


def _continue_slot(session, speaker, pending: Message, text: str, read=None) -> str:
    draft = dict(pending.extracted_data or {})
    if draft.get("kind") == "buy":
        return _continue_buy(session, speaker, pending, text, draft, read)
    language = draft.get("language", "hinglish")
    intent = draft.get("intent", pending.intent)
    slot = draft.get("slot")
    if slot == "product":
        parsed = read.extraction if read is not None else extract_message(text)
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
    elif slot == "location":
        place = _listing_place(text)
        for item in draft["items"]:
            item["location"] = place
        draft["slot"] = None
    else:
        product = draft["items"][0].get("product") or ""
        found = _model_slot(read, slot)
        if found is None:
            parsed = extract_message(f"{product} {text} available")
            found = parsed.items[0] if parsed.items else None
        if (
            found is None
            or (slot == "quantity" and found.quantity is None)
            or (slot == "price" and found.price is None)
        ):
            reply = _phrase(_slot_phrase(slot), language)
            return _record(
                session, speaker, text, intent, language, "needs_input", "pending", reply, draft
            )
        target = next(item for item in draft["items"] if _missing_slot(intent, item) == slot)
        # "Rate kya hai?" answered with "1350 me 100 bag" gives the stock too: keep both.
        both = found.price is not None and found.quantity is not None
        both = both and found.price != found.quantity
        if slot == "quantity" or (both and not target.get("quantity")):
            target["quantity"] = format(found.quantity, "f")
            target["quantity_unit"] = found.quantity_unit
        if slot == "price" or (both and not target.get("price")):
            target["price"] = format(found.price, "f")
            target["price_unit"] = found.price_unit or target.get("price_unit")
            if found.package_size_kg is not None:
                target["package_size_kg"] = format(found.package_size_kg, "f")
    _close(pending, "completed", "not_required", pending.reply_text or "")
    return _advance_listing(session, speaker, text, draft, intent, language)


def _apply_pending(session, speaker, pending: Message, option_index: int | None = None) -> str:
    draft = pending.extracted_data or {}
    language = draft.get("language", "hinglish")
    if not _claim(session, pending):
        # Another "haan" for the same offer got here first. Never confirm twice.
        return _phrase("already_done", language)
    try:
        if draft.get("kind") == "deal":
            orders = draft.get("orders") or [draft]
            chosen = option_index if len(orders) == 1 else None
            for order in orders:
                _check_rates(session, order, chosen)  # all of them, before any stock is cut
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
    except PriceChangedError as moved:
        # The buyer said Haan to a total that is no longer true. Show today's offers instead.
        _close(pending, "failed", "rejected", "")
        return _offer_again(session, speaker, draft, str(moved), language)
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


def _check_rates(session, order: dict, option_index: int | None) -> None:
    """Rates move while a buyer reads an offer. A Haan is for the rate that was shown."""
    legs = order["plan"] if option_index is None else [order["options"][option_index]]
    language = order.get("language", "hinglish")
    bag = default_bag_kg(order["product"])
    for leg in legs:
        listing = session.get(Listing, leg["listing_id"])
        shown = Decimal(leg["per_kg"]) if leg.get("per_kg") else None
        if listing is None or shown is None or listing.normalized_price_per_kg == shown:
            continue
        raise PriceChangedError(
            _phrase("rate_moved", language).format(
                vendor=leg["vendor"],
                product=order["product"],
                old=rate_text(shown, bag),
                new=rate_text(listing.normalized_price_per_kg, bag),
            )
        )


def _offer_again(session, speaker, draft: dict, note: str, language: str) -> str:
    """The same order, matched afresh, with a line saying why the old offer is void."""
    items = []
    for order in draft.get("orders") or [draft]:
        size = (
            Decimal(order["package_size_kg"])
            if order.get("package_size_kg")
            else default_bag_kg(order["product"])
        )
        kg = Decimal(order["requested_kg"])
        in_bags = size is not None and kg % size == 0
        items.append(
            {
                "product": order["product"],
                "location": order["cluster"],
                "quantity": format(kg / size if in_bags else kg, "f"),
                "quantity_unit": "bag" if in_bags else "kg",
                "package_size_kg": order.get("package_size_kg"),
            }
        )
    _offer_saved_items(session, speaker, "haan", items, language)
    fresh = session.scalar(
        select(Message)
        .where(Message.sender_phone == speaker.phone, Message.original_message != "")
        .order_by(Message.id.desc())
    )
    fresh.reply_text = f"{note}\n\n{fresh.reply_text}"
    return fresh.reply_text


def _apply_listing(session, speaker, draft: dict) -> tuple[str, int | None]:
    language = draft.get("language", "hinglish")
    intent = draft["intent"]
    lines = []
    listing_id = None
    for item in draft["items"]:
        current = session.scalar(select(Vendor).where(Vendor.phone == speaker.phone))
        product = get_product(session, item["product"])
        market = alerts.snapshot(session, product.id)  # who stood where before this change
        if intent == "remove_listing":
            # A removal never creates or moves a vendor: "hardoi ka dap hata do" from a
            # Raebareli vendor must not move their other stock to Hardoi.
            listing = None if current is None else remove_listing(session, current, item["product"])
            if listing is None:
                lines.append(_phrase("not_found", language).format(product=item["product"]))
            else:
                listing_id = listing_id or listing.id
                lines.append(_phrase("removed", language).format(product=item["product"]))
                alerts.fan_out(session, market)
            continue
        # A new listing sets the vendor's district; an update keeps the one they have.
        place = item["location"]
        if intent == "update_listing" and current is not None and current.cluster is not None:
            place = current.cluster.name
        vendor = ensure_vendor(session, name=speaker.name, phone=speaker.phone, cluster_name=place)
        existing = find_listing(session, vendor.id, product.id)
        if existing is not None and existing.status != LISTING_ACTIVE:
            existing = None
        price, price_unit, package, quantity_kg, keep_quantity = _resolved_numbers(item, existing)
        if item.get("add") and existing is not None and quantity_kg is not None:
            quantity_kg += existing.quantity_available_kg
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
        alerts.fan_out(session, market)  # rival sellers and waiting buyers hear of it now
        verb = "updated" if intent == "update_listing" else "listed"
        lines.append(_phrase(verb, language).format(summary=_listing_echo([item])))
    return "\n".join(lines), listing_id


def _continue_buy(session, speaker, pending: Message, text: str, draft: dict, read=None) -> str:
    language = draft.get("language", "hinglish")
    slot = draft.get("slot")
    names = [item.get("product") or "" for item in draft["items"]]
    if read is None:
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
    if desired is None and slot == "location":
        # "Aap kis district se ho?" → "lucknow", "DAP 30 bag lucknow": any place named answers.
        desired = find_district(text) or resolve_location(text)
    # "45/kg se kam hai lucknow me?" asks rates; it does not move the order.
    if desired is not None and desired != current and not _is_price_question(text):
        for item in draft["items"]:
            item["location"] = desired
        # "120 kg chahiye, lucknow me": the quantity in the same line counts too.
        _fill_buy_quantities(draft, text, read.extraction)
        _close(pending, "completed", "not_required", "")
        if all(item.get("quantity") for item in draft["items"] if item.get("product")):
            return _offer_saved_items(session, speaker, text, draft["items"], language)
        draft["slot"] = "quantity"
        reply = _buy_need_question(draft)
        return _record(
            session, speaker, text, "buy", language, "needs_input", "pending", reply, draft
        )
    if slot == "product" and fresh.intent == "price_check" and not _is_price_question(text):
        # "Kya chahiye?" then "urea": the answer, not a rate question.
        fresh.intent = "buy"
    if slot == "location" and not (_is_price_question(text) or fresh.intent == "price_check"):
        _fill_buy_quantities(draft, text, fresh)
        reply = _phrase("ask_place", language)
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


def _start_buy(session, speaker, text, parsed, vendor: Vendor | None = None) -> str:
    place = parsed.location or speaker.cluster_name or None
    items = [_serialise_item(item, place) for item in parsed.items if item.product]
    if items and place is None:
        # A new number: the bot does not know the district yet.
        draft = {
            "kind": "buy",
            "intent": "buy",
            "language": parsed.language,
            "items": items,
            "slot": "location",
        }
        reply = _phrase("ask_place", parsed.language)
        return _record(
            session, speaker, text, "buy", parsed.language, "needs_input", "pending", reply, draft
        )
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
    return _offer_saved_items(session, speaker, text, items, parsed.language, vendor)


def _offer_saved_items(
    session,
    speaker,
    text: str,
    items: list[dict],
    language: str,
    vendor: Vendor | None = None,
) -> str:
    if any(not item.get("location") for item in items):
        # Offers depend on distance, so the district comes first.
        draft = {
            "kind": "buy",
            "intent": "buy",
            "language": language,
            "items": items,
            "slot": "location",
        }
        reply = _phrase("ask_place", language)
        return _record(
            session, speaker, text, "buy", language, "needs_input", "pending", reply, draft
        )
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
            deal = _deal_from_item(session, item, buyer_phone=speaker.phone)
        except CatalogueError as exc:
            blocks.append(_phrase("unknown_product", language).format(product=exc))
            continue
        # Told if it gets cheaper or comes back in stock; Gramik sees the demand waiting.
        alerts.remember_interest(
            session,
            phone=speaker.phone,
            name=speaker.name,
            product=get_product(session, deal["product"]),
            district=deal["cluster"],
            quantity_kg=Decimal(deal["requested_kg"]),
        )
        if not deal["options"]:
            blocks.append(_none_line(session, item["product"], language))
            continue
        if vendor is not None:
            deal = _only_vendor_deal(session, deal, vendor)
            if deal is None:
                blocks.append(f"{vendor.name} ke paas {item['product']} nahi hai.")
                continue
        note = deal.pop("short_note", "")
        blocks.append(_deal_reply(deal, language, assumptions, note))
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
    if not waiting:
        return _phrase("ask_product_plain", draft.get("language", "hinglish"))
    names = " aur ".join(item["product"] for item in waiting)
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
    if all(default_bag_kg(item["product"]) for item in waiting):
        return f"{', '.join(bits)}. Kitne bag chahiye? Jaise: 20 bag"
    return f"{', '.join(bits)}. Kitna kg chahiye? Jaise: 100 kg"


def _deal_from_item(session, item: dict, buyer_phone: str | None = None) -> dict:
    product = get_product(session, item["product"])
    cluster = buyer_origin(session, item["location"])
    package = Decimal(item["package_size_kg"]) if item.get("package_size_kg") else None
    unit = item.get("quantity_unit") or _default_unit(product.canonical_name)
    requested = quantity_to_kg(Decimal(item["quantity"]), unit, package, product.canonical_name)
    if requested is None or requested <= 0:
        raise CatalogueError(item["product"])
    asked = f"{plain_decimal(Decimal(item['quantity']))} {unit}"
    requested, label = _whole_bags(requested, asked, package, product.canonical_name)
    result = match_product(
        session,
        product=product,
        buyer_cluster=cluster,
        requested_kg=requested,
        exclude_phone=buyer_phone,
    )
    return {
        "product": product.canonical_name,
        "product_id": product.id,
        "cluster": cluster.name,
        "cluster_id": cluster.id,
        "requested_kg": format(requested, "f"),
        "package_size_kg": item.get("package_size_kg"),
        "quantity_label": label,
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
                "per_kg": format(offer.listing.normalized_price_per_kg, "f"),
                "freight_bag": format(
                    offer.freight_per_kg * (offer.listing.package_size_kg or Decimal("1")), "f"
                ),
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
                "per_kg": format(leg.listing.normalized_price_per_kg, "f"),
            }
            for leg in result.plan
        ],
    }


def _default_unit(product: str | None) -> str:
    """A bare number for fertiliser is bags ("DAP 500 chahiye"); goods sold loose are kg."""
    return "bag" if default_bag_kg(product) is not None else "kg"


def _whole_bags(
    requested_kg: Decimal, asked: str, package: Decimal | None, product: str
) -> tuple[Decimal, str]:
    """Vendors sell whole bags. 35 kg of DAP becomes 1 bag (50 kg), and the reply says so."""
    size = package or default_bag_kg(product)
    if size is None or size <= 1 or requested_kg % size == 0:
        return requested_kg, asked
    bags = (requested_kg / size).to_integral_value(rounding=ROUND_CEILING)
    return bags * size, f"{asked} → {plain_decimal(bags)} bag ({plain_decimal(bags * size)} kg)"


def _apply_deal(session, speaker, draft: dict, option_index: int | None) -> tuple[str, int]:
    language = draft.get("language", "hinglish")
    if option_index is None:
        legs = draft["plan"]
    else:
        offer = draft["options"][option_index]
        listing_qty = _listing_quantity(session, offer["listing_id"])
        take = min(listing_qty, Decimal(draft["requested_kg"]))
        # The buyer rarely writes the bag size; the vendor's listing has it ("150 bag", not kg).
        listing = session.get(Listing, offer["listing_id"])
        package = (
            Decimal(draft["package_size_kg"])
            if draft.get("package_size_kg")
            else (listing.package_size_kg if listing is not None else None)
        )
        legs = [
            {
                "listing_id": offer["listing_id"],
                "vendor": offer["vendor"],
                "phone": offer["phone"],
                "quantity_kg": format(take, "f"),
                "label": quantity_text(take, package),
                "per_kg": offer.get("per_kg"),
            }
        ]
    market = alerts.snapshot(session, draft["product_id"])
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
    for leg in legs:
        _notify_vendor(session, speaker, draft["product"], leg, order.id)
    alerts.forget_interest(session, speaker.phone, draft["product_id"])
    alerts.fan_out(session, market)  # a seller who sold out moves everyone below him up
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
        cluster_name = parsed.location or speaker.cluster_name or None
        try:
            product = get_product(session, item.product)
            cluster = buyer_origin(session, cluster_name) if cluster_name else None
        except CatalogueError:
            blocks.append(_phrase("unknown_product", language).format(product=item.product))
            continue
        if cluster is not None:
            # Asking the rate is interest too: tell them when it drops.
            alerts.remember_interest(
                session,
                phone=speaker.phone,
                name=speaker.name,
                product=product,
                district=cluster.name,
            )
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
        if not rows and cluster is None:
            blocks.append(_none_line(session, product.canonical_name, language))
            continue
        if not rows:
            result = match_product(
                session,
                product=product,
                buyer_cluster=cluster,
                requested_kg=Decimal("1"),
            )
            if result.nearest_cluster is None:
                blocks.append(_none_line(session, product.canonical_name, language))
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
        where = cluster.name if cluster is not None else "sab districts"
        if ceiling is not None:
            lines = [f"{product.canonical_name} ₹{money(ceiling)}/kg se kam, {where}"]
        else:
            lines = [f"{product.canonical_name} @ {where}"]
        for listing in rows:
            flag = ""
            if listing.price_flag == PRICE_HIGH:
                flag = " HIGH"
            elif listing.price_flag == PRICE_LOW:
                flag = " LOW"
            per_kg = money(listing.normalized_price_per_kg)
            seller = listing.vendor.name
            if cluster is None and listing.vendor.cluster is not None:
                seller = f"{seller} ({listing.vendor.cluster.name})"
            lines.append(
                f"{seller}, ₹{per_kg}/kg, "
                f"₹{money(listing.price)}/{listing.price_unit}, "
                f"{quantity_text(listing.quantity_available_kg, listing.package_size_kg)}{flag}"
            )
        blocks.append("\n".join(lines))
    reply = "\n".join(blocks) if blocks else _phrase("ask_product_plain", language)
    stored = {
        "kind": "price_check",
        "location": parsed.location,
        "items": [
            {"product": item.product, "location": parsed.location}
            for item in parsed.items
            if item.product
        ],
    }
    return _record(
        session, speaker, text, "price_check", language, "completed", "not_required", reply, stored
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
        freight = Decimal(offer.get("freight_bag") or "0")
        carry = f" +₹{money(freight)} bhaada" if freight >= Decimal("0.5") else ""
        lines.append(
            f"{index}) {offer['vendor']}, {offer['cluster']}, "
            f"₹{money(Decimal(offer['price']))}/{offer['price_unit']}{carry}, "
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
    if deal["plan"]:
        plan = " + ".join(f"{leg['vendor']} {leg['label']}" for leg in deal["plan"])
        key = "pick" if len(deal.get("options") or []) > 1 else "pick_one"
        lines.append(_phrase(key, language).format(plan=plan, total=inr(_plan_total(deal["plan"]))))
    else:
        lines.append(_phrase("confirm", language))
    return "\n\n".join(lines)


def _plan_total(legs: list[dict]) -> Decimal:
    return sum(
        (Decimal(leg["quantity_kg"]) * Decimal(leg.get("per_kg") or "0") for leg in legs),
        Decimal("0"),
    )


def _notify_vendor(session, buyer: Speaker, product: str, leg: dict, order_id: int) -> None:
    """The brief: the bot confirms the deal to both sides. This lands in the vendor's chat."""
    vendor = session.scalar(select(Vendor).where(Vendor.phone == leg["phone"]))
    if vendor is None:
        return
    language = _last_language(session, vendor.phone)
    listing = find_listing(session, vendor.id, get_product(session, product).id)
    if listing is None or listing.quantity_available_kg <= 0:
        left = "0"
    else:
        left = quantity_text(listing.quantity_available_kg, listing.package_size_kg)
    value = inr(Decimal(leg["quantity_kg"]) * Decimal(leg.get("per_kg") or "0"))
    text = _phrase("vendor_deal", language).format(
        buyer=buyer.name,
        phone=buyer.phone,
        product=product,
        qty=leg["label"],
        value=value,
        left=left,
    )
    session.add(
        Message(
            original_message="",
            sender_phone=vendor.phone,
            sender_name=vendor.name,
            language=language,
            intent="unknown",
            extracted_data=None,
            processing_status="completed",
            confirmation_status="not_required",
            reply_text=text,
            order_id=order_id,
        )
    )
    session.flush()


def _resolved_numbers(item: dict, existing):
    package = Decimal(item["package_size_kg"]) if item.get("package_size_kg") else None
    if existing is not None and package is None:
        package = existing.package_size_kg
    if package is None and item.get("quantity_unit") == "bag":
        package = default_bag_kg(item.get("product"))  # so the board says "100 bag", not kg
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


def _only_this_vendor(text: str) -> bool:
    return (
        re.search(
            r"\bsirf\b|\bonly\b|se\s+chahiye|se\s+chaihiye|se\s+lena",
            text,
            re.IGNORECASE,
        )
        is not None
    )


def _asks_stock(text: str) -> bool:
    return (
        re.search(
            r"\bstock\b|bacha|bachi|btao|btaao|batao|abhi\s+ka",
            text,
            re.IGNORECASE,
        )
        is not None
    )


def _named_vendor(session: Session, text: str) -> Vendor | None:
    folded = text.casefold()
    best: Vendor | None = None
    best_len = 0
    for vendor in session.scalars(select(Vendor)).all():
        for part in vendor.name.casefold().split():
            if len(part) < 4:
                continue
            if re.search(rf"(?<!\w){re.escape(part)}(?!\w)", folded) and len(part) > best_len:
                best = vendor
                best_len = len(part)
    return best


def _only_vendor_deal(session: Session, deal: dict, vendor: Vendor) -> dict | None:
    options = deal.get("options") or []
    offer = next((row for row in options if row.get("phone") == vendor.phone), None)
    if offer is None:
        return None
    available = _listing_quantity(session, offer["listing_id"])
    if available <= 0:
        return None
    requested = Decimal(deal["requested_kg"])
    take = min(available, requested)
    package = deal.get("package_size_kg")
    # Count in the vendor's bags when the buyer gave no bag size: "60 bag", not "3000 kg".
    listing = session.get(Listing, offer["listing_id"])
    package_kg = Decimal(package) if package else listing.package_size_kg
    narrowed = dict(deal)
    narrowed["options"] = [offer]
    narrowed["plan"] = [
        {
            "listing_id": offer["listing_id"],
            "vendor": offer["vendor"],
            "phone": offer["phone"],
            "quantity_kg": format(take, "f"),
            "label": quantity_text(take, package_kg),
            "per_kg": offer.get("per_kg"),
        }
    ]
    narrowed["covered_kg"] = format(take, "f")
    if take < requested:
        narrowed["requested_kg"] = format(take, "f")
        narrowed["quantity_label"] = quantity_text(take, package_kg)
        narrowed["short_note"] = f"{vendor.name} ke paas {offer['stock']} hai."
    else:
        narrowed["short_note"] = ""
    return narrowed


def _chosen_vendor(session, pending: Message, parsed, named, text: str) -> Vendor | None:
    """The vendor a buyer picked from the open offer, by number or by name."""
    draft = pending.extracted_data or {}
    if draft.get("kind") != "deal":
        return None
    orders = draft.get("orders") or [draft]
    options = orders[0].get("options") or []
    if len(orders) == 1 and parsed.option is not None and parsed.option <= len(options):
        phone = options[parsed.option - 1]["phone"]
        return session.scalar(select(Vendor).where(Vendor.phone == phone))
    offered = {row.get("phone") for order in orders for row in order.get("options") or []}
    if named is not None and named.phone in offered and _picks_by_name(text):
        return named
    return None


def _picks_by_name(text: str) -> bool:
    return _only_this_vendor(text) or (
        re.search(
            r"wala|wale|wali|vala|lena|le\s*lo|chahiye|chaiye|\bse\b|dila|dilwa|de\s*do|dedo",
            text,
            re.IGNORECASE,
        )
        is not None
    )


def _new_quantity(parsed) -> ExtractedItem | None:
    """A quantity sent along with the pick. The option number itself is not a quantity."""
    for item in parsed.items:
        if item.quantity is None:
            continue
        if parsed.option is not None and item.quantity == parsed.option and not item.quantity_unit:
            continue
        return item
    return None


def _requote(session, order: dict, item: ExtractedItem) -> dict:
    """The same order at the quantity the buyer just gave."""
    product = get_product(session, order["product"])
    package = Decimal(order["package_size_kg"]) if order.get("package_size_kg") else None
    unit = item.quantity_unit or _default_unit(product.canonical_name)
    requested = quantity_to_kg(item.quantity, unit, package, product.canonical_name)
    if requested is None or requested <= 0:
        return order
    asked = f"{plain_decimal(item.quantity)} {unit}"
    requested, label = _whole_bags(requested, asked, package, product.canonical_name)
    changed = dict(order)
    changed["requested_kg"] = format(requested, "f")
    changed["quantity_label"] = label
    return changed


def _narrow_deal(
    session,
    speaker,
    pending: Message,
    vendor: Vendor,
    text: str,
    requested: ExtractedItem | None = None,
) -> str:
    draft = pending.extracted_data or {}
    orders = draft.get("orders") or [draft]
    language = draft.get("language", "hinglish")
    _close(pending, "rejected", "rejected", pending.reply_text or "")
    kept: list[dict] = []
    blocks: list[str] = []
    for order in orders:
        if "options" not in order:
            continue
        if requested is not None and len(orders) == 1:
            order = _requote(session, order, requested)
        narrowed = _only_vendor_deal(session, order, vendor)
        if narrowed is None:
            blocks.append(f"{vendor.name} ke paas {order.get('product', 'yeh')} nahi hai.")
            continue
        note = narrowed.pop("short_note", "")
        blocks.append(_deal_reply(narrowed, language, [], note))
        kept.append(narrowed)
    if not kept:
        reply = "\n".join(blocks) or f"{vendor.name} is deal me nahi hai."
        return _record(
            session, speaker, text, "buy", language, "completed", "not_required", reply, None
        )
    if len(kept) == 1:
        stored = kept[0]
        stored["kind"] = "deal"
        stored["language"] = language
        stored["intent"] = "buy"
    else:
        stored = {"kind": "deal", "language": language, "intent": "buy", "orders": kept}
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


_DEAL_WORDS = re.compile(
    r"\b(?:ka|ki|ke)\s+(?:number|nambar|nmbr|phone|mobile|contact)\b"
    r"|\b(?:number|nambar|nmbr|contact)\s*(?:do|de\s*do|bhejo|batao|btao|\?)"
    r"|\b(?:mera|meri|mere|hamara|hamare)\s+(?:order|deal|sauda|maal)\b"
    r"|(?:order|deal|sauda)\s+(?:ka\s+kya|kahan|kab)",
    re.IGNORECASE,
)


def _asks_about_deal(text: str, named: Vendor | None) -> bool:
    """Rules backup for deal_status: '<name> ka number', or 'my goods are with <vendor>?'."""
    if _DEAL_WORDS.search(text):
        return True
    return (
        named is not None
        and re.search(r"\b(?:mere|mera|meri|hamare)\b", text, re.IGNORECASE) is not None
        and re.search(r"ke\s+pa+s+\b", text, re.IGNORECASE) is not None
    )


def _deal_status(session, speaker, text, language, named, pending) -> str:
    """Confirmed deals of this person, from the database. Phone numbers only for those."""
    rows = session.scalars(
        select(OrderAllocation)
        .join(Order)
        .join(Listing)
        .join(Vendor)
        .where(
            OrderAllocation.status == "confirmed",
            or_(Order.buyer_phone == speaker.phone, Vendor.phone == speaker.phone),
        )
        .order_by(OrderAllocation.id.desc())
        .limit(5)
    ).all()
    if named is not None:
        rows = [
            row for row in rows if named.phone in (row.listing.vendor.phone, row.order.buyer_phone)
        ]
    lines = [_deal_line(row, speaker.phone) for row in rows]
    asked = _asked_name(text) if named is None else None
    if asked is not None:
        # "raju ka number": only deals with Raju, or say nobody of that name is on the board.
        lines = [line for line in lines if asked.casefold() in line.casefold()]
    if lines:
        reply = _phrase("deals_head", language) + "\n" + "\n".join(lines)
    elif named is not None:
        reply = _phrase("no_deal_with", language).format(name=named.name)
        offered = pending is not None and named.phone in {
            row.get("phone")
            for order in (pending.extracted_data or {}).get("orders")
            or [pending.extracted_data or {}]
            for row in order.get("options") or []
        }
        if offered:
            reply = f"{reply} {_phrase('number_after_haan', language)}"
    elif asked is not None:
        reply = _phrase("unknown_trader", language).format(name=asked)
    else:
        reply = _phrase("no_deals", language)
    # Stored as "unknown" so it lends no product to the next line. The open question stays
    # open, so "haan" still answers it.
    return _record(
        session, speaker, text, "unknown", language, "completed", "not_required", reply, None
    )


# "monu ka number", "raju ka contact do", "lucky's number": a name the board does not know.
_ASKED_NAME_RE = re.compile(
    r"\b([a-z]{3,})(?:\s+(?:ka|ki|ke|da)|'s)\s+(?:number|no\b|nmbr|nambar|contact|phone|mobile)",
    re.IGNORECASE,
)
_NOT_NAMES = {"vendor", "seller", "buyer", "uska", "unka", "iska", "inka", "mera", "apna", "bhai",
              "dealer", "party", "wale", "wala", "the", "your", "their", "his", "her", "order",
              "deal", "uske", "unke", "kisan", "mandi", "sabka", "sab", "bechne",
              "lene"}  # fmt: skip


def _asked_name(text: str) -> str | None:
    match = _ASKED_NAME_RE.search(text)
    if match is None:
        return None
    word = match.group(1)
    if word.casefold() in _NOT_NAMES or resolve_product(word):
        return None
    return word.capitalize()


def _deal_line(row: OrderAllocation, phone: str) -> str:
    listing = row.listing
    label = quantity_text(row.allocated_quantity_kg, listing.package_size_kg)
    value = inr(row.allocated_quantity_kg * row.agreed_price_per_kg)
    product = listing.product.canonical_name
    if row.order.buyer_phone == phone:
        return f"{product} {label}: {listing.vendor.name} ({listing.vendor.phone}), ₹{value}"
    buyer = row.order.buyer_name or "Buyer"
    return f"{product} {label}: {buyer} ({row.order.buyer_phone}) ko becha, ₹{value}"


def _vendor_stock(session, speaker, text: str, vendor: Vendor) -> str:
    rows = [
        row
        for row in visible_listings(session)
        if row.vendor_id == vendor.id and row.quantity_available_kg > 0
    ]
    if not rows:
        reply = f"{vendor.name} ke paas abhi koi stock nahi."
    else:
        place = rows[0].vendor.cluster.name if rows[0].vendor.cluster else ""
        lines = [f"{vendor.name}, {place}"]
        for row in rows:
            flag = " HIGH" if row.price_flag == PRICE_HIGH else ""
            lines.append(
                f"{row.product.canonical_name}, "
                f"₹{money(row.normalized_price_per_kg)}/kg, "
                f"₹{money(row.price)}/{row.price_unit}, "
                f"{quantity_text(row.quantity_available_kg, row.package_size_kg)}{flag}"
            )
        reply = "\n".join(lines)
    return _record(
        session,
        speaker,
        text,
        "price_check",
        "hinglish",
        "completed",
        "not_required",
        reply,
        {"kind": "stock", "vendor": vendor.name},
    )


def _remembered_qty(session: Session, phone: str) -> tuple[str, str] | None:
    rows = session.scalars(
        select(Message).where(Message.sender_phone == phone).order_by(Message.id.desc()).limit(8)
    ).all()
    for row in rows:
        data = row.extracted_data or {}
        deals = data.get("orders") or ([data] if data.get("requested_kg") else [])
        for deal in deals:
            parts = str(deal.get("quantity_label") or "").split()
            if len(parts) >= 2 and parts[0][:1].isdigit():
                return parts[0], parts[1]
    return None


def _fill_remembered_qty(session: Session, phone: str, parsed) -> None:
    if any(item.quantity is not None for item in parsed.items):
        return
    remembered = _remembered_qty(session, phone)
    if remembered is None:
        return
    target = next((item for item in parsed.items if item.product), None)
    if target is None:
        return
    target.quantity = Decimal(remembered[0])
    target.quantity_unit = remembered[1]


def _apply_defaults(item: dict, assumptions: list[str]) -> None:
    if item.get("price_unit") == "bag" and not item.get("package_size_kg"):
        default = default_bag_kg(item.get("product"))
        if default is not None:
            item["package_size_kg"] = format(default, "f")
            assumptions.append(f"{item['product']} bag = {format(default, 'f')} kg.")
    if item.get("quantity") and not item.get("quantity_unit"):
        item["quantity_unit"] = _default_unit(item.get("product"))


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


def _warning(session, speaker, draft: dict, language: str) -> str | None:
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
    own = _own_listing_id(session, speaker, product.id)
    flag = classify_price(per_kg, peer_prices(session, product.id, cluster.id, own))
    if flag == PRICE_HIGH:
        return _phrase("high", language)
    if flag == PRICE_LOW:
        return _phrase("low", language)
    return None


def _suggestion(session, speaker, draft: dict) -> str | None:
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
    own = _own_listing_id(session, speaker, product.id)
    return suggestion_line(session, product.id, cluster.id, item["price_unit"], package, own)


def _own_listing_id(session, speaker, product_id: int) -> int | None:
    """The seller's current listing: their old rate is not part of the market they are judged by."""
    vendor = session.scalar(select(Vendor).where(Vendor.phone == speaker.phone))
    listing = None if vendor is None else find_listing(session, vendor.id, product_id)
    return None if listing is None else listing.id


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


def _keep_listing_units(session, speaker: Speaker, item: dict) -> bool:
    """ "DAP ka rate 1300 kar do" keeps the bag unit and size of the listing it changes.

    False when this sender has no active listing of the product to change.
    """
    vendor = session.scalar(select(Vendor).where(Vendor.phone == speaker.phone))
    if vendor is None or not item.get("product"):
        return False
    try:
        product = get_product(session, item["product"])
    except CatalogueError:
        return False
    existing = find_listing(session, vendor.id, product.id)
    if existing is None or existing.status != LISTING_ACTIVE:
        return False
    if item.get("price") and not item.get("price_unit"):
        item["price_unit"] = _likely_unit(session, product, existing, Decimal(item["price"]))
    if item.get("price_unit") == "bag" and not item.get("package_size_kg"):
        if existing.package_size_kg:
            item["package_size_kg"] = format(existing.package_size_kg, "f")
    return True


def _likely_unit(session, product, existing, price: Decimal) -> str:
    """ "rate 1350 kar do" with no unit: per bag or per kg, whichever is nearer the market.

    The listing's own unit is not enough: after "40 per kg", "1350" is still a bag rate.
    """
    bag = existing.package_size_kg or default_bag_kg(product.canonical_name)
    if existing.price_unit not in {"kg", "bag"} or not bag:
        return existing.price_unit
    prices = peer_prices(session, product.id, existing.vendor.cluster_id, existing.id)
    if not prices:
        return existing.price_unit
    market = sorted(prices)[len(prices) // 2]

    def distance(per_kg: Decimal) -> Decimal:
        ratio = per_kg / market
        return ratio if ratio >= 1 else 1 / ratio

    return "bag" if distance(price / bag) < distance(price) else "kg"


def _reply_language(session, phone: str, text: str, detected: str) -> str:
    """One or two words ("fertiliser?", "ok") say little; keep the language of the chat.

    So do product names, numbers and units alone ("DAP 27 rs kilo 100 bag"): with no English
    word like "have" or "need", a Hinglish chat stays Hinglish.
    """
    words = re.findall(r"[a-z]+", text.casefold())
    if detected != "english" or (len(words) > 2 and set(words) & _ENGLISH_WORDS):
        return detected
    earlier = session.scalar(
        select(Message.id).where(Message.sender_phone == phone, Message.original_message != "")
    )
    return detected if earlier is None else _last_language(session, phone)


_ENGLISH_WORDS = {
    "i", "we", "my", "have", "has", "need", "needs", "want", "the", "of", "is", "are", "for",
    "with", "and", "to", "please", "pls", "looking", "sell", "selling", "buy", "buying", "can",
    "do", "what", "how", "much", "any", "anyone", "yes", "change", "remove", "delete", "sold",
    "left", "rupees",
}  # fmt: skip


# ---------------------------------------------------------------- "what is on sale?"

_CATEGORIES = {
    "fertilizer": r"fertili[sz]ers?|\bkhaa?d\b|urvarak|खाद|उर्वरक",
    "seed": r"\bbee?j\b|\bseeds?\b|बीज",
    "crop_protection": r"\bdawai?\b|\bdavai?\b|pesticides?|keetnashak|दवा",
}
_CATEGORY_NAMES = {
    "all": {"hinglish": "maal", "hindi": "माल", "english": "products"},
    "fertilizer": {"hinglish": "khad", "hindi": "खाद", "english": "fertiliser"},
    "seed": {"hinglish": "beej", "hindi": "बीज", "english": "seed"},
    "crop_protection": {"hinglish": "dawai", "hindi": "दवा", "english": "crop protection"},
}
# "kya kya milta hai", "available hai?", "kaun sa maal hai": asks what is on sale.
_BROWSE_RE = re.compile(
    r"kya\s*kya|\bkya\s+(milta|milega|mil\s+raha|available|bik|saman|maal)\b"
    r"|kaun\s*(kaun|sa)\s+(saman|maal|product)|\bavailable\s+(hai|h)\b"
    r"|\bwhat\b.*\b(available|sell|selling|have)\b|क्या\s*क्या|क्या\s+मिल",
    re.IGNORECASE,
)
# "mujhe khareedna hai", "lena hai", "chahiye": wants to buy, has not said what.
_VAGUE_BUY_RE = re.compile(
    r"\bkh(a|aa)?ree?d|\blena\s+hai\b|\bchahiye\b|\bbuy\b|खरीद|चाहिए",
    re.IGNORECASE,
)


def _browse_request(session, phone: str, text: str, pending: Message | None) -> str | None:
    """The category asked about ("all" for anything), or None for a normal message."""
    if re.search(r"\d", text) or resolve_product(text) or _unknown_place(text):
        return None
    for category, pattern in _CATEGORIES.items():
        if re.search(pattern, text, re.IGNORECASE):
            return category
    if _BROWSE_RE.search(text):
        return "all"
    if (
        find_district(text)
        and (_asks_for_product(pending) or _AVAILABLE_RE.search(text))
        and not _open_trade(pending)
        and _previous_product(session, phone) is None
    ):
        # After the list of what is on sale: "lucknow me mil jaayega?" asks for Lucknow's list.
        return "all"
    if (
        _VAGUE_BUY_RE.search(text)
        and not _rejected_place(text)
        and not _open_trade(pending)
        and _previous_product(session, phone) is None
    ):
        return "all"
    return None


def _previous_product(session, phone: str) -> str | None:
    """The product of the line just before, when it was a buy or a rate question.

    "DAP ka rate?" then "chahiye mujhe" is a DAP buy. A listing or an older line is not.
    """
    row = session.scalar(
        select(Message)
        .where(Message.sender_phone == phone, Message.original_message != "")
        .order_by(Message.id.desc())
    )
    if row is None or row.intent not in {"buy", "price_check"}:
        return None
    found = resolve_product(row.original_message or "")
    if found:
        return found
    items = (row.extracted_data or {}).get("items") or []
    return next((item["product"] for item in items if item.get("product")), None)


_AVAILABLE_RE = re.compile(
    r"\bmil(?:ta|ti|te|ega|egi|enge|\s+ja\w*|\s+jayega)?\b|\bavailable\b|\bavl\b"
    r"|\b(?:hai|h)\s+kya\b|मिल|उपलब्ध",
    re.IGNORECASE,
)


def _asks_for_product(pending: Message | None) -> bool:
    """The open question is "what do you need?": a buy with no product yet."""
    if pending is None or pending.processing_status != "needs_input":
        return False
    data = pending.extracted_data or {}
    return data.get("kind") == "buy" and not any(i.get("product") for i in data.get("items", []))


def _open_trade(pending: Message | None) -> bool:
    """An open buy or offer already names the product, so "chahiye" continues it."""
    if pending is None:
        return False
    data = pending.extracted_data or {}
    if data.get("kind") == "deal":
        return True
    return data.get("kind") == "buy" and any(item.get("product") for item in data.get("items", []))


def _catalogue(session, speaker: Speaker, text: str, category: str, language: str) -> str:
    place = _desired_place(text) or resolve_location(text) or speaker.cluster_name or None
    rows = [
        row
        for row in visible_listings(session)
        if (category == "all" or row.product.category == category)
        and row.vendor.phone != speaker.phone
    ]
    names = _CATEGORY_NAMES[category]
    what = names.get(language, names["hinglish"])
    local = [row for row in rows if row.vendor.cluster and row.vendor.cluster.name == place]
    if place is None and rows:
        head = _phrase("catalogue_all", language)
        lines = _catalogue_lines(rows, None, with_district=True)
    elif local:
        head = _phrase("catalogue_local", language)
        lines = _catalogue_lines(local, None)
    elif rows:
        head = _phrase("catalogue_near", language)
        lines = _catalogue_lines(rows, buyer_origin(session, place))
    else:
        head = _phrase("catalogue_empty", language)
        lines = []
    head = head.format(place=place, what=what, What=what.capitalize())
    example = (local or rows)[0].product.canonical_name if (local or rows) else "DAP"
    ask = _phrase("catalogue_ask", language).format(example=example)
    reply = "\n".join([head, *lines, ask])
    # An open buy with no product yet, so a bare "urea" next is the answer.
    draft = {
        "kind": "buy",
        "intent": "buy",
        "language": language,
        "items": [{"location": place}],
        "slot": "product",
    }
    return _record(session, speaker, text, "buy", language, "needs_input", "pending", reply, draft)


def _catalogue_lines(rows: list[Listing], origin, with_district: bool = False) -> list[str]:
    """One line per product: the cheapest rate, or the nearest district when none is local."""
    by_product: dict[str, list[Listing]] = {}
    for row in rows:
        by_product.setdefault(row.product.canonical_name, []).append(row)
    lines = []
    for name in sorted(by_product):
        group = by_product[name]
        if origin is None:
            best = min(group, key=lambda row: row.normalized_price_per_kg)
            sellers = len(group)
            if with_district:
                lines.append(
                    f"• {name}: ₹{money(best.price)}/{best.price_unit} se "
                    f"({best.vendor.cluster.name}), {sellers} vendor{'s' if sellers > 1 else ''}"
                )
                continue
            lines.append(
                f"• {name}: ₹{money(best.price)}/{best.price_unit} se, "
                f"{sellers} vendor{'s' if sellers > 1 else ''}"
            )
            continue
        best = min(
            group,
            key=lambda row: (distance_km(origin, row.vendor.cluster), row.normalized_price_per_kg),
        )
        km = round(distance_km(origin, best.vendor.cluster))
        lines.append(
            f"• {name}: ₹{money(best.price)}/{best.price_unit}, "
            f"{best.vendor.cluster.name} ({km} km)"
        )
    return lines


def _none_line(session, product: str, language: str) -> str:
    """Nobody sells this product: say so, and name what is on the board."""
    line = _phrase("none", language).format(product=product)
    others = sorted({row.product.canonical_name for row in visible_listings(session)})
    if others:
        line = f"{line} {_phrase('on_board', language).format(products=', '.join(others))}"
    return line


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
            if item.get("add") and item.get("total"):
                parts.append(f"+{amount} {unit} = {item['total']}")  # "+100 bag = 300 bag"
            else:
                parts.append(f"{amount} {unit}".strip())
        if item.get("location"):
            parts.append(item["location"])
        lines.append(", ".join(part for part in parts if part))
    return "\n".join(lines)


_COVERED = "Lucknow, Barabanki, Sitapur, Unnao, Hardoi, Raebareli, Sultanpur"


def _carry_context(session: Session, phone: str, parsed):
    """Fill a follow-up that omitted the product or district already in the chat."""
    if any(item.product for item in parsed.items) and parsed.location:
        return parsed
    product, location = _last_trade(session, phone)
    if product and not any(item.product for item in parsed.items):
        if parsed.items:
            parsed.items[0].product = product
        else:
            parsed.items = [ExtractedItem(product=product)]
    if location and not parsed.location:
        parsed.location = location
    return parsed


def _last_trade(session: Session, phone: str) -> tuple[str | None, str | None]:
    rows = session.scalars(
        select(Message).where(Message.sender_phone == phone).order_by(Message.id.desc()).limit(8)
    ).all()
    product = None
    location = None
    rejected: set[str] = set()
    for row in rows:
        said = row.original_message or ""
        turned_down = _rejected_place(said)
        if turned_down:
            rejected.add(turned_down)
        if row.intent == "unknown":
            # "gehu ki roti kha li" must not make the next "chahiye" a wheat order.
            continue
        data = row.extracted_data or {}
        if product is None:
            product = resolve_product(said)
        if location is None:
            found = resolve_location(said)
            if found is None:
                found = data.get("location")
            if found and found not in rejected:
                location = found
        for item in data.get("items") or []:
            if product is None and item.get("product"):
                product = item["product"]
            if location is None and item.get("location") not in rejected:
                if item.get("location"):
                    location = item["location"]
        if product and location:
            break
    return product, location


HISTORY_TURNS = 5  # each turn is the user's line plus the bot's reply


def _history(session: Session, phone: str, limit: int = HISTORY_TURNS) -> str:
    rows = session.scalars(
        select(Message)
        .where(Message.sender_phone == phone)
        .order_by(Message.id.desc())
        .limit(limit)
    ).all()
    lines = []
    for row in reversed(rows):
        if row.original_message:
            lines.append(f"User: {row.original_message}")
        if row.reply_text:
            reply = " ".join(row.reply_text.split())
            # Long enough to keep the numbered offers, so "2 wala" and "Anita wala" make sense.
            if len(reply) > 400:
                reply = reply[:400] + "..."
            lines.append(f"Bot: {reply}")
    return "\n".join(lines)


# Words that sit before "me" without being a place: "5 lakh me", "free me", "cash me".
_NOT_PLACES = {
    "lakh",
    "hazar",
    "hazaar",
    "hajar",
    "free",
    "sasta",
    "saste",
    "mehenga",
    "mehnga",
    "kitne",
    "jitne",
    "rate",
    "bhav",
    "price",
    "market",
    "mandi",
    "bazar",
    "bazaar",
    "dukan",
    "dukaan",
    "shop",
    "ghar",
    "gaon",
    "shahar",
    "sheher",
    "jaldi",
    "abhi",
    "total",
    "cash",
    "udhaar",
    "udhar",
    "credit",
    "advance",
    "paise",
    "rupaye",
    "rupay",
    "rupees",
    "bori",
    "bags",
    "katta",
    "stock",
    "time",
    "din",
    "mahine",
    "hafte",
}


def _place_phrases(text: str) -> list[str]:
    found = []
    for match in re.finditer(r"(\d\s*)?([A-Za-z\u0900-\u097F]{4,})\s+me\b", text, re.IGNORECASE):
        token = match.group(2)
        if match.group(1) or token.casefold() in _NOT_PLACES or resolve_product(token):
            continue
        found.append(token)
    return found


def _unknown_place(text: str) -> str | None:
    for token in _place_phrases(text):
        if resolve_location(token) is None and find_district(token) is None:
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
    far = _far_district(text)
    if far is not None:
        return far[0]  # any UP district; distances are counted from it
    district = find_district(text)
    if district and is_market(district) and district != rejected:
        if re.search(r"\bse\s+(hu|hoon|hun)\b|district|zila|jila", text, re.IGNORECASE):
            return district  # "lucknow se hu"
    return None


# (phone, district, market, km) for the message being handled, so its reply says why
# the offers come from another district. One per thread, as Streamlit runs each in its own.
_FAR: ContextVar[tuple[str, str, str, int] | None] = ContextVar("far", default=None)


def _far_district(text: str) -> tuple[str, str, int] | None:
    """A UP district with no market: (district, nearest market, km)."""
    rejected = _rejected_place(text)
    for district in find_districts(text):
        if is_market(district) or district == rejected:
            continue
        market, km = nearest_market(district)
        return district, market, km
    return None


def _settle_place(speaker: Speaker, text: str, parsed) -> None:
    """The place named in the message wins over the saved district.

    Any UP district counts ("mau se hu"). A buyer's distances are measured from it; a
    seller's stock goes to the nearest market (see _start_listing). A place the model
    returned that is not a UP district is dropped.
    """
    _FAR.set(None)
    far = _far_district(text)
    if far is not None:
        district, market, km = far
        parsed.location = district
        _FAR.set((speaker.phone, district, market, km))  # said only if they are listing
        return
    if parsed.location and resolve_location(parsed.location) is None:
        parsed.location = find_district(parsed.location)
    if parsed.location is None:
        parsed.location = _desired_place(text)


def _is_price_question(text: str) -> bool:
    if re.search(r"se\s+kam|se\s+zyada|se\s+sasta", text, re.IGNORECASE):
        return True
    # "total stock in lucknow", "kitna stock hai": a look at the board, not a listing.
    return re.search(r"\d", text) is None and (
        re.search(
            r"total\s+stock|stock\s+(?:kitna|in|available)|kitna\s+stock|kitna\s+bacha",
            text,
            re.IGNORECASE,
        )
        is not None
    )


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
    wants = re.search(r"chahiye|chaiye|chahye|kharid|lena\b", text, re.IGNORECASE) is not None
    has_qty = any(item.quantity for item in parsed.items)
    if (_is_price_question(text) or parsed.intent == "price_check") and not (wants and has_qty):
        if pending is not None:
            _close(pending, "completed", "not_required", "")
        if not any(item.product for item in parsed.items):
            parsed = extract_message(text)
        parsed.intent = "price_check"
        return _price_check(session, speaker, text, parsed)
    if (
        pending is not None
        and parsed.intent not in _LISTING_INTENTS
        and any(item.product and item.quantity for item in parsed.items)
    ):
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


def _claim(session: Session, pending: Message) -> bool:
    """Take the open offer in one database step, so two quick "haan"s cannot both confirm it.

    Each chat message runs in its own Streamlit thread. Both threads can read the same open
    offer; only the one whose UPDATE still finds it open wins.
    """
    claimed = session.execute(
        update(Message)
        .where(
            Message.id == pending.id,
            Message.processing_status == "awaiting_confirmation",
        )
        .values(processing_status="completed")
        .execution_options(synchronize_session=False)
    ).rowcount
    session.commit()
    return claimed == 1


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
    far = _FAR.get()
    if far is not None and far[0] == speaker.phone:
        _FAR.set(None)
        if intent in _LISTING_INTENTS:
            note = _phrase("far_listing", language)
            reply = f"{note.format(district=far[1], market=far[2], km=far[3])}\n{reply}"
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
    is_order = (pending.extracted_data or {}).get("kind") == "deal"
    reply = _phrase("order_cancelled" if is_order else "rejected", language)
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


def _slot_phrase(slot: str | None) -> str:
    return "ask_product_plain" if slot == "product" else f"ask_{slot}"


def _phrase(key: str, language: str) -> str:
    table = PHRASES[key]
    return table.get(language, table["hinglish"])


PHRASES = {
    "pick": {
        "english": (
            "Haan = {plan}, total ₹{total}. Or reply 1 / 2 / 3 for one vendor. Nahi = cancel."
        ),
        "hindi": "हाँ = {plan}, कुल ₹{total}. या एक विक्रेता के लिए 1 / 2 / 3 लिखो. नहीं = रद्द.",
        "hinglish": (
            "Haan = {plan}, kul ₹{total}. Ya ek vendor ke liye 1 / 2 / 3 likho. Nahi = cancel."
        ),
    },
    "pick_one": {
        "english": "Haan = {plan}, total ₹{total}. Nahi = cancel.",
        "hindi": "हाँ = {plan}, कुल ₹{total}. नहीं = रद्द.",
        "hinglish": "Haan = {plan}, kul ₹{total}. Nahi = cancel.",
    },
    "vendor_deal": {
        "english": (
            "New order: {buyer} ({phone}) took {qty} {product}, ₹{value}. Stock left: {left}."
        ),
        "hindi": "नया ऑर्डर: {buyer} ({phone}) ने {qty} {product} लिया, ₹{value}. बचा स्टॉक: {left}.",
        "hinglish": (
            "Naya order: {buyer} ({phone}) ne {qty} {product} liya, ₹{value}. Bacha stock: {left}."
        ),
    },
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
    "not_yours": {
        "english": (
            "You have no {product} listing on the board. A listing can be removed only by the"
            " vendor who posted it."
        ),
        "hindi": (
            "बोर्ड पर आपकी कोई {product} लिस्टिंग नहीं है. लिस्टिंग वही विक्रेता हटा सकता है जिसने डाली है."
        ),
        "hinglish": (
            "Aapki koi {product} listing board pe nahi hai. Listing sirf wahi vendor hata sakta"
            " hai jisne daali hai."
        ),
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
        "english": "Nobody is selling {product} right now.",
        "hindi": "अभी कोई {product} नहीं बेच रहा.",
        "hinglish": "Abhi koi {product} nahi bech raha.",
    },
    "far_listing": {
        "english": (
            "{district} is not a market yet. Listing it in the nearest one, {market} (~{km} km)."
        ),
        "hindi": "{district} अभी मंडी नहीं है. लिस्टिंग सबसे पास {market} (~{km} km) में लगेगी.",
        "hinglish": (
            "{district} abhi market nahi hai. Listing sabse paas {market} (~{km} km) me lagegi."
        ),
    },
    "ask_place": {
        "english": "Which district are you in? Example: Mau",
        "hindi": "आप किस जिले से हो? जैसे: मऊ",
        "hinglish": "Aap kis district se ho? Jaise: Mau, Lucknow",
    },
    "ask_listing_place": {
        "english": "Which district is the stock in? Example: DAP 1350 me 40 bag hai, Lucknow",
        "hindi": "माल किस जिले में है? जैसे: DAP 1350 में 40 बैग है, लखनऊ",
        "hinglish": "Maal kis district me hai? Jaise: DAP 1350 me 40 bag hai, Lucknow",
    },
    "on_board": {
        "english": "On the board: {products}.",
        "hindi": "बोर्ड पर है: {products}.",
        "hinglish": "Board pe hai: {products}.",
    },
    "catalogue_local": {
        "english": "{What} on sale in {place}:",
        "hindi": "{place} में अभी यह {what} मिल रहा है:",
        "hinglish": "{place} me abhi yeh {what} mil raha hai:",
    },
    "catalogue_all": {
        "english": "{What} on sale now. Tell me your district for the nearest:",
        "hindi": "अभी यह {what} मिल रहा है. सबसे पास के लिए अपना जिला बताओ:",
        "hinglish": "Abhi yeh {what} mil raha hai. Sabse paas ke liye apna district batao:",
    },
    "catalogue_near": {
        "english": "No {what} in {place} right now. Nearest:",
        "hindi": "{place} में अभी {what} नहीं है. सबसे पास:",
        "hinglish": "{place} me abhi {what} nahi hai. Sabse paas:",
    },
    "catalogue_empty": {
        "english": "No {what} on sale right now.",
        "hindi": "अभी कोई {what} नहीं बिक रहा.",
        "hinglish": "Abhi koi {what} nahi bik raha.",
    },
    "catalogue_ask": {
        "english": "What do you need? Example: {example} 20 bag chahiye",
        "hindi": "क्या चाहिए? जैसे: {example} 20 बैग चाहिए",
        "hinglish": "Kya chahiye? Jaise: {example} 20 bag chahiye",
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
    "order_cancelled": {
        "english": "Okay, order cancelled. No stock was taken.",
        "hindi": "ठीक है, ऑर्डर रद्द. कोई स्टॉक नहीं कटा.",
        "hinglish": "Theek hai, order cancel. Koi stock nahi kata.",
    },
    "already_done": {
        "english": "Already done. See the deal above.",
        "hindi": "यह पहले ही हो गया. ऊपर सौदा देखें.",
        "hinglish": "Yeh ho chuka hai. Upar deal dekho.",
    },
    "nothing_open": {
        "english": "Nothing is waiting for a yes. Send a listing, a rate check, or a buy.",
        "hindi": "अभी हाँ के लिए कुछ नहीं है. लिस्टिंग, रेट या खरीद लिखो.",
        "hinglish": "Abhi Haan ke liye kuch khula nahi hai. Listing, rate ya kharid likho.",
    },
    "deals_head": {
        "english": "Your confirmed deals:",
        "hindi": "आपके पक्के सौदे:",
        "hinglish": "Aapke pakke deal:",
    },
    "no_deals": {
        "english": "You have no confirmed deal yet.",
        "hindi": "अभी कोई पक्का सौदा नहीं है.",
        "hinglish": "Abhi koi pakka deal nahi hai.",
    },
    "no_deal_with": {
        "english": "No confirmed deal with {name}. A number is shared only after a deal.",
        "hindi": "{name} के साथ कोई पक्का सौदा नहीं है. नंबर सौदा पक्का होने पर मिलता है.",
        "hinglish": (
            "{name} ke saath koi pakka deal nahi hai. Number deal pakka hone par milta hai."
        ),
    },
    "unknown_trader": {
        "english": (
            "There is no trader called {name} on the board. A number is shared only after a deal."
        ),
        "hindi": "{name} नाम का कोई व्यापारी बोर्ड पर नहीं है. नंबर सौदा पक्का होने पर मिलता है.",
        "hinglish": (
            "{name} naam ka koi vendor board pe nahi hai. Number deal pakka hone par milta hai."
        ),
    },
    "number_after_haan": {
        "english": "Reply Haan to the offer to get it.",
        "hindi": "ऑफर पर हाँ लिखो, नंबर मिल जाएगा.",
        "hinglish": "Offer pe Haan likho, number mil jayega.",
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
    "rate_moved": {
        "english": "{vendor} changed the {product} rate: {old} → {new}. Here is the offer now.",
        "hindi": "{vendor} ने {product} का रेट बदला: {old} → {new}. अब का ऑफर यह है.",
        "hinglish": "{vendor} ne {product} ka rate badla: {old} → {new}. Ab ka offer yeh hai.",
    },
    "replaces": {
        "english": "You already list {product} ({before}). Haan replaces it.",
        "hindi": "आपकी {product} लिस्टिंग पहले से है ({before}). हाँ करने पर यह उसे बदल देगा.",
        "hinglish": (
            "Aapki {product} listing pehle se hai ({before}). Haan karne par ye usko badal dega."
        ),
    },
    "adds_stock": {
        "english": "Your {product} was {before}; the stock becomes {total}.",
        "hindi": "आपका {product} पहले {before} था; अब कुल {total} होगा.",
        "hinglish": "Aapka {product} pehle {before} tha; ab kul {total} hoga.",
    },
    "high": {
        "english": "This rate is far above other sellers.",
        "hindi": "यह रेट बाकी विक्रेताओं से काफी ज्यादा है.",
        "hinglish": "Yeh rate baaki sellers se kaafi high hai.",
    },
    "low": {
        "english": "This rate is far below other sellers.",
        "hindi": "यह रेट बाकी विक्रेताओं से काफी कम है.",
        "hinglish": "Yeh rate baaki sellers se kaafi low hai.",
    },
    "one_product": {
        "english": "Send {products} in a separate message.",
        "hindi": "{products} अलग संदेश में भेजो.",
        "hinglish": "{products} alag message me bhejo.",
    },
}
