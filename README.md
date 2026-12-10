# Gramik trading bot

**Demo video (3 min):** https://drive.google.com/file/d/1NqeOG__FrNxpn6tx5GnSdD6SelIeikfr/view?usp=sharing

A small prototype of the Gramik rate-board bot. Vendors and buyers type the way they do on WhatsApp. The bot reads the message, asks `Haan / Nahi`, and only then updates the board or cuts stock.

Gramik does not hold inventory. The bot should not favour a vendor except through price, distance, and stock.

**Live market (added after the interview).** The products here are NPL: brands Gramik sells but does not make. When one retailer changes a rate or stock, the other sellers nearby and the buyers who asked for that product get a message, and the **Gramik live** screen shows every seller's rate and stock updating by itself. How I would build it: [`docs/HLD.md`](docs/HLD.md) (high-level design), [`docs/LLD.md`](docs/LLD.md) (low-level design), and the short version in [`docs/REALTIME.md`](docs/REALTIME.md).

## Run

Python 3.12.

```bash
git clone https://github.com/adarshprasad420/gramik-trading-bot.git
cd gramik-trading-bot
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # optional: add a key to use the LLM reader
python -m pytest
python -m app.intelligence.evaluate --no-write
streamlit run streamlit_app.py
```

Open the local URL Streamlit prints. The demo database is created at `data/gramik.db` on first launch. **Reset demo data** in the sidebar rebuilds it. Pick a person in the sidebar; **Chat**, **Rate board** and **Deals** at the top switch the view.

Groq's free plan allows about 8,000 tokens a minute, roughly four messages. Faster than that, the bot answers from the rule parser for that message (the terminal prints `LLM unavailable; using rules`).

## What to click for the three-minute recording

1. **Ramesh, selling in Barabanki**. Send `SSP 510 me 12 bag hai`, then `haan`. **Rate board** gains one SSP row in Barabanki. Send `SSP ka rate 490 kar do`, then `haan`. The same row changes. Send `SSP khatam, hata do`, then `haan`. It leaves the board.
2. **Sunil, buying in Lucknow**. Send `DAP 250 bag chahiye`. Nobody has 250 bags, so the bot shows the best three offers by landed cost (price plus freight, shown as "bhaada") and proposes a split: Imran 80 bag + Ramesh 170 bag, kul ₹3,35,900. Phone numbers are hidden. Send `haan` (or `1`, `2`, `3` to take one vendor). Stock falls and both phone numbers appear. Switch to **Imran, selling in Lucknow**: the bot has told him who bought, how much, the value, and the stock left.
3. **Geeta, buying in Hardoi**. Send `DAP 10 bag chahiye`. Hardoi has no DAP. The reply says so and names Lucknow as the nearest cluster that does. Send `nahi`, then `Paddy seed 10 bag chahiye`. Nobody sells it, and the reply lists what is on the board.
4. **New buyer, any district** (no saved district, like a new WhatsApp number). Send `DAP 30 bag chahiye`. The bot asks `Aap kis district se ho?`. Reply `mau se hu`. Mau has no market, so the reply names the nearest district with stock and ranks offers by landed cost, with every distance counted from Mau.

`nahi` publishes nothing.

## Watching the market move

Open the app in two browser windows side by side.

1. Window 1: **Gramik live**. It refreshes every 2 seconds; do not click anything in it.
2. Window 2: **Sunil, buying in Lucknow**. Send `DAP ka rate kya hai`.
3. Window 2: **Anita, selling in Lucknow**. Send `DAP ka rate 1300 kar do`, then `haan`.
4. Window 1 has changed: Anita is now the lowest, the feed says "Rate ₹1360 → ₹1300/bag (↓ ₹60)" and names who was messaged, and the chart steps down.
5. Window 2: **Imran**, **Ramesh** and **Sunil** each have a message with a bell. Imran's says his rate, that he is now #2 of 4, and the new lowest rate.
6. Window 2: **Imran**. Send `DAP ka rate 1325 kar do`, then `haan`. He stays #2 and the lowest rate has not moved, so nobody is messaged. The feed still shows the change.

