"""Every change is logged, and the right people are told: rival sellers and waiting buyers."""

from decimal import Decimal

from app.database.models import Interest, ListingEvent, Message, Order
from app.services.chat import Speaker, handle_message

RAMESH = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
IMRAN = Speaker(name="Imran Ali", phone="9810000002", cluster_name="Lucknow")
ANITA = Speaker(name="Anita Sharma", phone="9810000005", cluster_name="Lucknow")
DEEPAK = "9810000006"
SURESH = "9810000003"  # sells urea in Sitapur, 80 km away
SUNIL = Speaker(name="Sunil", phone="9811111111", cluster_name="Lucknow")
GEETA = Speaker(name="Geeta", phone="9811111112", cluster_name="Hardoi")


def _alerts(session, phone: str) -> list[str]:
    rows = session.query(Message).filter_by(sender_phone=phone, original_message="").all()
    return [row.reply_text for row in rows if (row.extracted_data or {}).get("kind") == "alert"]


def _say(session, speaker: Speaker, *texts: str) -> str:
    reply = ""
    for text in texts:
        reply = handle_message(session, speaker, text)
    return reply


def test_every_change_is_logged_with_before_and_after(session):
    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    event = session.query(ListingEvent).order_by(ListingEvent.id.desc()).first()
    assert event.kind == "updated" and event.vendor.name == "Anita Sharma"
    assert event.old_price_per_kg == Decimal("27.2") and event.new_price_per_kg == Decimal("26.4")
    assert event.old_quantity_kg == event.new_quantity_kg == Decimal("3000")


def test_a_new_lowest_rate_is_told_to_every_nearby_seller(session):
    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    told = _alerts(session, IMRAN.phone)
    assert told == [
        "Lucknow DAP: Anita Sharma ne rate ₹1360 → ₹1320/bag kiya. "
        "Aapka rate ₹1330/bag. Ab aap 4 sellers me #2 par ho. Sabse kam rate ab ₹1320/bag."
    ]
    # Barabanki is 26 km from Lucknow: the same buyers, so Ramesh hears it too.
    assert "#3 par ho" in _alerts(session, RAMESH.phone)[0]
    assert len(_alerts(session, DEEPAK)) == 1
    assert _alerts(session, ANITA.phone) == []  # nobody is told about their own change
    assert _alerts(session, SURESH) == []  # another product, another district
    event = session.query(ListingEvent).order_by(ListingEvent.id.desc()).first()
    assert {row["name"] for row in event.notified} == {"Imran Ali", "Ramesh Yadav", "Deepak Verma"}


def test_a_cut_that_moves_nobody_is_not_sent(session):
    """Anita stays third at ₹1355. Sellers ₹50 apart would otherwise ping each other all day."""
    _say(session, ANITA, "DAP ka rate 1355 kar do", "haan")
    assert _alerts(session, IMRAN.phone) == _alerts(session, RAMESH.phone) == []
    assert session.query(ListingEvent).filter_by(kind="updated").count() == 1  # still logged


def test_a_stock_change_alone_tells_no_seller(session):
    _say(session, ANITA, "DAP 1360 me 100 bag hai", "haan")
    assert _alerts(session, IMRAN.phone) == []


def test_a_buyer_who_asked_the_rate_hears_when_it_drops(session):
    _say(session, SUNIL, "DAP ka rate kya hai")
    _say(session, IMRAN, "DAP ka rate 1300 kar do", "haan")
    assert _alerts(session, SUNIL.phone) == [
        "Rate kam hua: DAP ab ₹1300/bag, Imran Ali, Lucknow. Stock 80 bag. "
        "Lena ho to likho: DAP 20 bag chahiye"
    ]


def test_a_rise_or_a_dearer_seller_is_not_news_for_a_buyer(session):
    _say(session, SUNIL, "DAP ka rate kya hai")
    _say(session, IMRAN, "DAP ka rate 1340 kar do", "haan")  # a rise
    _say(session, ANITA, "DAP ka rate 1345 kar do", "haan")  # a cut, but Imran is still cheaper
    assert _alerts(session, SUNIL.phone) == []


