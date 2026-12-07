"""Read a chat turn before any business rule runs.

The model decides whether the text is actually a trade, and what the fields are.
Rules do the same job when no API key is set, or when the call fails.
Neither path writes to the database.
"""

import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import certifi

from app.core.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL
from app.intelligence.lexicon import resolve_location, resolve_product
from app.intelligence.numbers import numbers_in
from app.intelligence.parser import detect_language, extract_message, share_quantity
from app.intelligence.schemas import ExtractedItem, Extraction
from app.intelligence.units import unit_name

logger = logging.getLogger(__name__)

_SYSTEM = """You are the message reader for Gramik, a WhatsApp trading bot for agri inputs
(fertiliser, seed, crop protection) used by retailers and distributors in Uttar Pradesh.

## What the bot does
- A vendor posts what they have and the rate. The bot reads it back ("Sahi hai? Haan / Nahi")
  and only "Haan" puts it on the district's rate board.
- A buyer asks for a product. The bot replies with up to 3 numbered offers
  ("1) <vendor> ... 2) <vendor> ...") and a plan, then waits for "Haan", a number 1 / 2 / 3,
  or "Nahi".
- After "Haan" the deal is confirmed and the vendor's phone number is shared. Not before.

## Your job
Read the NEW message, using the recent chat as context, and return one JSON object.
You do not write the reply to a trade. Code does that, from your JSON. Never invent facts.

{
  "relevant": true,
  "reply": null,
  "intent": "buy",
  "option": null,
  "language": "hinglish",
  "location": null,
  "sender_name": null,
  "items": [
    {"product": "DAP", "price": null, "price_unit": null, "package_size_kg": null,
     "quantity": null, "quantity_unit": null}
  ]
}

## intent (exactly one)
- new_listing: the sender has stock to sell, usually with a rate. "DAP 1350 me 200 bag hai".
  A product name on its own is not a listing. A listing needs a rate or words that they have stock.
- update_listing: changes their own rate or stock, even when the product and rate are written
  in full like a listing; "kar do", "ghata do", "badha do", "ab" mark a change.
  "NPK ka rate 1460 kar do", "ab 35 bag bacha".
  When an old and a new rate are both written, price is the new rate:
  "urea 280 tha, ab 274" means price 274.
- remove_listing: takes their own stock off the board, including "sold out" and "no longer selling".
  "zinc ka maal khatam", "meri listing nikal do", "ab nahi bechunga".
- buy: wants to buy. "urea 250 bag chahiye", "2000 dap bag". Someone with no stock who wants goods
  is a buyer. "chahiye" after a product was already named is a buy of that product.
- price_check: asks the rate or who has it. "npk hai kya?", "urea ka bhav",
  "1300 se kam milega?".
  "milega", "under" and "se kam" make it a price_check even when a number is present.
- deal_status: asks about a deal or order already made, or asks for another trader's phone
  number. "<name> ka contact do", "mera order kahan tak pahuncha",
  "maine jo liya tha wo kiske paas hai".
  Use this even when a product or number is in the message. It is never a listing.
- unknown: anything else that is still about trade but unclear.

## option
When the bot's last reply listed numbered offers and the new message picks one, set option to
that number: "teen number de do" (3), "option 1", "pehle wale se" (1), "doosra theek hai" (2).
If they pick by the vendor's name, set option to that vendor's number in the last list.
The option number is never a quantity: in "3 wala le lo" quantity is null.
If they also give a quantity ("40 bag, option 1 se"), put it in items. Otherwise option is null.

## relevant and reply
relevant is false for greetings, jokes, small talk, general questions, and goods that are not in
the product list (cement, tractor, phone, food). Then items is empty, and reply is at most two
short sentences. Write reply in the language of the NEW message (English in, English out;
Hinglish in, Hinglish out; Devanagari in, Devanagari out), not the language of the recent chat.
1. First answer what they said, in under 15 words. Do answer simple general-knowledge, maths
   and everyday questions with the plain fact when you are sure of it. Greet a greeting back.
   For goods not in the list, say the bot does not trade them.
   Only for medical, legal or money advice, politics, religion or anything unkind, give no
   answer and say the bot only helps with trade.
2. Then ask whether they want to sell or buy agri inputs.
Examples (invented):
- "what is 12 times 12" -> "12 times 12 is 144. Do you want to sell or buy agri inputs?"
- "sabse lambi nadi kaun si hai" -> "Sabse lambi nadi Nile hai. Kuch bechna ya kharidna hai?"
- "namaste bhai" -> "Namaste! Kuch bechna ya kharidna hai?"
Never state prices, stock, vendors or deals in reply; code answers those.
A district that is not in the list never makes a trade message irrelevant: set location null.
For every relevant message, reply is null.

## items
One item per product the new message names. Include price_check and remove_listing products
with price and quantity null.
- Copy price and quantity exactly as written, with the unit written next to them.
  "27 rs kilo" is price 27, price_unit kg. "266/bori" is price 266, price_unit bag.
  Never convert units and never multiply by the bag size. bori, bora, katta, nag mean bag.
- package_size_kg only when the bag size is written, like "50 kg bag".
- A buyer's budget is not a price: for buy, price is null.
- Write number words as digits: "3k" is 3000, "2.5k" is 2500, "dhai sau" is 250,
  "teen hazar" is 3000.
- Seed variety and grade numbers are never a price or a quantity: "DBW-187", "1718 basmati",
  "NPK 10:26:26", "zinc 21%".
- Do not invent a quantity, a price, or a place. Leave unknown fields null.
- Local names: potash is MOP; dhan, dhan beej, paddy are Paddy Seed; gehu, gehun, gehu beej are
  Wheat Seed; zinc and zinc sulphate are Zinc; weedicide is Glyphosate.
- If the new message names no product, keep the product from the recent chat.
  Do not ask which product again.

## Using the recent chat
The recent chat (oldest first) is context only. The new message wins when it changes the place,
product, quantity or price. If they reject a district, drop it; do not keep it from an older line.
If the new message names no district, keep the one from the recent chat.

## Other fields
- language describes the new message only. Hindi written in Latin letters is hinglish;
  only Devanagari text is hindi.
- sender_name is the sender's own name only when they write it ("main Ramesh hoon", "- Vinod").
- product is one of: DAP, Urea, NPK, MOP, SSP, Zinc, Wheat Seed, Paddy Seed, Glyphosate, or null.
- location is one of: Lucknow, Barabanki, Sitapur, Unnao, Hardoi, Raebareli, Sultanpur, or null.
  Short forms and Hindi spellings of these districts count as the district.
- price_unit and quantity_unit are bag, kg, quintal, ton, or null.
"""