## How the code is split

| Path | Job |
| --- | --- |
| `app/intelligence` | Read a message. No database writes. |
| `app/services` | Confirmation, stock, price flags, matching. |
| `app/services/alerts.py` | Who is messaged when a listing changes, and why the rules are narrow. |
| `app/services/live.py` | The rows the live screens show. No Streamlit, so it is tested. |
| `app/database` | Tables, SQLite, demo seed. |
| `streamlit_app.py` | Streamlit stand-in for WhatsApp. |
| `data/messages.json` | 61 labelled messages written while the rules were built (dev set). |
| `data/messages_holdout.json` | 40 labelled messages written blind, by an agent that never saw the code. The prompt was later tuned on its misses. |
| `data/messages_blind2.json` | 40 more, by a fresh agent. Its misses were used for general fixes. |
| `data/messages_blind3.json` | 40 more, by a third fresh agent after every fix. Scored once; the honest number. |
| `docs/DESIGN_NOTE.md` | The one-page note. |
| `docs/HLD.md` | High-level design of the live market: requirements, architecture (prototype and production), flows, decisions, failure handling, rollout. |
| `docs/LLD.md` | Low-level design: tables, functions, the alert algorithm with worked cases, state machines, and the production interfaces. |
| `docs/REALTIME.md` | The short version: the flow of one change, the alert logic, the build order. |
| `docs/ACCURACY.md` | Field accuracy, score history, and every miss. |

Every chat line goes through three steps: **the LLM reads, code checks, the person confirms.**

1. **Read.** `app/intelligence/reader.py` sends the message to an OpenAI-compatible chat API (`GRAMIK_LLM_API_KEY`, `GRAMIK_LLM_BASE_URL`, `GRAMIK_LLM_MODEL`). The model returns JSON: relevant or not, intent, language, district, and per product the price, quantity and units exactly as written. Greetings and off-topic questions get a one-line answer and then "Kuch bechna ya kharidna hai?" (with the rules only, just the second part). It also says which numbered offer a buyer picked, and spots questions about a deal already made. The last 5 turns of the chat go with every message, so "2 wala" or a vendor's name refer to the offers just shown. If there is no key, the call fails twice (at most a 2 second wait), or the daily quota is used up, the rule parser (`parser.py`) returns the same structure.
2. **Check.** Code, not the model, decides what is real. Every price, quantity and bag size the model returns must appear as a number in the message, or it is dropped and the bot asks for it. Units the model left empty are taken from the rule parser. Products must be in the catalogue. Unit conversion to ₹/kg and kg happens in `units.py`.
3. **Confirm.** The bot reads the listing or deal back and only `Haan` writes. `app/services` is the only code that changes the database.

**Matching** ranks offers by landed cost per kg: the vendor's price plus freight to the buyer's district (₹0.004 per kg per km, about ₹4 per tonne-km). Price and distance become one rupee number, so there are no arbitrary weights. Stock breaks ties. One vendor who can fill the whole order is preferred to a split; otherwise the split fills from the cheapest landed cost up. A buyer is never offered their own stock. If the buyer's cluster has nothing, the reply names the nearest cluster that does.

A buyer with no quantity is asked "Kitna kg chahiye?", with the product, the rate, and the district repeated. "Kitna stock hai?" is only for someone posting a listing.

## Assumptions

