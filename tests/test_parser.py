from app.intelligence.evaluate import load_messages, score_messages
from app.intelligence.parser import extract_message


def test_labelled_set_covers_the_brief():
    messages = load_messages()
    assert len(messages) >= 50
    languages = {row["language"] for row in messages}
    intents = {row["intent"] for row in messages}
    assert {"hindi", "hinglish", "english"} <= languages
    assert {"new_listing", "update_listing", "remove_listing", "buy", "price_check"} <= intents


def test_field_accuracy_on_labelled_messages():
    report = score_messages()
    assert report["messages"] >= 50
    assert report["full_message_accuracy"] == 1
    for stats in report["fields"].values():
        assert stats["accuracy"] == 1


def test_examples_from_the_brief():
    listing = extract_message("DAP 1350 me 200 bag hai, Barabanki")
    assert listing.intent == "new_listing"
    assert listing.items[0].product == "DAP"
    assert listing.items[0].price == 1350
    assert listing.items[0].quantity == 200
    assert listing.location == "Barabanki"

    buy = extract_message("urea 250 bag chahiye Lucknow")
    assert buy.intent == "buy"
    assert buy.items[0].product == "Urea"
    assert buy.items[0].quantity == 250

    per_kg = extract_message("Mere paas 200 kg urea hai, 6 rupaye kilo")
    assert per_kg.items[0].price_unit == "kg"
    assert per_kg.items[0].quantity_unit == "kg"


def _quantities(text):
    return [
        (item.product, item.quantity, item.quantity_unit) for item in extract_message(text).items
    ]


def test_one_quantity_for_both_products():
    for text in [
        "dap aur urea dono 20 bag chahiye",
        "need 20 bags each of dap and urea",
        "डीएपी और यूरिया दोनों 20 बोरी चाहिए",
        "DAP 1350/bag aur urea 266/bag, dono ka 20-20 bag ready hai",
    ]:
        assert [(p, int(q), u) for p, q, u in _quantities(text)] == [
            ("DAP", 20, "bag"),
            ("Urea", 20, "bag"),
        ], text


def test_quantity_is_not_shared_without_a_word_that_says_both():
    assert _quantities("dap urea 20 bag chahiye")[0][1] is None
    by_product = {p: int(q) for p, q, _ in _quantities("dap 20 bag aur urea 10 bag chahiye")}
    assert by_product == {"DAP": 20, "Urea": 10}
