"""Score a reader (rules or LLM) against labelled messages and write docs/ACCURACY.md.

Three sets:
  dev      data/messages.json          written while the rules were built (optimistic)
  holdout  data/messages_holdout.json written blind; the LLM prompt was later tuned on its misses
  blind2   data/messages_blind2.json   written blind; later fixes were made from its misses
  blind3   data/messages_blind3.json   written blind after those fixes; scored once

    python -m app.intelligence.evaluate                    # rules on both sets, rewrites the report
    python -m app.intelligence.evaluate --reader llm       # also scores the LLM (needs a key)
"""

import argparse
import json
import time
from collections.abc import Callable
from decimal import Decimal

from app.core.config import DATA_DIR, LLM_API_KEY, LLM_MODEL, ROOT_DIR
from app.intelligence.parser import extract_message
from app.intelligence.schemas import Extraction

SETS = {
    "dev": DATA_DIR / "messages.json",
    "holdout": DATA_DIR / "messages_holdout.json",
    "blind2": DATA_DIR / "messages_blind2.json",
    "blind3": DATA_DIR / "messages_blind3.json",
}
REPORT_PATH = ROOT_DIR / "docs" / "ACCURACY.md"
FIELDS = ("intent", "location", "sender_name", "product", "price", "stock")


def load_messages(name: str = "dev") -> list[dict]:
    return json.loads(SETS[name].read_text(encoding="utf-8"))


def rules_reader(text: str) -> Extraction:
    return extract_message(text)


def llm_reader(pause: float = 12.0) -> Callable[[str], Extraction | None]:
    """The production LLM path, minus the rules fallback, so a failure counts as a miss.

    The pause keeps a free Groq plan (8,000 tokens a minute, ~1,800 per call) under its limit.
    """
    from app.intelligence.reader import _keep_script, _read_with_model

    def read(text: str) -> Extraction | None:
        for attempt in range(4):
            try:
                result = _keep_script(_read_with_model(text, None, None), text)
                time.sleep(pause)
                return result.extraction
            except Exception as exc:
                if "per day" in str(exc):
                    raise SystemExit(f"Daily token limit reached: {exc}") from exc
                # On a 429, wait as long as the server asks.
                time.sleep(max(5.0 * (attempt + 1), getattr(exc, "wait", 0.0) + 1.0))
        return None

    return read