def test_a_buyer_who_bought_is_left_alone(session):
    _say(session, SUNIL, "DAP 20 bag chahiye", "haan")
    assert session.query(Interest).filter_by(buyer_phone=SUNIL.phone).count() == 0
    _say(session, IMRAN, "DAP ka rate 1300 kar do", "haan")
    assert _alerts(session, SUNIL.phone) == []


def test_a_buyer_nobody_could_serve_hears_when_stock_arrives(session):
    reply = _say(session, GEETA, "Paddy seed 10 bag chahiye")
    assert "nahi" in reply.casefold()
    waiting = session.query(Interest).filter_by(buyer_phone=GEETA.phone).one()
    assert waiting.product.canonical_name == "Paddy Seed" and waiting.district == "Hardoi"
    _say(session, IMRAN, "Paddy seed 900 me 40 bag hai", "haan")
    (told,) = _alerts(session, GEETA.phone)
    assert told.startswith("Naya stock: Paddy Seed ₹900/bag")
    assert "Imran Ali, Lucknow (101 km)" in told and "bhaada" in told


def test_a_sell_out_moves_the_sellers_below_up(session):
    _say(session, SUNIL, "DAP 250 bag chahiye", "haan")  # Imran 80 (all he has) + Ramesh 170
    (told,) = _alerts(session, ANITA.phone)
    assert told.startswith("Lucknow DAP: Imran Ali ka stock bik gaya.")
    assert "Ab aap 3 sellers me #2 par ho" in told
    assert "#1 par ho" in _alerts(session, RAMESH.phone)[0]
    assert _alerts(session, IMRAN.phone) == []
    kinds = [row.kind for row in session.query(ListingEvent).filter_by(kind="sold")]
    assert len(kinds) == 2


def test_a_sale_that_leaves_stock_tells_no_seller(session):
    _say(session, SUNIL, "DAP 20 bag chahiye", "haan")
    assert _alerts(session, ANITA.phone) == _alerts(session, RAMESH.phone) == []


def test_cooldown_holds_back_a_second_alert_for_the_same_product(session, monkeypatch):
    monkeypatch.setattr("app.core.config.ALERT_COOLDOWN_SECONDS", 600)
    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    _say(session, ANITA, "DAP ka rate 1310 kar do", "haan")
    assert len(_alerts(session, IMRAN.phone)) == 1


def test_haan_after_the_rate_moved_shows_the_new_offer_and_cuts_nothing(session):
    offer = _say(session, SUNIL, "DAP 50 bag chahiye")
    assert "Imran Ali 50 bag, kul ₹66,500" in offer
    _say(session, IMRAN, "DAP ka rate 1400 kar do", "haan")
    reply = _say(session, SUNIL, "haan")
    assert reply.startswith("Imran Ali ne DAP ka rate badla: ₹1330/bag → ₹1400/bag.")
    assert "Ramesh Yadav 50 bag, kul ₹67,500" in reply  # the cheapest now, freight counted
    assert session.query(Order).count() == 0
    assert "deal pakka" in _say(session, SUNIL, "haan")
    assert session.query(Order).count() == 1


def test_the_suggested_median_ignores_a_flagged_rate(session):
    """Lucknow has Imran at ₹1330 and Deepak, flagged HIGH, at ₹2000. Their middle is no guide."""
    reply = _say(session, ANITA, "DAP ka rate 1300 kar do")
    assert "₹1665" not in reply
    assert "Median, all districts ₹1340/bag." in reply  # Imran ₹1330 and Ramesh ₹1350


# ---------------------------------------------------------------- what the screens show


def test_the_feed_says_what_changed_and_who_was_told(session):
    from app.services import live

    _say(session, SUNIL, "DAP ka rate kya hai")
    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    top = live.feed(session, limit=1)[0]
    assert (top["Seller"], top["Product"], top["District"]) == ("Anita Sharma", "DAP", "Lucknow")
    assert top["Change"] == "Rate ₹1360 → ₹1320/bag (↓ ₹40)"
    assert top["Alert sent to"] == "Ramesh Yadav, Imran Ali, Deepak Verma (sellers); Sunil (buyer)"
    # Only what is new since the last look: this is how the screen raises a toast.
    assert live.feed(session, after_id=top["id"]) == []


