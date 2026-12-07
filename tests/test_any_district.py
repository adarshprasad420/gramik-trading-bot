"""A buyer from any UP district, or one the bot knows nothing about yet."""

import pytest

from app.services.chat import Speaker, handle_message
from app.services.places import find_district, nearest_market

GEETA = Speaker(name="Geeta", phone="9811111112", cluster_name="Hardoi")
GUEST = Speaker(name="New buyer", phone="9999900001", cluster_name="")


@pytest.mark.parametrize(
    ("text", "district"),
    [
        ("dap chahiye mujhe mau district se hu", "Mau"),
        ("banaras se hu", "Varanasi"),
        ("allahabad me chahiye", "Prayagraj"),
        ("kanpur dehat me", "Kanpur Dehat"),
        ("basti district se hu", "Basti"),
        ("ek banda bola dap chahiye", None),  # "banda" is a word, not the district here
        ("mausam acha hai", None),
    ],
)
def test_any_up_district_is_found(text, district):
    assert find_district(text) == district


def test_nearest_market_for_mau_is_sultanpur():
    market, km = nearest_market("Mau")
    assert market == "Sultanpur" and 100 < km < 200


def test_buyer_naming_their_district_beats_the_saved_one(session):
    reply = handle_message(session, GEETA, "dap chahiye mujhe mau district se hu")
    assert "DAP, Mau" in reply
    assert "Hardoi" not in reply


def test_every_distance_is_from_the_buyers_own_district(session):
    """Deoria to Lucknow is about 284 km. Not Sultanpur to Lucknow (129 km)."""
    reply = handle_message(session, GEETA, "urea deoriya me chahiye 50 kg")
    assert "Deoria me Urea nahi hai" in reply
    assert "Lucknow (28" in reply  # the nearest stock, measured from Deoria
    assert "129 km" not in reply and "Sultanpur" not in reply


def test_typed_fast_chahiye_still_buys_with_freight_from_deoria(session):
    reply = handle_message(session, GUEST, "urea deoriya me chchiye 50 kg")
    assert "1) Abdul Khan, Lucknow" in reply and "284 km" in reply
    assert "+₹51.16 bhaada" in reply  # ₹0.004 × 284 km × 45 kg bag


def test_far_buyer_gets_offers_from_the_nearest_markets(session):
    handle_message(session, GEETA, "dap chahiye mujhe mau district se hu")
    offers = handle_message(session, GEETA, "30 bag")
    assert "Sahi hai" in offers or "Haan" in offers
    assert "₹" in offers


def test_covered_district_in_the_message_wins(session):
    reply = handle_message(session, GEETA, "lucknow se hu, DAP 10 bag chahiye")
    assert "Imran Ali" in reply


def test_new_buyer_is_asked_their_district(session):
    reply = handle_message(session, GUEST, "DAP 30 bag chahiye")
    assert "Aap kis district se ho?" in reply
    offers = handle_message(session, GUEST, "mau")
    assert "Mau me DAP nahi hai" in offers
    assert "₹" in offers


def test_new_buyer_saying_the_district_up_front(session):
    reply = handle_message(session, GUEST, "DAP 30 bag chahiye, Mau se hu")
    assert "Mau me DAP nahi hai" in reply and "₹" in reply


def test_new_buyer_rate_question_shows_every_district(session):
    reply = handle_message(session, GUEST, "DAP ka rate kya hai")
    assert "sab districts" in reply
    assert "(Lucknow)" in reply


def test_new_buyer_catalogue_shows_every_district(session):
    reply = handle_message(session, GUEST, "khad kya kya milta hai")
    assert "apna district batao" in reply
    assert "(Lucknow)" in reply
    product = handle_message(session, GUEST, "urea")
    assert "Aap kis district se ho?" in product


def test_new_buyer_cannot_list_without_a_district(session):
    reply = handle_message(session, GUEST, "DAP 1300 me 40 bag hai")
    assert "Maal kis district me hai?" in reply


def test_seller_in_a_far_district_is_told_where_it_lists(session):
    seller = Speaker(name="Ravi", phone="9000000010", cluster_name="")
    reply = handle_message(session, seller, "DAP 1300 me 40 bag hai, mau me")
    assert "Mau abhi market nahi hai" in reply
    assert "Sultanpur" in reply


def test_new_buyer_naming_a_market_without_me_or_se(session):
    handle_message(session, GUEST, "DAP 30 bag chahiye")
    reply = handle_message(session, GUEST, "DAP 30 bag chahiye lucknow")
    assert "Aap kis district" not in reply
    assert "Imran Ali" in reply


def test_rate_question_while_the_district_is_asked(session):
    handle_message(session, GUEST, "DAP 30 bag chahiye")
    reply = handle_message(session, GUEST, "DAP ka rate kya hai")
    assert "Aap kis district" not in reply
    assert "sab districts" in reply


def test_new_seller_answering_the_district_keeps_the_listing(session):
    handle_message(session, GUEST, "SSP 510 me 12 bag hai")
    reply = handle_message(session, GUEST, "hardoi")
    assert "SSP, 50 kg, ₹510/bag, 12 bag, Hardoi" in reply and "Sahi hai" in reply
    assert "Lag gaya" in handle_message(session, GUEST, "haan")


def test_new_seller_from_a_far_district_lists_in_the_nearest_market(session):
    handle_message(session, GUEST, "SSP 510 me 12 bag hai")
    reply = handle_message(session, GUEST, "mau me hai")
    assert "Sultanpur" in reply and "Sahi hai" in reply
