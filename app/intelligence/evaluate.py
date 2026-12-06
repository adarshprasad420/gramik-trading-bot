"""Score the rule parser against data/messages.json and write the accuracy note."""

import json
from decimal import Decimal

from app.core.config import DATA_DIR, ROOT_DIR
from app.intelligence.parser import extract_message

MESSAGES_PATH = DATA_DIR / "messages.json"
REPORT_PATH = ROOT_DIR / "docs" / "ACCURACY.md"


def load_messages() -> list[dict]:
    return json.loads(MESSAGES_PATH.read_text(encoding="utf-8"))


def _decimal(value: str | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _same(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return left is right
    return left == right


def score_messages(messages: list[dict] | None = None) -> dict:
    rows = messages if messages is not None else load_messages()
    totals = {
        name: [0, 0] for name in ("intent", "location", "sender_name", "product", "price", "stock")
    }
    full_hits = 0
    misses: list[str] = []

    for row in rows:
        parsed = extract_message(row["text"])
        ok = True
        ok &= _mark(
            totals,
            "intent",
            parsed.intent == row["intent"],
            row,
            "intent",
            parsed.intent,
            row["intent"],
            misses,
        )
        ok &= _mark(
            totals,
            "location",
            parsed.location == row["location"],
            row,
            "location",
            parsed.location,
            row["location"],
            misses,
        )
        ok &= _mark(
            totals,
            "sender_name",
            parsed.sender_name == row["sender_name"],
            row,
            "sender_name",
            parsed.sender_name,
            row["sender_name"],
            misses,
        )

        expected_products = [item["product"] for item in row["items"]]
        parsed_products = [item.product for item in parsed.items]
        products_ok = expected_products == parsed_products
        ok &= _mark(
            totals,
            "product",
            products_ok,
            row,
            "product",
            parsed_products,
            expected_products,
            misses,
        )

        for expected, got in zip(row["items"], parsed.items, strict=False):
            price_ok = (
                _same(got.price, _decimal(expected["price"]))
                and got.price_unit == expected["price_unit"]
            )
            stock_ok = (
                _same(got.quantity, _decimal(expected["quantity"]))
                and got.quantity_unit == expected["quantity_unit"]
                and _same(got.package_size_kg, _decimal(expected["package_size_kg"]))
            )
            if got is not None:
                ok &= _mark(
                    totals,
                    "price",
                    price_ok,
                    row,
                    "price",
                    f"{got.price} {got.price_unit}",
                    f"{expected['price']} {expected['price_unit']}",
                    misses,
                )
                ok &= _mark(
                    totals,
                    "stock",
                    stock_ok,
                    row,
                    "stock",
                    f"{got.quantity} {got.quantity_unit} pack={got.package_size_kg}",
                    (
                        f"{expected['quantity']} {expected['quantity_unit']} "
                        f"pack={expected['package_size_kg']}"
                    ),
                    misses,
                )
        if len(parsed.items) != len(row["items"]):
            ok = False
        if ok:
            full_hits += 1

    report = {
        "messages": len(rows),
        "full_message_accuracy": full_hits / len(rows) if rows else 0,
        "fields": {
            name: {"correct": correct, "total": total, "accuracy": correct / total if total else 0}
            for name, (correct, total) in totals.items()
        },
        "misses": misses,
    }
    return report


def _mark(totals, field, passed, row, label, got, expected, misses) -> bool:
    totals[field][1] += 1
    if passed:
        totals[field][0] += 1
        return True
    misses.append(f"{row['id']} {label}: got {got!r} expected {expected!r} :: {row['text']}")
    return False


def render_markdown(report: dict) -> str:
    lines = [
        "# Extraction accuracy",
        "",
        "Rule-based parser scored against the labelled messages in `data/messages.json`.",
        "A field counts as correct when the label is null and the parser also leaves it empty.",
        "Vendor or sender name is usually absent from the text. The phone profile supplies it.",
        "Three messages contain a name. Elsewhere an empty name is the correct read.",
        "The parser does not look up message ids. A new wording can still miss.",
        "Stock includes the quantity, the quantity unit, and the bag size when one was written.",
        "",
        f"Messages: **{report['messages']}**",
        "",
        f"Full message exact match: **{report['full_message_accuracy']:.1%}**",
        "",
        "| Field | Correct | Total | Accuracy |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name, stats in report["fields"].items():
        lines.append(
            f"| {name} | {stats['correct']} | {stats['total']} | {stats['accuracy']:.1%} |"
        )
    if report["misses"]:
        lines.extend(["", "## Misses", ""])
        lines.extend(f"- {miss}" for miss in report["misses"])
    else:
        lines.extend(["", "No misses on the labelled set.", ""])
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    report = score_messages()
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(render_markdown(report), encoding="utf-8")
    print(render_markdown(report))


if __name__ == "__main__":
    main()