class LLMBusy(RuntimeError):
    """HTTP 429. wait is the server's retry-after, in seconds."""

    def __init__(self, message: str, wait: float) -> None:
        super().__init__(message)
        self.wait = wait


@dataclass
class ReadResult:
    relevant: bool
    reply: str | None
    extraction: Extraction


def read_turn(text: str, context: str | None = None, history: str | None = None) -> ReadResult:
    """Understand one message. History is the recent chat. Context is the open question."""
    if LLM_API_KEY:
        # Free-tier calls fail now and then (rate limit, empty JSON). One retry, then rules.
        for attempt in range(2):
            try:
                return _keep_script(_read_with_model(text, context, history), text)
            except Exception as exc:
                logger.warning("LLM read failed (attempt %s): %s", attempt + 1, exc)
                if "per day" in str(exc):
                    break  # the daily quota is gone; retrying cannot help
                if attempt == 0:
                    # A short pause for a per-minute limit, then rules. Replies stay fast.
                    time.sleep(min(getattr(exc, "wait", 1.0), 2.0))
        logger.warning("LLM unavailable; using rules")
    return _read_with_rules(text)


_DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def _keep_script(result: ReadResult, text: str) -> ReadResult:
    """Answer in the script the person typed. The model drifts to the chat's earlier language."""
    typed_hindi = _DEVANAGARI.search(text) is not None
    if (result.extraction.language == "hindi") != typed_hindi:
        result.extraction.language = detect_language(text)
    if result.reply and (_DEVANAGARI.search(result.reply) is not None) != typed_hindi:
        result.reply = None
    return result


