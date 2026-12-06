"""Read a chat turn before any business rule runs.

The model decides whether the text is actually a trade, and what the fields are.
Rules do the same job when no API key is set, or when the call fails.
Neither path writes to the database.
"""

import json
import logging
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import certifi

from app.core.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL
from app.intelligence.lexicon import resolve_location, resolve_product
from app.intelligence.parser import extract_message
from app.intelligence.schemas import ExtractedItem, Extraction
from app.intelligence.units import unit_name

logger = logging.getLogger(__name__)

_SYSTEM = """You filter WhatsApp chats for an agricultural trading bot in Uttar Pradesh.
People write Hindi, Hinglish, English, slang, half sentences, and irrelevant talk.

Return one JSON object and nothing else:
{
  "relevant": true,
  "reply": null,
  "intent": "buy",
  "language": "hinglish",
  "location": null,
  "items": [
    {
      "product": "DAP",
      "price": null,
      "price_unit": null,
      "package_size_kg": null,
      "quantity": null,
      "quantity_unit": null
    }
  ]
}

relevant is false for greetings, jokes, and talk that is not a listing, a rate, or a purchase.
When relevant is false, reply is one short sentence in the user's language.
That sentence tells them to say what they want to sell or buy. items is empty.

A person who says they have no stock and they want goods is a buyer. Do not call that a new listing.
The recent chat is context. The new message wins when it changes place, product, quantity, or price.
If they reject a district, drop that district. Do not keep it from an older line.
If the district is not in the location list, set location null. Do not substitute a listed one.
"2000 dap bag" is a buy of 2000 bags. A rate "under" or "se kam" is a price_check.
Do not invent a quantity, a price, or a place.
intent is one of: new_listing, update_listing, remove_listing, buy, price_check, unknown.
language is hindi, hinglish, or english.
product is one of: DAP, Urea, NPK, MOP, SSP, Zinc, Wheat Seed, Paddy Seed, Glyphosate, or null.
location is one of: Lucknow, Barabanki, Sitapur, Unnao, Hardoi, Raebareli, Sultanpur, or null.
price_unit and quantity_unit are bag, kg, quintal, ton, or null.
"""


@dataclass
class ReadResult:
    relevant: bool
    reply: str | None
    extraction: Extraction


def read_turn(text: str, context: str | None = None, history: str | None = None) -> ReadResult:
    """Understand one message. History is the recent chat. Context is the open question."""
    if LLM_API_KEY:
        try:
            return _read_with_model(text, context, history)
        except Exception:
            logger.warning("LLM read failed; using rules", exc_info=True)
    return _read_with_rules(text)


def _read_with_rules(text: str) -> ReadResult:
    extraction = extract_message(text)
    relevant = extraction.intent != "unknown" or bool(extraction.items)
    reply = None
    if not relevant:
        reply = "Listing, rate, ya kharid likho. Jaise: urea 50 kg chahiye"
    return ReadResult(relevant=relevant, reply=reply, extraction=extraction)


def _read_with_model(text: str, context: str | None, history: str | None) -> ReadResult:
    parts = []
    if history:
        parts.append(f"Recent chat, oldest first:\n{history}")
    if context:
        parts.append(f"Open question: {context}")
    parts.append(f"New message: {text}")
    user = "\n".join(parts)
    payload = {
        "model": LLM_MODEL,
        "temperature": 0,
        "max_tokens": 800,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user},
        ],
    }
    # Groq's reasoning models can spend the whole reply on hidden reasoning and
    # then fail JSON mode with an empty body. Keep that reasoning short.
    if "groq.com" in LLM_BASE_URL:
        payload["reasoning_effort"] = "low"
    request = urllib.request.Request(
        f"{LLM_BASE_URL.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {LLM_API_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "gramik-assignment/0.1",
        },
        method="POST",
    )
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        response = urllib.request.urlopen(request, timeout=20, context=context)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
    with response:
        body = json.loads(response.read().decode())
    content = body["choices"][0]["message"]["content"]
    return _parse_model_json(content, text)


def _parse_model_json(content: str, raw_text: str) -> ReadResult:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        cleaned = cleaned.removeprefix("json").strip()
    data = json.loads(cleaned)
    language = data.get("language") or "hinglish"
    if language not in {"hindi", "hinglish", "english"}:
        language = "hinglish"
    intent = data.get("intent") or "unknown"
    allowed = {"new_listing", "update_listing", "remove_listing", "buy", "price_check", "unknown"}
    if intent not in allowed:
        intent = "unknown"
    items = []
    for row in data.get("items") or []:
        product = resolve_product(str(row.get("product") or ""))
        if product is None and row.get("product"):
            continue
        items.append(
            ExtractedItem(
                product=product,
                price=_decimal(row.get("price")),
                price_unit=unit_name(row.get("price_unit")) or _plain_unit(row.get("price_unit")),
                package_size_kg=_decimal(row.get("package_size_kg")),
                quantity=_decimal(row.get("quantity")),
                quantity_unit=unit_name(row.get("quantity_unit"))
                or _plain_unit(row.get("quantity_unit")),
            )
        )
    extraction = Extraction(
        intent=intent,
        language=language,
        location=resolve_location(str(data.get("location") or "")) or None,
        items=items,
        raw_text=raw_text,
    )
    relevant = bool(data.get("relevant", True))
    reply = data.get("reply")
    if reply is not None:
        reply = str(reply).strip() or None
    if not relevant and reply is None:
        reply = "Listing, rate, ya kharid likho."
    return ReadResult(relevant=relevant, reply=reply, extraction=extraction)


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _plain_unit(value) -> str | None:
    if value in {"bag", "kg", "quintal", "ton"}:
        return value
    return None