def _decimal(value) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _same(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return left is right
    return left == right


def score_messages(
    messages: list[dict] | None = None,
    reader: Callable[[str], Extraction | None] = rules_reader,
) -> dict:
    rows = messages if messages is not None else load_messages()
    totals = {name: [0, 0] for name in FIELDS}
    full_hits = 0
    failed = 0
    misses: list[str] = []

    for row in rows:
        parsed = reader(row["text"])
        if parsed is None:
            failed += 1
            parsed = Extraction(intent="unknown", language="hinglish", raw_text=row["text"])
        ok = True
        ok &= _mark(
            totals,
            "intent",
            parsed.intent == row["intent"],
            row,
            parsed.intent,
            row["intent"],
            misses,
        )
        ok &= _mark(
            totals,
            "location",
            parsed.location == row["location"],
            row,
            parsed.location,
            row["location"],
            misses,
            label="location",
        )
        ok &= _mark(
            totals,
            "sender_name",
            parsed.sender_name == row["sender_name"],
            row,
            parsed.sender_name,
            row["sender_name"],
            misses,
            label="sender_name",
        )

        expected_products = sorted(item["product"] or "" for item in row["items"])
        got_products = sorted(item.product or "" for item in parsed.items)
        ok &= _mark(
            totals,
            "product",
            expected_products == got_products,
            row,
            got_products,
            expected_products,
            misses,
            label="product",
        )

        # Match items by product so a different order is not a miss.
        by_product = {item.product: item for item in parsed.items}
        for expected in row["items"]:
            got = by_product.get(expected["product"])
            if got is None and len(parsed.items) == 1 and len(row["items"]) == 1:
                got = parsed.items[0]
            price_ok = got is not None and (
                _same(got.price, _decimal(expected["price"]))
                and got.price_unit == expected["price_unit"]
            )
            stock_ok = got is not None and (
                _same(got.quantity, _decimal(expected["quantity"]))
                and got.quantity_unit == expected["quantity_unit"]
                and _same(got.package_size_kg, _decimal(expected["package_size_kg"]))
            )
            got_price = None if got is None else f"{got.price} {got.price_unit}"
            got_stock = (
                None
                if got is None
                else f"{got.quantity} {got.quantity_unit} pack={got.package_size_kg}"
            )
            ok &= _mark(
                totals,
                "price",
                price_ok,
                row,
                got_price,
                f"{expected['price']} {expected['price_unit']}",
                misses,
                label="price",
            )
            ok &= _mark(
                totals,
                "stock",
                stock_ok,
                row,
                got_stock,
                f"{expected['quantity']} {expected['quantity_unit']} "
                f"pack={expected['package_size_kg']}",
                misses,
                label="stock",
            )
        if ok:
            full_hits += 1

    return {
        "messages": len(rows),
        "failed_calls": failed,
        "full_message_accuracy": full_hits / len(rows) if rows else 0,
        "fields": {
            name: {"correct": correct, "total": total, "accuracy": correct / total if total else 0}
            for name, (correct, total) in totals.items()
        },
        "misses": misses,
    }


def _mark(totals, field, passed, row, got, expected, misses, label=None) -> bool:
    totals[field][1] += 1
    if passed:
        totals[field][0] += 1
        return True
    misses.append(
        f"{row['id']} {label or field}: got {got!r} expected {expected!r} :: {row['text']}"
    )
    return False


def render_markdown(results: dict[tuple[str, str], dict], notes: list[str]) -> str:
    lines = [
        "# Extraction accuracy",
        "",
        "Four labelled sets. Read the **blind3** rows as the real expectation for new messages.",
        "",
        "- **dev** (`data/messages.json`): written while the rule parser was built. "
        "100% here means the rules fit these messages, nothing more.",
        "- **holdout** (`data/messages_holdout.json`): 40 messages written by a separate agent "
        "that never saw the code. Its first score was blind, but later prompt fixes were made "
        "after reading its misses, so later scores on it are optimistic.",
        "- **blind2** (`data/messages_blind2.json`): 40 messages by another fresh agent that saw "
        "neither code nor prompt. Its first run was blind; later fixes were made from its misses.",
        "- **blind3** (`data/messages_blind3.json`): 40 messages by a third fresh agent, written "
        "after those fixes. Scored once, with no changes made for it.",
        "",
        "A field is correct when it matches the label exactly; an empty label must stay empty.",
        "Price and stock include the unit, and stock includes the bag size when one is written.",
        "Sender name is usually not in the text; the WhatsApp profile supplies it.",
        "",
        "| Reader | Set | Messages | Fully correct | Intent | Location | Name | Product "
        "| Price | Stock |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for (reader, name), report in results.items():
        f = report["fields"]
        cells = " | ".join(f"{f[field]['accuracy']:.0%}" for field in FIELDS)
        lines.append(
            f"| {reader} | {name} | {report['messages']} | "
            f"**{report['full_message_accuracy']:.0%}** | {cells} |"
        )
    if notes:
        lines.extend(["", *notes])
    for (reader, name), report in results.items():
        if name == "dev" or not report["misses"]:
            continue
        lines.extend(["", f"## Misses: {reader} on {name}", ""])
        lines.extend(f"- {miss}" for miss in report["misses"])
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reader", choices=("rules", "llm", "both"), default="rules")
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument(
        "--llm-sets",
        default="dev,holdout",
        help="Sets to score with the LLM, e.g. holdout (saves free-tier quota).",
    )
    args = parser.parse_args()

    results: dict[tuple[str, str], dict] = {}
    if args.reader in ("rules", "both"):
        for name in SETS:
            results[("rules", name)] = score_messages(load_messages(name), rules_reader)
    if args.reader in ("llm", "both"):
        if not LLM_API_KEY:
            raise SystemExit("Set GRAMIK_LLM_API_KEY to score the LLM reader.")
        read = llm_reader()
        for name in args.llm_sets.split(","):
            results[(f"llm ({LLM_MODEL})", name)] = score_messages(load_messages(name), read)
    notes = [
        f"{reader} on {name}: {report['failed_calls']} calls failed after retries."
        for (reader, name), report in results.items()
        if report["failed_calls"]
    ]
    text = render_markdown(results, notes)
    if not args.no_write:
        REPORT_PATH.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
