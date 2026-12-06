"""How traders write numbers, and what the code accepts from the LLM.

Examples are invented here; none is copied from a labelled set.
"""

from decimal import Decimal

import pytest

from app.intelligence.numbers import normalise_numbers, numbers_in
from app.intelligence.parser import extract_message
from app.intelligence.reader import _parse_model_json
from tests.test_deals_and_reader import _model


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("3k kilo maal", "3000"),
        ("2.5k kg", "2500"),
        ("teen sau bori", "300"),
        ("dhai sau katta", "250"),
        ("sawa sau bag", "125"),
        ("4 hazar bori", "4000"),
        ("७५० रु", "750"),
        ("1,480/bag", "1480"),
    ],
)
def test_number_words_become_digits(text, number):
    assert Decimal(number) in numbers_in(text)


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("gehu DBW-187 2300 qtl", "187"),
        ("1718 basmati 3900 qtl", "1718"),
        ("NPK 10:26:26 1500 me", "26"),
        ("zinc 21% 70 rs kilo", "21"),
    ],
)
def test_variety_and_grade_numbers_are_not_prices(text, gone):
    assert Decimal(gone) not in numbers_in(text)


@pytest.mark.parametrize(
    "text",
    ["1350 k rate pe", "DAP 50kg bag", "rate 1350 pr de denge", "kar do 1400"],
)
def test_ordinary_words_are_left_alone(text):
    assert normalise_numbers(text) == text


def test_rules_read_a_bag_count_before_the_rate():
    item = extract_message("MOP 90 bori 1720/bori").items[0]
    assert (item.price, item.quantity) == (Decimal("1720"), Decimal("90"))


def test_model_quantity_in_k_is_kept():
    items = [{"product": "Zinc", "price": 70, "price_unit": "kg", "quantity": 3000}]
    read = _parse_model_json(_model(items=items), "zinc 70 rs kg, 3k kilo hai")
    assert read.extraction.items[0].quantity == Decimal("3000")


def test_model_variety_number_is_dropped():
    items = [{"product": "Paddy Seed", "price": 1718, "price_unit": "quintal"}]
    read = _parse_model_json(_model(items=items), "dhan 1718 basmati beej hai, rate puchho")
    assert read.extraction.items[0].price is None


def test_short_district_name_fills_an_empty_location():
    read = _parse_model_json(_model(items=[{"product": "DAP"}]), "DAP 1350/bag 40 bag hai bbk")
    assert read.extraction.location == "Barabanki"


def test_change_words_turn_a_new_listing_into_an_update():
    items = [{"product": "SSP", "price": 495, "price_unit": "bag"}]
    read = _parse_model_json(_model(items=items), "SSP ka rate 495/bag kar do")
    assert read.extraction.intent == "update_listing"
