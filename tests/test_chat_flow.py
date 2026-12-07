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


def test_unknown_name_after_a_deal_is_not_answered_with_every_deal(session):
    handle_message(session, SUNIL, "urea 10 bag chahiye")
    handle_message(session, SUNIL, "haan")
    reply = handle_message(session, SUNIL, "raju ka number do")
    assert "Raju naam ka koi vendor board pe nahi hai" in reply
    assert "9810000004" not in reply
    mine = handle_message(session, SUNIL, "abdul ka number do")
    assert "9810000004" in mine


def test_my_order_number_still_lists_my_deals(session):
    handle_message(session, SUNIL, "urea 10 bag chahiye")
    handle_message(session, SUNIL, "haan")
    reply = handle_message(session, SUNIL, "mera order ka number kya hai")
    assert "naam ka koi vendor" not in reply


AYU = Speaker(name="Ayu", phone="9000000066", cluster_name="Raebareli")


def _district_of(session, phone):
    vendor = session.scalar(select(Vendor).where(Vendor.phone == phone))
    return vendor.cluster.name


def test_someone_elses_listing_is_refused_before_haan(session):
    handle_message(session, AYU, "urea 510 me 200 kg hai")
    handle_message(session, AYU, "haan")
    reply = handle_message(session, AYU, "hardoi ka dap hata do")
    assert "Aapki koi DAP listing board pe nahi hai" in reply
    assert "Sahi hai" not in reply
    # Her own stock stays where she listed it.
    assert _district_of(session, AYU.phone) == "Raebareli"


def test_removing_own_listing_still_asks_and_works(session):
    handle_message(session, AYU, "urea 510 me 200 kg hai")
    handle_message(session, AYU, "haan")
    assert "Sahi hai" in handle_message(session, AYU, "urea khatam, hata do")
    assert "hata diya" in handle_message(session, AYU, "haan")


def test_update_naming_another_district_does_not_move_the_vendor(session):
    handle_message(session, AYU, "urea 510 me 200 kg hai")
    handle_message(session, AYU, "haan")
    handle_message(session, AYU, "hardoi wala urea rate 500 kar do")
    handle_message(session, AYU, "haan")
    assert _district_of(session, AYU.phone) == "Raebareli"


def _ramesh_dap(session):
    from app.database.models import Listing, Product, Vendor

    session.expire_all()
    vendor = session.query(Vendor).filter_by(phone="9810000001").one()
    product = session.query(Product).filter_by(canonical_name="DAP").one()
    return session.query(Listing).filter_by(vendor_id=vendor.id, product_id=product.id).one()


def test_more_bags_are_added_to_the_listing_not_put_in_its_place(session):
    from app.services.format import quantity_text

    ramesh = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
    reply = handle_message(session, ramesh, "more dap 100 bags at 40 per kg")
    assert "was ₹1350/bag, 200 bag" in reply and "becomes 300 bag" in reply
    assert "far above other sellers" in reply  # ₹40/kg vs about ₹27/kg everywhere else
    assert "+100 bag = 300 bag" in handle_message(session, ramesh, "haan")
    listing = _ramesh_dap(session)
    assert quantity_text(listing.quantity_available_kg, listing.package_size_kg) == "300 bag"
    assert listing.price_flag == "high"

    # The listing is now per kg, but "1350" is a bag rate: ₹1350/kg would be absurd.
    assert "₹1350/bag" in handle_message(session, ramesh, "DAP ka rate 1350 kar do")
    handle_message(session, ramesh, "haan")
    listing = _ramesh_dap(session)
    assert listing.price_unit == "bag" and listing.price_flag == "ok"


def test_a_second_listing_of_the_same_product_says_it_replaces_the_first(session):
    from app.services.format import quantity_text

    ramesh = Speaker(name="Ramesh Yadav", phone="9810000001", cluster_name="Barabanki")
    reply = handle_message(session, ramesh, "DAP 1340 me 50 bag hai")
    assert "pehle se hai (₹1350/bag, 200 bag)" in reply and "badal dega" in reply
    handle_message(session, ramesh, "haan")
    listing = _ramesh_dap(session)
    assert quantity_text(listing.quantity_available_kg, listing.package_size_kg) == "50 bag"


def test_bags_at_a_per_kg_rate_still_show_as_bags(session):
    from app.services.format import quantity_text
    from app.services.inventory import visible_listings

    seller = Speaker(name="Vikas", phone="9000000020", cluster_name="Sitapur")
    handle_message(session, seller, "dap 100 bag 27 per kg")
    handle_message(session, seller, "haan")
    row = next(r for r in visible_listings(session, "Sitapur") if r.vendor.name == "Vikas")
    assert quantity_text(row.quantity_available_kg, row.package_size_kg) == "100 bag"