- A cluster is one district in Uttar Pradesh. Rates in the brief already differ by district, and a retailer hauls from the next district, not across the state.
- Distance is between district headquarters. Vendors do not have GPS coordinates.
- A buyer can be in any of the 75 UP districts (`app/services/places.py`). The district named in the message wins over the saved one. Every distance and freight figure is counted from the buyer's own district headquarters, so one reply never mixes two starting points. A seller in a district without a market is listed in the nearest market, and the reply says so. A buyer with no saved district who names none is asked for it before any offer. A place outside UP gets "board pe nahi hai".
- The sender's name and phone come from the chat profile. In production that is the WhatsApp account. The message text rarely contains them.
- One current listing row per vendor per product. An update rewrites that row. Old wording stays in the `messages` table.
- A vendor sells from one district: the one named in their latest new listing. Updates and removals never move them, and a vendor can only change or remove their own listings.
- If someone says "bag" and not the kilogram size, DAP is 50 kg, urea is 45 kg, and the bot repeats that before it asks for `Haan`.
- Listings expire after 7 days. A listing whose stock is all sold stays on the board as "0 (sold out)" and is never offered; the vendor gets "Bacha stock: 0" and can post the same product again.
- Every change to a listing is one row in `listing_events` (new, rate or stock changed, sold, removed, expired). The live screens and the alerts read from it.
- A `haan` is for the rate that was shown. If a seller changed the rate after the offer, no stock is cut and the buyer gets the offer as it stands now.
- The reply language follows the message. A one-word or numbers-only message keeps the language most of the last five messages were in.
- Fertiliser is sold in whole bags. A buyer's "35 kg" of DAP becomes 1 bag (50 kg), and the reply says so. A bare number in a buy ("DAP 500 chahiye") means bags.
- Two quick "haan"s for the same offer confirm it once: the offer is claimed in one database step before stock is cut.
- Freight is ₹0.004 per kg per km between district headquarters (`FREIGHT_RS_PER_KG_KM`).
- Prices in the test data follow the real market: urea about ₹266 per 45 kg bag (government fixed), DAP about ₹1,350 per 50 kg bag.
- A price is flagged when it is more than 25% away from the median ₹/kg of at least two other active listings for the same product in the same cluster. A seller with fewer than two rivals in their cluster is compared with every cluster, so a lone ₹40/kg DAP seller is still flagged.
- One listing per seller per product. Listing a product again says it replaces the old one; "more", "extra" or "aur 20 bag" adds the bags to it instead.
- The buyer sees the vendor's name and district before confirming, and the phone number only after `Haan`.
- Money and stock use `Decimal`. Stock is stored in kilograms. The original price unit is kept.

## Tests and accuracy

`pytest` covers the labelled messages, the confirmation gate, a 250 bag DAP split, the vendor's deal notice, landed-cost ranking, the outlier flag, an empty cluster, off-topic chat, picking an offer in words (by number or by vendor name), questions about a deal (a vendor's number before and after `Haan`), the checks on what the LLM returns, and the live market: the change log, who is and is not messaged about a change, the rate re-check at `Haan`, and every figure on the Gramik live screen.

```bash
python -m app.intelligence.evaluate --no-write                          # rules on every set, print only
python -m app.intelligence.evaluate --reader both --llm-sets blind3 --no-write   # also the LLM (needs a key, ~10 min)
```

On **blind3**, 40 messages written by a fresh agent after every fix and scored once, with no
changes made for it:

| Reader | Fully correct | Intent | Product | Price | Stock |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rules only (60% now, after the later "dono" fix) | 57% | 85% | 100% | 81% | 81% |
| LLM (`gpt-oss-120b` on Groq) + checks in code | **88%** | 98% | 100% | 93% | 100% |

Earlier sets were used to find and fix mistakes, so their later scores are optimistic: on blind2
the LLM went from 70% on its first blind run to 95% after fixes made from its misses. The rules
score 100% on the 61 dev messages because they were written against them; that number says little.
Full table, history and every miss: `docs/ACCURACY.md`.

## Tools

Cursor, with the Grok model, was used to help write this prototype. Claude Code (Anthropic) was used to review it against the brief, fix bugs found by sending off-topic messages, add the vendor deal notice and landed-cost matching, write tests, and check the LLM reader. The three blind test sets were written by separate Claude agents that were not shown any code or prompt.

The running app calls an LLM only when a key is set. The model only reads the chat. Listings, stock, and deals stay in `app/services`. Why that split, and what a message costs, is in `docs/DESIGN_NOTE.md`.