def test_the_ladder_ranks_sellers_and_shows_the_gap_to_the_lowest(session):
    from app.services import live

    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    rows = live.ladder(session, "DAP")
    assert [(row["#"], row["Seller"], row["Rate"], row["Above lowest"]) for row in rows] == [
        (1, "Anita Sharma", "₹1320/bag", "lowest"),
        (2, "Imran Ali", "₹1330/bag", "+₹10"),
        (3, "Ramesh Yadav", "₹1350/bag", "+₹30"),
        (4, "Deepak Verma", "₹2000/bag", "+₹680"),
    ]
    assert rows[0]["Last change"].startswith("↓ ₹40 · ") and rows[3]["Flag"] == "HIGH"
    # The ₹2000 outlier is flagged, so it is not part of the gap between real rivals.
    assert live.spread(session, "DAP") == {
        "sellers": 3,
        "lowest": "₹1320/bag",
        "highest": "₹1350/bag",
        "gap": "₹30",
    }
    assert [row["Seller"] for row in live.ladder(session, "DAP", "Barabanki")] == ["Ramesh Yadav"]


def test_a_per_kg_seller_is_compared_in_bags_like_everyone_else(session):
    from app.services import live

    _say(session, RAMESH, "DAP 27 per kg 100 bag hai", "haan")
    ramesh = next(row for row in live.ladder(session, "DAP") if row["Seller"] == "Ramesh Yadav")
    assert ramesh["Rate"] == "₹1350/bag"


def test_a_sold_out_seller_stays_on_the_ladder_without_a_rank(session):
    from app.services import live

    _say(session, SUNIL, "DAP 250 bag chahiye", "haan")
    imran = next(row for row in live.ladder(session, "DAP") if row["Seller"] == "Imran Ali")
    assert imran["#"] is None and imran["Stock"] == "0 (sold out)"
    assert live.feed(session, limit=2)[1]["Change"] == "Sold 80 bag, sold out"


def test_gramik_sees_the_headline_numbers_and_the_demand_nobody_serves(session):
    from app.services import live

    _say(session, GEETA, "Paddy seed 10 bag chahiye")
    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    _say(session, SUNIL, "DAP 250 bag chahiye", "haan")
    figures = live.numbers(session)
    assert figures["Rate changes (1 h)"] == "1"
    assert figures["Deals (24 h)"] == "1 · ₹3,34,100"  # Anita 60 + Imran 80 + Ramesh 110
    assert figures["Sold out"] == "2" and figures["Buyers waiting"] == "1"
    (geeta,) = live.waiting(session)
    assert (geeta["Buyer"], geeta["Product"], geeta["Wants"]) == ("Geeta", "Paddy Seed", "10 bag")
    assert geeta["Lowest rate now"] == "no seller"


def test_the_rate_chart_has_one_step_per_change_and_no_flagged_seller(session):
    from app.services import live

    _say(session, ANITA, "DAP ka rate 1320 kar do", "haan")
    _say(session, ANITA, "DAP 1320 me 90 bag hai", "haan")  # stock only: not a step
    points = live.rate_history(session, "DAP")
    assert {row["seller"] for row in points} == {"Anita Sharma", "Imran Ali", "Ramesh Yadav"}
    steps = [row["rate"] for row in points if row["seller"] == "Anita Sharma" and row["change"]]
    assert steps == [1360.0, 1320.0]
    # A colour slot belongs to the seller, whatever his rank is today.
    assert live.seller_slots(session, "DAP")["Ramesh Yadav"] == 0


def test_ago_is_coarse_so_the_screen_does_not_redraw_every_second():
    from datetime import UTC, datetime, timedelta

    from app.services.live import ago

    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert ago(now - timedelta(seconds=4), now) == "just now"
    assert ago(now - timedelta(seconds=37), now) == "30 s ago"
    assert ago(now - timedelta(minutes=5, seconds=10), now) == "5 min ago"
    assert ago(now - timedelta(hours=3), now) == "3 h ago"
