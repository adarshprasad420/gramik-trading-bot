"""Bugs found by chatting in the app with the LLM over its daily limit (rules only)."""

from decimal import Decimal

from sqlalchemy.orm import sessionmaker

from app.database.models import Listing, Message
from app.database.session import init_db, make_engine
from app.services.chat import Speaker, _apply_pending, _pending, handle_message

IMRAN = Speaker(name="Imran Ali", phone="9810000002", cluster_name="Lucknow")
GEETA = Speaker(name="Geeta", phone="9822222222", cluster_name="Hardoi")


def _dap_stock(session) -> Decimal:
    rows = session.query(Listing).filter(Listing.product.has(canonical_name="DAP")).all()
    return sum((row.quantity_available_kg for row in rows), Decimal("0"))


def test_two_quick_haans_confirm_once(tmp_path):
    """Two Streamlit threads read the same open offer. Only one may confirm it."""
    engine = make_engine(f"sqlite:///{tmp_path / 'race.db'}")
    init_db(engine, seed=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    first, second = factory(), factory()
    handle_message(first, IMRAN, "DAP 2 bag chahiye lucknow")
    first.commit()
    before = _dap_stock(first)

    # Both threads see the offer as open before either has confirmed.
    offer_a = _pending(first, IMRAN.phone)
    offer_b = _pending(second, IMRAN.phone)
    assert offer_a.id == offer_b.id
    reply_a = _apply_pending(first, IMRAN, offer_a)
    first.commit()
    reply_b = _apply_pending(second, IMRAN, offer_b)
    second.commit()

    assert "pakka" in reply_a
    assert "ho chuka" in reply_b
    first.expire_all()
    after = _dap_stock(first)
    assert before - after == Decimal("100")  # 2 bags of 50 kg, once
    first.close()
    second.close()
    engine.dispose()


def test_haan_with_nothing_open_says_so(session):
    reply = handle_message(session, IMRAN, "haan")
    assert "kuch khula nahi" in reply


def test_a_part_bag_is_rounded_up_to_whole_bags(session):
    reply = handle_message(session, IMRAN, "DAP 35 kg chahiye lucknow")
    assert "35 kg → 1 bag (50 kg)" in reply


def test_a_bare_number_for_fertiliser_means_bags(session):
    reply = handle_message(session, IMRAN, "DAP 3 chahiye lucknow")
    assert "3 bag" in reply


def test_product_typo_is_understood(session):
    handle_message(session, GEETA, "hardoi se thoda aage chahiye")
    reply = handle_message(session, GEETA, "ures")
    assert "Urea" in reply
    assert "Saman" not in reply


def test_product_question_never_shows_a_placeholder(session):
    vendor = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
    replies = [
        handle_message(session, vendor, text)
        for text in ("1350 me 20 bag hai", "total stock in lucknow")
    ]
    assert all("{" not in reply for reply in replies)


def test_quantity_with_a_rate_question_stays_a_buy(session):
    handle_message(session, GEETA, "urea chahiye bhai")
    reply = handle_message(session, GEETA, "120 kg chahiye kya rate hai lucknow me")
    assert "Kitna kg" not in reply
    assert "120 kg" in reply


def test_pick_by_name_with_se(session):
    handle_message(session, IMRAN, "DAP 2 bag chahiye lucknow")
    reply = handle_message(session, IMRAN, "anita se dila do")
    assert "Anita Sharma" in reply
    assert "Deepak" not in reply
    assert session.query(Message).count() > 0


def test_no_to_an_order_says_order_cancelled(session):
    handle_message(session, IMRAN, "DAP 2 bag chahiye lucknow")
    reply = handle_message(session, IMRAN, "nahi")
    assert "order cancel" in reply
    assert "publish" not in reply


def test_stock_question_shows_the_board(session):
    reply = handle_message(session, GEETA, "DAP total stock in lucknow")
    assert "Rate kya hai" not in reply and "What is the rate" not in reply
    assert "Imran Ali" in reply
