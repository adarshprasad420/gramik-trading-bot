"""Deal notices to vendors, landed-cost ranking, and the checks on what the LLM returns."""

import json
from decimal import Decimal

from app.database.models import Cluster, Message, Product
from app.intelligence.reader import _parse_model_json, numbers_in
from app.services.chat import Speaker, handle_message
from app.services.format import inr
from app.services.matching import match_product


def _model(**data) -> str:
    base = {
        "relevant": True,
        "reply": None,
        "intent": "new_listing",
        "language": "hinglish",
        "location": None,
        "sender_name": None,
        "items": [],
    }
    base.update(data)
    return json.dumps(base)


def test_vendor_is_told_about_the_deal(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "DAP 250 bag chahiye")
    handle_message(session, buyer, "haan")
    notices = (
        session.query(Message)
        .filter(Message.sender_phone == "9810000002", Message.original_message == "")
        .all()
    )
    assert len(notices) == 1
    text = notices[0].reply_text
    assert "Sunil" in text and "9811111111" in text
    assert "80 bag" in text
    assert "1,06,400" in text  # 80 bags x ₹1330


def test_reply_shows_plan_total_and_how_to_pick(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    reply = handle_message(session, buyer, "DAP 250 bag chahiye")
    assert "kul ₹3,35,900" in reply  # 80 x 1330 + 170 x 1350 = 106400 + 229500
    assert "1 / 2 / 3" in reply
    assert "bhaada" in reply  # Ramesh is in Barabanki, so freight is shown


def test_one_vendor_who_can_fill_beats_a_split(session):
    product = session.query(Product).filter_by(canonical_name="DAP").one()
    lucknow = session.query(Cluster).filter_by(name="Lucknow").one()
    result = match_product(
        session, product=product, buyer_cluster=lucknow, requested_kg=Decimal("5000")
    )
    # Imran is cheapest but has 4000 kg. Ramesh can fill 5000 kg alone.
    assert [leg.listing.vendor.name for leg in result.plan] == ["Ramesh Yadav"]
    assert result.options[0].listing.vendor.name == "Imran Ali"


def test_landed_cost_counts_freight(session):
    product = session.query(Product).filter_by(canonical_name="DAP").one()
    hardoi = session.query(Cluster).filter_by(name="Hardoi").one()
    result = match_product(
        session, product=product, buyer_cluster=hardoi, requested_kg=Decimal("500")
    )
    for offer in result.options:
        assert offer.landed_per_kg > offer.listing.normalized_price_per_kg


def test_indian_grouping():
    assert inr(Decimal("333350")) == "3,33,350"
    assert inr(Decimal("13800")) == "13,800"
    assert inr(Decimal("950")) == "950"


def test_numbers_in_text_include_commas_devanagari_and_hazar():
    found = numbers_in("DAP ₹1,350/- २०० बोरी, 2 hz urea")
    assert {Decimal("1350"), Decimal("200"), Decimal("2000")} <= found


def test_model_number_not_in_the_message_is_dropped():
    content = _model(
        items=[
            {
                "product": "DAP",
                "price": 1350,
                "price_unit": "bag",
                "package_size_kg": 50,
                "quantity": 200,
                "quantity_unit": "bag",
            }
        ]
    )
    result = _parse_model_json(content, "DAP 27 rs kilo 200 bag hai")
    item = result.extraction.items[0]
    assert item.price is None  # the model converted 27/kg to 1350/bag; the bot must ask
    assert item.quantity == Decimal("200")
    assert item.package_size_kg is None


def test_model_missing_unit_is_taken_from_the_rules():
    content = _model(
        items=[
            {
                "product": "Urea",
                "price": 6,
                "price_unit": None,
                "package_size_kg": None,
                "quantity": 200,
                "quantity_unit": None,
            }
        ]
    )
    result = _parse_model_json(content, "Mere paas 200 kg urea hai, 6 rupaye kilo")
    item = result.extraction.items[0]
    assert item.price_unit == "kg"
    assert item.quantity_unit == "kg"


def test_model_that_drops_the_product_gets_it_back_from_the_rules():
    content = _model(intent="price_check", location="Lucknow", items=[])
    result = _parse_model_json(content, "aaj dap ka kya rate chal rha h lko me")
    assert [item.product for item in result.extraction.items] == ["DAP"]


def test_model_sender_name_must_be_written():
    content = _model(sender_name="Ramesh", items=[{"product": "DAP"}])
    assert _parse_model_json(content, "DAP hai").extraction.sender_name is None
    named = _parse_model_json(content, "Main Ramesh hoon, DAP hai")
    assert named.extraction.sender_name == "Ramesh"


def test_clear_trade_wins_when_the_model_calls_it_off_topic():
    content = _model(relevant=False, reply="Kya bechna hai?", intent="unknown", items=[])
    trade = _parse_model_json(content, "DAP wala post hata do, maal khatam")
    assert trade.relevant
    assert trade.extraction.intent == "remove_listing"
    assert [item.product for item in trade.extraction.items] == ["DAP"]
    chatter = _parse_model_json(content, "DAP wale bhaiya ka phone nahi lag raha")
    assert not chatter.relevant