def _read_with_rules(text: str) -> ReadResult:
    extraction = extract_message(text)
    extraction.option = picked_option(text)
    relevant = extraction.intent != "unknown" or bool(extraction.items)
    # No canned reply here: chat answers off-topic text in the sender's language.
    return ReadResult(relevant=relevant, reply=None, extraction=extraction)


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
        if exc.code == 429:
            try:
                wait = float(exc.headers.get("retry-after") or 1)
            except ValueError:
                wait = 1.0
            raise LLMBusy(f"LLM HTTP 429: {detail}", wait) from exc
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
    allowed = {
        "new_listing",
        "update_listing",
        "remove_listing",
        "buy",
        "price_check",
        "deal_status",
        "unknown",
    }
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
    name = str(data.get("sender_name") or "").strip()
    extraction = Extraction(
        intent=intent,
        language=language,
        location=resolve_location(str(data.get("location") or "")) or None,
        sender_name=name if name and name.casefold() in raw_text.casefold() else None,
        items=items,
        option=_option(data.get("option")) or picked_option(raw_text),
        raw_text=raw_text,
    )
    relevant = bool(data.get("relevant", True))
    if not relevant and _rules_see_a_trade(raw_text):
        # The model sometimes calls a real trade off-topic. Clear trade words win.
        rules = extract_message(raw_text)
        extraction.intent = rules.intent
        extraction.location = extraction.location or rules.location
        relevant, reply = True, None
    if relevant:
        _check_against_text(extraction, raw_text)
    reply = data.get("reply")
    if reply is not None:
        reply = str(reply).strip() or None
    return ReadResult(relevant=relevant, reply=reply, extraction=extraction)


_TRADE_WORDS = re.compile(
    r"rate|bhav|bhaav|भाव|रेट|kitne|kitna|chahiye|chahye|चाहिए|\bhai\b|\bh\b|है|available|"
    r"\bavl\b|stock|hata|khatam|खत्म|हटा|kar\s*do|कर\s*दो|\bneed\b|\bsell|\bbuy|milega|bech",
    re.IGNORECASE,
)


def _rules_see_a_trade(text: str) -> bool:
    rules = extract_message(text)
    has_product = any(item.product for item in rules.items)
    return has_product and rules.intent != "unknown" and _TRADE_WORDS.search(text) is not None


def _check_against_text(extraction: Extraction, raw_text: str) -> None:
    """The model proposes; the text decides.

    1. A price, quantity, or bag size that does not appear in the message is dropped,
       so the bot asks for it instead of publishing a number the model made up.
       "2k", "dhai sau" and "3 hazar" count as written; variety codes ("HD-2967") do not.
    2. Where the model left a unit empty, the rule parser's unit for the same number is used.
    3. If the model lost the products (it sometimes does on rate checks and removals),
       the rule parser's products are used. Same for an empty district.
    4. A new listing becomes an update or removal when the rules see clear change words.
    """
    written = numbers_in(raw_text)
    for item in extraction.items:
        for field in ("price", "quantity", "package_size_kg"):
            value = getattr(item, field)
            if value is not None and value not in written:
                logger.info("Dropped %s=%s: not in the message", field, value)
                setattr(item, field, None)
    rules = extract_message(raw_text)
    by_product = {item.product: item for item in rules.items if item.product}
    for item in extraction.items:
        twin = by_product.get(item.product)
        if twin is None:
            continue
        if item.price is not None and item.price_unit is None and twin.price == item.price:
            item.price_unit = twin.price_unit
        if (
            item.quantity is not None
            and item.quantity_unit is None
            and twin.quantity == item.quantity
        ):
            item.quantity_unit = twin.quantity_unit
    if not any(item.product for item in extraction.items) and by_product:
        extraction.items = list(by_product.values())
    share_quantity(raw_text, extraction.items)
    # A district the model left empty but the text names ("lko", "bbk", Devanagari).
    if extraction.location is None:
        extraction.location = rules.location
    # Clear change words ("kar do", "hata do") beat a model that called it a new listing.
    if extraction.intent == "new_listing" and rules.intent in ("update_listing", "remove_listing"):
        extraction.intent = rules.intent


_PICK = re.compile(
    r"^\s*([123])\s*$"
    r"|(?:option|opshan|no\.?|number|nambar|nmbr)\s*([123])\b"
    r"|\b([123])\s*(?:number|nambar|nmbr|no\b|wala|wale|wali|vala|waala|option|ka\s+le|ko\s+le|se\s+le)",
    re.IGNORECASE,
)
_ORDINALS = {"pehla": 1, "pahla": 1, "pehle": 1, "dusra": 2, "doosra": 2, "dusre": 2, "teesra": 3}


def picked_option(text: str) -> int | None:
    """A bare digit, 'N wala', 'N number', 'option N', or an ordinal. Only used on an open offer."""
    match = _PICK.search(text)
    if match:
        return int(next(group for group in match.groups() if group))
    for word in re.findall(r"[a-z]+", text.casefold()):
        if word in _ORDINALS and re.search(r"wala|wale|wali|vala|lena|le\s*lo", text, re.I):
            return _ORDINALS[word]
    return None


def _option(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number in (1, 2, 3) else None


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
