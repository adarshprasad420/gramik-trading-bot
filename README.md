# Gramik trading bot

A small prototype of the Gramik rate-board bot. Vendors and buyers type the way they do on WhatsApp. The bot reads the message, asks `Haan / Nahi`, and only then updates the board or cuts stock.

Gramik does not hold inventory. The bot should not favour a vendor except through price, distance, and stock.

## Run

```bash
cd ~/Documents/gramin_assignment
source .venv/bin/activate
python -m pytest
python -m app.intelligence.evaluate
streamlit run streamlit_app.py
```

Open the local URL Streamlit prints. The demo database is created at `data/gramik.db` on first launch. **Reset demo data** in the sidebar rebuilds it.

## What to click for the three-minute recording

1. Persona **Ramesh (vendor, Barabanki)**. Send `SSP 910 me 12 bag hai`, then `haan`. The Sitapur/Barabanki board gains one SSP row. Send `SSP ka rate 880 kar do`, then `haan`. The same row changes. Send `SSP khatam, hata do`, then `haan`. It leaves the board.
2. Persona **Sunil (buyer, Lucknow)**. Send `DAP 250 bag chahiye`. Imran has 80 bags and Ramesh has 200, so the bot proposes a split. Phone numbers are hidden. Send `haan`. Stock falls, and both phone numbers appear on the deal.
3. Persona **Geeta (buyer, Hardoi)**. Send `DAP 10 bag chahiye`. Hardoi has no DAP. The reply names Lucknow as the nearest cluster that does. Send `Paddy seed 10 bag chahiye`. Nobody has it.

`nahi` publishes nothing.

## How the code is split

| Path | Job |
| --- | --- |
| `app/intelligence` | Read a message. No database writes. |
| `app/services` | Confirmation, stock, price flags, matching. |
| `app/database` | Tables, SQLite, demo seed. |
| `streamlit_app.py` | Streamlit stand-in for WhatsApp. |
| `data/messages.json` | 61 labelled messages. |
| `docs/DESIGN_NOTE.md` | The one-page note. |
| `docs/ACCURACY.md` | Field accuracy. Regenerate with the evaluate command. |

Every chat line is read first by `app/intelligence/reader.py`. That reader throws away greetings and slang that are not a trade, and it turns a messy buy ("stock nahi, mujhe chahiye") into an intent plus fields. With `GRAMIK_LLM_API_KEY` set (or `OPENAI_API_KEY`), it calls an OpenAI-compatible chat API (`GRAMIK_LLM_BASE_URL`, `GRAMIK_LLM_MODEL`). With no key, or if the call fails, the same reader uses the rule parser. The model never writes a listing, a price, or a stock number. `app/services` still asks `Haan` and is the only code that changes the database.

A buyer with no quantity is asked "Kitna kg chahiye?", with the product, the rate, and the district repeated. "Kitna stock hai?" is only for someone posting a listing.

## Assumptions

- A cluster is one district in Uttar Pradesh. Rates in the brief already differ by district, and a retailer hauls from the next district, not across the state.
- Distance is between district headquarters. Vendors do not have GPS coordinates.
- The sender's name and phone come from the chat profile. In production that is the WhatsApp account. The message text rarely contains them.
- One current listing row per vendor per product. An update rewrites that row. Old wording stays in the `messages` table.
- If someone says "bag" and not the kilogram size, DAP is 50 kg, urea is 45 kg, and the bot repeats that before it asks for `Haan`.
- Listings expire after 7 days.
- A price is flagged when it is more than 25% away from the median ₹/kg of at least two other active listings for the same product in the same cluster.
- The buyer sees the vendor's name and district before confirming, and the phone number only after `Haan`.
- Money and stock use `Decimal`. Stock is stored in kilograms. The original price unit is kept.

## Tests and accuracy

`pytest` covers the labelled messages, the confirmation gate, a 250 bag DAP split, the outlier flag, and an empty cluster.

`python -m app.intelligence.evaluate` rewrites `docs/ACCURACY.md`.

## Tools

Cursor, with the Grok model, was used to help write this prototype. The running app calls an LLM only when `GRAMIK_LLM_API_KEY` or `OPENAI_API_KEY` is set. The model only reads the chat. Listings, stock, and deals stay in `app/services`. Be ready to walk through `app/intelligence/reader.py` and `app/services/chat.py` without the generated code in front of you.
