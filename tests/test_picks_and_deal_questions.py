"""A buyer picks an offer in their own words, then asks about the deal.

Replays a real test chat where the bot lost the offer on "2 ka lena hai" and
answered "anita ka number?" with a generic line.
"""

import pytest

from app.intelligence.reader import picked_option
from app.services.chat import Speaker, handle_message

ANITA_PHONE = "9810000005"


def _buyer() -> Speaker:
    # Ramesh is a Barabanki vendor buying in Lucknow, as in the real chat. His own DAP is
    # never offered to him, so the offers are Imran, Anita, Deepak.
    return Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2", 2),
        ("2 ka lena hai", 2),
        ("btaaya to 100 kg chahiye 2 number se", 2),
        ("option 3", 3),
        ("1 number wala", 1),
        ("dusra wala lena hai", 2),
        ("DAP 100 bag chahiye", None),
        ("2 bag chahiye", None),
    ],
)
def test_option_is_read_from_how_people_pick(text, expected):
    assert picked_option(text) == expected


def test_buyer_picks_option_two_in_words(session):
    buyer = _buyer()
    handle_message(session, buyer, "dap hai? lucknow")
    offers = handle_message(session, buyer, "100 bag chahiye")
    assert "2) Anita Sharma" in offers

    reply = handle_message(session, buyer, "2 ka lena hai")
    # The offer is kept and narrowed to Anita, who has 60 bags. No new question.
    assert "Anita Sharma" in reply and "60 bag" in reply
    assert "3000 kg" not in reply  # counted in Anita's 50 kg bags
    assert "1 / 2 / 3" not in reply  # only one vendor left to pick
    assert "Kitna" not in reply
    assert "Imran" not in reply

    deal = handle_message(session, buyer, "haan")
    assert "Anita Sharma" in deal and ANITA_PHONE in deal


def test_pick_with_a_new_quantity_requotes_that_vendor(session):
    buyer = _buyer()
    handle_message(session, buyer, "DAP 100 bag chahiye lucknow")
    reply = handle_message(session, buyer, "btaaya to 100 kg chahiye 2 number se")
    assert "Anita Sharma" in reply and "100 kg" in reply
    assert "kul ₹2,720" in reply  # 100 kg at ₹27.20/kg; the total was ₹0 before
    assert "Imran" not in reply


def test_number_is_not_shared_before_a_deal(session):
    buyer = _buyer()
    handle_message(session, buyer, "DAP 100 bag chahiye lucknow")
    reply = handle_message(session, buyer, "anita ka number?")
    assert ANITA_PHONE not in reply
    assert "pakka" in reply and "Haan" in reply
    # The offer is still open: haan confirms it.
    assert "deal pakka" in handle_message(session, buyer, "haan")


def test_deal_questions_are_answered_from_confirmed_deals(session):
    buyer = _buyer()
    handle_message(session, buyer, "DAP 100 bag chahiye lucknow")
    handle_message(session, buyer, "2 ka lena hai")
    handle_message(session, buyer, "haan")

    number = handle_message(session, buyer, "anita ka number?")
    assert ANITA_PHONE in number and "60 bag" in number

    status = handle_message(session, buyer, "mere 20 bag anita ke pass hai?")
    assert "Rate kya hai" not in status
    assert "Anita Sharma" in status and "60 bag" in status


def test_no_deal_with_a_vendor_says_so(session):
    reply = handle_message(session, _buyer(), "imran ka number?")
    assert "Imran Ali ke saath koi pakka deal nahi hai" in reply
    assert "9810000002" not in reply


def test_history_carries_the_offer_list(session):
    from app.services.chat import HISTORY_TURNS, _history

    buyer = _buyer()
    handle_message(session, buyer, "DAP 100 bag chahiye lucknow")
    assert HISTORY_TURNS >= 10
    assert "3) Deepak Verma" in _history(session, buyer.phone)
