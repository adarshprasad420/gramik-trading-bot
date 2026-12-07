from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.database.models import Listing, Order, Vendor
from app.services.chat import Speaker, handle_message
from app.services.inventory import visible_listings
from app.services.matching import match_product


def _ssp(session):
    return [
        row for row in visible_listings(session, "Sitapur") if row.product.canonical_name == "SSP"
    ]


def test_database_rejects_bad_stock_and_duplicate_listings(session):
    vendor = session.query(Vendor).filter_by(phone="9810000001").one()
    product_id = vendor.listings[0].product_id
    session.add(
        Listing(
            vendor_id=vendor.id,
            product_id=product_id,
            price=Decimal("10"),
            price_unit="kg",
            quantity_available_kg=Decimal("1"),
            normalized_price_per_kg=Decimal("10"),
            status="active",
            price_flag="unknown",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()

    order = Order(
        buyer_location="Lucknow",
        product_id=product_id,
        requested_quantity_kg=Decimal("0"),
        status="pending",
    )
    session.add(order)
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_listing_is_not_public_until_haan(session):
    speaker = Speaker(name="New Vendor", phone="9810000099", cluster_name="Sitapur")
    reply = handle_message(session, speaker, "SSP 510 me 12 bag hai")
    assert "Haan" in reply or "हाँ" in reply
    assert _ssp(session) == []
    handle_message(session, speaker, "nahi")
    assert _ssp(session) == []

    handle_message(session, speaker, "SSP 510 me 12 bag hai")
    published = handle_message(session, speaker, "haan")
    assert "Lag gaya" in published
    board = _ssp(session)
    assert len(board) == 1
    assert board[0].price == Decimal("510.00")
    listing_id = board[0].id

    handle_message(session, speaker, "SSP rate change karke 490 kar do")
    handle_message(session, speaker, "haan")
    session.expire_all()
    updated = session.get(Listing, listing_id)
    assert updated.price == Decimal("490.00")
    assert updated.status == "active"

    handle_message(session, speaker, "SSP khatam, hata do")
    handle_message(session, speaker, "haan")
    session.expire_all()
    assert session.get(Listing, listing_id).status == "removed"


def test_outlier_is_flagged_and_stale_listing_drops_off(session):
    lucknow = visible_listings(session, "Lucknow")
    deepak = next(row for row in lucknow if row.vendor.name == "Deepak Verma")
    assert deepak.price_flag == "high"
    assert all(row.product.canonical_name != "NPK" for row in visible_listings(session))


def test_split_order_uses_cheapest_stock_and_cuts_inventory(session):
    from app.database.models import Product

    product = session.query(Product).filter_by(canonical_name="DAP").one()
    from app.database.models import Cluster

    lucknow = session.query(Cluster).filter_by(name="Lucknow").one()
    result = match_product(
        session,
        product=product,
        buyer_cluster=lucknow,
        requested_kg=Decimal("12500"),
    )
    assert [leg.listing.vendor.name for leg in result.plan] == ["Imran Ali", "Ramesh Yadav"]
    assert result.plan[0].quantity_kg == Decimal("4000.000")
    assert result.plan[1].quantity_kg == Decimal("8500.000")

    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    reply = handle_message(session, buyer, "DAP 250 bag chahiye")
    assert "Imran Ali" in reply
    assert "Ramesh Yadav" in reply
    assert "9810000002" not in reply
    confirmed = handle_message(session, buyer, "haan")
    assert "9810000002" in confirmed
    assert "9810000001" in confirmed

    session.expire_all()
    imran = session.query(Vendor).filter_by(phone="9810000002").one()
    ramesh = session.query(Vendor).filter_by(phone="9810000001").one()
    imran_stock = next(
        row.quantity_available_kg for row in imran.listings if row.product_id == product.id
    )
    ramesh_stock = next(
        row.quantity_available_kg for row in ramesh.listings if row.product_id == product.id
    )
    assert imran_stock == Decimal("0.000")
    assert ramesh_stock == Decimal("1500.000")


def test_buyer_slang_is_not_treated_as_a_stock_question(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    first = handle_message(session, buyer, "barabanki me 30/kg dap urea chahiye")
    assert "stock" not in first.casefold()
    assert "DAP" in first and "Urea" in first
    assert "Barabanki" in first
    assert "30" in first
    second = handle_message(session, buyer, "stock hai nhi mujhe chahiye")
    assert "stock" not in second.casefold()
    assert "DAP" in second and "Urea" in second
    assert "kg" in second.casefold()


def test_named_vendor_is_the_only_offer(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "DAP 50 bag chahiye")
    reply = handle_message(session, buyer, "sirf imran se chaihiye")
    assert "Imran Ali" in reply
    assert "Anita" not in reply
    assert "Deepak" not in reply
    assert "Stock badal" not in reply
    assert "Haan" in reply


def test_stock_question_is_one_vendor(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    reply = handle_message(session, buyer, "abhi ka stock btaao imran ka")
    assert "Imran Ali" in reply
    assert "Anita" not in reply
    assert "80 bag" in reply
    assert "26.60/kg" in reply


def test_a_product_name_asks_the_rate_not_for_a_selling_price(session, monkeypatch):
    from app.intelligence.parser import extract_message
    from app.intelligence.reader import ReadResult

    def reader(text, context=None, history=None):
        parsed = extract_message(text)
        parsed.intent = "new_listing"
        return ReadResult(relevant=True, reply=None, extraction=parsed)

    monkeypatch.setattr("app.services.chat.read_turn", reader)
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    reply = handle_message(session, buyer, "dap")
    assert "Rate kya hai" not in reply
    assert "Imran" in reply


def test_nhi_chahiye_leaves_the_rate_question(session):
    vendor = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
    asked = handle_message(session, vendor, "DAP hai")
    assert "Rate kya hai" in asked
    reply = handle_message(session, vendor, "nhi chahiye")
    assert "Rate kya hai" not in reply
    assert "Theek hai" in reply


def test_a_rate_ceiling_is_not_a_stock_question(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "DAP hai")
    ceiling = handle_message(session, buyer, "dap milega 200/kg se kam me?")
    assert "Kitna stock" not in ceiling
    assert "Rate kya hai" not in ceiling
    assert "Imran" in ceiling
    follow = handle_message(session, buyer, "are bhai chahiye mujhe")
    assert "DAP" in follow
    assert "Kya kharidna" not in follow
    assert "kitne bag" in follow.casefold()  # DAP is sold in bags


def test_follow_up_keeps_the_product_and_shows_per_kg(session):
    speaker = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
    handle_message(session, speaker, "urea in lucknow 45/kg se kam")
    reply = handle_message(session, speaker, "kitne ka milega per kg?")
    assert "Kaun sa product" not in reply
    assert "Urea" in reply
    assert "Lucknow" in reply
    assert "Abdul Khan" in reply
    assert "5.89/kg" in reply


def test_later_message_replaces_the_open_question(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "barabanki me 30/kg dap urea chahiye")
    bags = handle_message(session, buyer, "2000 dap bag")
    assert "2000 bag" in bags
    assert "Kitna kg" not in bags
    assert "₹30/kg" not in bags

    handle_message(session, buyer, "nahi")
    place = handle_message(session, buyer, "barabanki nhi bhai deoriya me chahiye")
    # Deoria has no market. The buyer's district is Deoria; distances are counted from it.
    assert "DAP, Deoria" in place
    assert "Kitna kg" not in place

    rates = handle_message(session, buyer, "urea dap 45/kg se kam hai lucknow me?")
    assert "Kitna kg" not in rates
    assert "se kam" in rates
    assert "Barabanki" not in rates


def test_quantity_follow_up_is_not_thrown_away(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "barabanki me 30/kg dap urea chahiye")
    reply = handle_message(session, buyer, "20 kg abhi to")
    assert "Listing, rate" not in reply
    assert "20 kg" in reply
    assert "DAP" in reply


def test_irrelevant_chat_does_not_create_a_listing(session, monkeypatch):
    from app.intelligence.reader import ReadResult
    from app.intelligence.schemas import Extraction

    def chatter(text, context=None, history=None):
        return ReadResult(
            relevant=False,
            reply="Kaam ki baat likho: bechna hai ya kharidna hai.",
            extraction=Extraction(intent="unknown", language="hinglish", raw_text=text),
        )

    monkeypatch.setattr("app.services.chat.read_turn", chatter)
    vendor = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
    before = session.query(Listing).count()
    reply = handle_message(session, vendor, "bhai kya haal hai mast mausam hai")
    assert "kharidna" in reply
    assert session.query(Listing).count() == before


def test_empty_cluster_names_the_nearest_and_unknown_product_has_nobody(session):
    buyer = Speaker(name="Geeta", phone="9811111112", cluster_name="Hardoi")
    reply = handle_message(session, buyer, "DAP 10 bag chahiye")
    assert "Hardoi" in reply
    assert "Lucknow" in reply
    nowhere = handle_message(session, buyer, "nahi")
    assert "order cancel" in nowhere
    missing = handle_message(session, buyer, "Paddy seed 10 bag chahiye")
    assert "nahi" in missing.casefold() or "नहीं" in missing


def test_sold_out_vendor_stays_on_the_board_but_is_never_offered(session):
    from app.services.inventory import sold_out_listings

    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "DAP 250 bag chahiye")
    handle_message(session, buyer, "haan")
    assert [row.vendor.name for row in sold_out_listings(session)] == ["Imran Ali"]
    assert "Imran" not in handle_message(session, buyer, "DAP 10 bag chahiye")
