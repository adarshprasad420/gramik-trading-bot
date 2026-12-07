"""Replies that were bad in a live test chat, with the LLM over its daily limit (rules only).

The lines below are invented in the same style; none is copied into a prompt.
"""

from app.services.chat import Speaker, handle_message

RAMESH = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
SUNIL = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")


def test_rate_update_keeps_the_bag_unit(session):
    handle_message(session, RAMESH, "DAP 1320 me 40 bag hai")
    handle_message(session, RAMESH, "haan")
    reply = handle_message(session, RAMESH, "DAP ka rate 1300 kar do")
    assert "₹1300/bag" in reply
    assert "/unit" not in reply
    assert "₹1300/bag" in handle_message(session, RAMESH, "haan")


def test_product_nobody_sells_names_what_is_on_the_board(session):
    reply = handle_message(session, SUNIL, "Paddy seed 10 bag chahiye")
    assert "Abhi koi Paddy Seed nahi bech raha" in reply
    assert "DAP" in reply
    assert "cluster" not in reply


def test_category_question_lists_local_fertiliser(session):
    reply = handle_message(session, SUNIL, "khad lucknow me?")
    assert "Lucknow me abhi yeh khad mil raha hai" in reply
    assert "DAP" in reply and "Urea" in reply
    assert "Kya chahiye?" in reply


def test_category_with_nothing_local_shows_the_nearest(session):
    # Ramesh's own DAP is not offered to him, so nothing is left in Barabanki.
    reply = handle_message(session, RAMESH, "khad hai kya?")
    assert "Barabanki me abhi khad nahi hai. Sabse paas" in reply
    assert "Lucknow (26 km)" in reply


def test_one_english_word_keeps_the_chat_language(session):
    handle_message(session, SUNIL, "DAP ka rate kya hai")
    reply = handle_message(session, SUNIL, "fertiliser?")
    assert "Kya chahiye?" in reply
    assert "What do you need" not in reply


def test_available_question_is_a_buyer_asking_what_is_on_sale(session):
    reply = handle_message(session, SUNIL, "available hai? tabhi to khareedunga")
    assert "Rate kya hai" not in reply
    assert "mil raha hai" in reply


def test_wants_to_buy_without_a_product_gets_the_list(session):
    reply = handle_message(session, SUNIL, "are mujhe khareedna hai")
    assert "Listing, rate" not in reply
    assert "Kya chahiye?" in reply


def test_a_product_after_the_list_is_a_buy(session):
    handle_message(session, SUNIL, "kya kya milta hai")
    reply = handle_message(session, SUNIL, "urea")
    assert "Urea" in reply and "Kitne bag" in reply


def test_quantity_after_the_list_completes_the_buy(session):
    handle_message(session, SUNIL, "kya kya milta hai")
    handle_message(session, SUNIL, "urea")
    reply = handle_message(session, SUNIL, "20 bag")
    assert "Abdul Khan" in reply
    assert "Sahi hai" in reply or "Haan" in reply


def test_chahiye_right_after_a_rate_question_keeps_the_product(session):
    handle_message(session, SUNIL, "urea ka rate?")
    reply = handle_message(session, SUNIL, "chahiye mujhe")
    assert "Urea" in reply
    assert "mil raha hai" not in reply


def test_rate_change_with_nothing_listed_becomes_a_new_listing(session):
    newcomer = Speaker(name="Nandan", phone="9000000003", cluster_name="Lucknow")
    reply = handle_message(session, newcomer, "DAP ka rate 1300 kar do")
    assert "/unit" not in reply
    assert "Kitna stock" in reply
    done = handle_message(session, newcomer, "50 bag")
    assert "₹1300/bag" in done and "50 bag" in done and "Sahi hai" in done
    assert "Lag gaya" in handle_message(session, newcomer, "haan")


def test_rate_change_after_removal_is_a_new_listing(session):
    handle_message(session, RAMESH, "DAP 1320 me 40 bag hai")
    handle_message(session, RAMESH, "haan")
    handle_message(session, RAMESH, "DAP khatam, hata do")
    handle_message(session, RAMESH, "haan")
    reply = handle_message(session, RAMESH, "DAP ka rate 1300 kar do")
    assert "Kitna stock" in reply


def test_numbers_and_units_alone_keep_the_hinglish_chat(session):
    handle_message(session, RAMESH, "SSP 510 me 12 bag hai")
    handle_message(session, RAMESH, "nahi")
    reply = handle_message(session, RAMESH, "DAP 27 rs kilo 100 bag")
    assert "Sahi hai?" in reply
    assert "Is this correct" not in reply


def test_an_english_sentence_still_gets_english(session):
    handle_message(session, RAMESH, "SSP 510 me 12 bag hai")
    handle_message(session, RAMESH, "nahi")
    reply = handle_message(session, RAMESH, "I have 100 bags of urea at 270 per bag")
    assert "Is this correct?" in reply


def test_rate_answer_that_also_gives_the_stock(session):
    newcomer = Speaker(name="Nandan", phone="9000000003", cluster_name="Lucknow")
    assert "Rate kya hai" in handle_message(session, newcomer, "DAP hai")
    reply = handle_message(session, newcomer, "1350 me 100 bag")
    assert "₹1350/bag, 100 bag" in reply and "Sahi hai?" in reply


def test_dono_buys_the_same_quantity_of_both(session):
    reply = handle_message(session, SUNIL, "dap aur urea dono 20 bag chahiye")
    assert "DAP, 20 bag" in reply and "Urea, 20 bag" in reply
    done = handle_message(session, SUNIL, "haan")
    assert "DAP deal pakka" in done and "Urea deal pakka" in done


def test_dono_lists_the_same_stock_of_both(session):
    reply = handle_message(session, RAMESH, "DAP 27/kg aur urea 6 rs kilo, dono 100 bag")
    assert "DAP, ₹27/kg, 100 bag" in reply and "Urea, ₹6/kg, 100 bag" in reply
