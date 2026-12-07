"""A buyer's chat that wanders: an unknown name, an off-topic question, then browsing.

The lines are invented in the style of a live test; none is copied into a prompt.
"""

from sqlalchemy import select

from app.database.models import Listing, Vendor
from app.services.chat import Speaker, handle_message

ASHA = Speaker(name="Asha", phone="9000000055", cluster_name="Hardoi")
SUNIL = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")


def test_number_of_a_name_nobody_has(session):
    reply = handle_message(session, ASHA, "bhai monu ka number kya hai")
    assert "Monu naam ka koi vendor board pe nahi hai" in reply


def test_place_after_the_list_shows_that_place(session):
    handle_message(session, ASHA, "kuch kharidna hai")
    reply = handle_message(session, ASHA, "lucknow me mil jaayega?")
    assert "Lucknow me abhi yeh maal mil raha hai" in reply
    assert "Which product" not in reply and "Kaun sa" not in reply
    offers = handle_message(session, ASHA, "urea 10 bag chahiye")
    assert "Urea, 10 bag, Lucknow" in offers


def test_one_english_question_does_not_turn_the_chat_english(session):
    handle_message(session, ASHA, "bhai monu ka number kya hai")
    handle_message(session, ASHA, "DAP ka rate kya hai")
    handle_message(session, ASHA, "what is the tallest mountain")
    reply = handle_message(session, ASHA, "buy")
    assert "Kya chahiye?" in reply
    assert "What do you need" not in reply


def test_open_question_answered_in_hinglish_gets_hinglish(session):
    handle_message(session, ASHA, "i want to buy")
    reply = handle_message(session, ASHA, "urea chahiye mujhe")
    assert "Kitne bag" in reply


def test_picking_an_offer_by_number_says_bags(session):
    handle_message(session, SUNIL, "urea 150 bag chahiye")
    reply = handle_message(session, SUNIL, "1")
    assert "Abdul Khan 150 bag" in reply
    assert "6750 kg" not in reply


def test_sold_out_vendor_leaves_the_board_and_can_list_again(session):
    handle_message(session, SUNIL, "urea 150 bag chahiye")
    handle_message(session, SUNIL, "1")
    abdul = session.scalar(select(Vendor).where(Vendor.phone == "9810000004"))
    urea = next(row for row in abdul.listings if row.product.canonical_name == "Urea")
    assert urea.quantity_available_kg == 0
    seller = Speaker(name="Abdul Khan", phone="9810000004", cluster_name="Lucknow")
    handle_message(session, seller, "Urea 268 me 100 bag hai")
    assert "Lag gaya" in handle_message(session, seller, "haan")
    session.expire_all()
    assert session.get(Listing, urea.id).quantity_available_kg == 4500
