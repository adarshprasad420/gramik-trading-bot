"""Off-topic and tricky chat, through the real reader (rules: conftest clears the LLM key)."""

from decimal import Decimal

import pytest

from app.database.models import Listing, Order, Vendor
from app.intelligence.reader import LLMBusy, ReadResult, read_turn
from app.intelligence.schemas import ExtractedItem, Extraction
from app.services.chat import Speaker, handle_message


def _vendor():
    return Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")


def _board(session):
    session.expire_all()
    rows = session.query(Listing).order_by(Listing.id).all()
    return [(r.id, r.price, r.quantity_available_kg, r.status) for r in rows]


OFF_TOPIC = [
    "hello",
    "namaste ji",
    "bhai kya haal hai",
    "mera number 9876543210 hai save kar lo",
    "kal 5 baje milte hai",
    "India 250/3 score kya hai",
    "aaj 200 rupaye ka petrol dala",
    "lucknow me bahut traffic hai aaj",
    "cement 350 me 100 bag hai",
    "tum bekar ho",
    "asdfgh",
    "?",
    "123",
    "😂😂",
    "haan",
    "nahi",
]


@pytest.mark.parametrize("text", OFF_TOPIC)
def test_off_topic_then_haan_changes_nothing(session, text):
    board = _board(session)
    orders = session.query(Order).count()
    handle_message(session, _vendor(), text)
    handle_message(session, _vendor(), "haan")
    assert _board(session) == board
    assert session.query(Order).count() == orders


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hello", "Send a listing"),
        ("Good morning sir", "Send a listing"),
        ("bhai kya haal hai", "Listing, rate"),
        ("नमस्ते भाई, कैसे हो?", "लिस्टिंग"),
    ],
)
def test_off_topic_reply_uses_the_senders_language(session, text, expected):
    assert expected in handle_message(session, _vendor(), text)


def test_open_buy_question_does_not_turn_a_listing_into_a_buy(session):
    vendor = _vendor()
    asked = handle_message(session, vendor, "mobile phone chahiye 2")
    assert "product" in asked.casefold()
    reply = handle_message(session, vendor, "DAP 1400 me 50 bag hai")
    # A read-back of his own listing, not a list of sellers.
    assert "₹1400/bag" in reply
    assert "1)" not in reply
    handle_message(session, vendor, "haan")
    session.expire_all()
    ramesh = session.query(Vendor).filter_by(phone=vendor.phone).one()
    dap = next(row for row in ramesh.listings if row.product.canonical_name == "DAP")
    assert dap.price == Decimal("1400.00")
    assert dap.quantity_available_kg == Decimal("2500.000")
    assert session.query(Order).count() == 0


def test_buyer_is_never_offered_his_own_stock(session):
    # Ramesh holds 200 bags of DAP in Barabanki and asks to buy DAP there.
    reply = handle_message(session, _vendor(), "DAP 250 bag chahiye Barabanki")
    assert "Ramesh Yadav" not in reply
    assert "Imran Ali" in reply


@pytest.mark.parametrize("text", ["tractor 5 lakh me bechna hai", "free me urea de do"])
def test_ordinary_words_are_not_read_as_districts(session, text):
    reply = handle_message(session, _vendor(), text)
    assert "board pe nahi hai. Districts" not in reply


def test_a_real_unknown_district_is_still_named(session):
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    reply = handle_message(session, buyer, "deoriya me dap chahiye")
    assert "deoriya board pe nahi hai" in reply.casefold()


def test_off_topic_product_word_is_not_carried_into_the_next_buy(session, monkeypatch):
    def reader(text, context=None, history=None):
        if "roti" in text:
            extraction = Extraction(intent="unknown", language="hinglish", raw_text=text)
            return ReadResult(relevant=False, reply=None, extraction=extraction)
        extraction = Extraction(
            intent="buy",
            language="hinglish",
            items=[ExtractedItem(quantity=Decimal("2"), quantity_unit="bag")],
            raw_text=text,
        )
        return ReadResult(relevant=True, reply=None, extraction=extraction)

    monkeypatch.setattr("app.services.chat.read_turn", reader)
    buyer = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
    handle_message(session, buyer, "gehu ki roti kha li")
    reply = handle_message(session, buyer, "mobile phone chahiye 2")
    assert "Wheat Seed" not in reply


def test_model_reply_in_the_wrong_script_is_replaced(monkeypatch):
    monkeypatch.setattr("app.intelligence.reader.LLM_API_KEY", "test-key")

    def drifted(text, context, history):
        extraction = Extraction(intent="unknown", language="hindi", raw_text=text)
        return ReadResult(relevant=False, reply="कृपया बताइए", extraction=extraction)

    monkeypatch.setattr("app.intelligence.reader._read_with_model", drifted)
    english = read_turn("thanks, ok")
    assert english.extraction.language == "english"
    assert english.reply is None
    hindi = read_turn("धन्यवाद भाई")
    assert hindi.extraction.language == "hindi"
    assert hindi.reply == "कृपया बताइए"


def test_model_call_is_retried_once_before_rules(monkeypatch):
    monkeypatch.setattr("app.intelligence.reader.LLM_API_KEY", "test-key")
    waits = []
    monkeypatch.setattr("app.intelligence.reader.time.sleep", waits.append)
    calls = []

    def flaky(text, context, history):
        calls.append(text)
        if len(calls) == 1:
            raise LLMBusy("LLM HTTP 429", wait=3)
        extraction = Extraction(
            intent="buy",
            language="hinglish",
            items=[ExtractedItem(product="Urea", quantity=Decimal("5"), quantity_unit="bag")],
            raw_text=text,
        )
        return ReadResult(relevant=True, reply=None, extraction=extraction)

    monkeypatch.setattr("app.intelligence.reader._read_with_model", flaky)
    result = read_turn("urea 5 bag chahiye")
    assert len(calls) == 2
    assert waits == [2.0]  # the server asked for 3 s; replies wait at most 2 s
    assert result.extraction.intent == "buy"
