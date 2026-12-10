# Low-level design: live rates and stock for NPL trade

Read [`HLD.md`](HLD.md) first. This document is the detail under it: modules, tables,
functions, algorithms, state machines, interfaces, errors and tests.

Sections 1–11 describe code that exists in this repository; file and function names are real.
Section 12 is the production design, which is **not built**; its names are proposals.

## 1. Modules

| File | Layer | Responsibility | May write to the database |
| --- | --- | --- | --- |
| `app/intelligence/reader.py` | Read | Send the message to the LLM, parse its JSON, drop any number not in the text; fall back to rules | No |
| `app/intelligence/parser.py` | Read | Rule parser: the fallback, and the source of units the model left empty | No |
| `app/intelligence/units.py` | Read | Convert any rate to ₹/kg and any quantity to kg; standard bag per product | No |
| `app/services/chat.py` | Orchestration | One inbound message → one reply. Holds the confirmation gate | Only through the services below |
| `app/services/inventory.py` | Write | **The only code that changes a listing or stock.** Writes the event with each change | Yes |
| `app/services/alerts.py` | Decide | Who is messaged about an event; buyer interest | Alert rows, `interests`, `listing_events.notified` |
| `app/services/matching.py` | Decide | Rank offers for a buyer by landed cost; split an order | No |
| `app/services/pricing.py` | Decide | Median, HIGH/LOW flag, the suggested rate | `listings.price_flag` |
| `app/services/places.py`, `geo.py` | Decide | 75 UP districts, 7 market districts, distance | No |
| `app/services/live.py` | Read model | Plain rows for the screens. No Streamlit import, so it is unit-tested | No |
| `app/services/format.py` | Shared | Rupee and quantity text; one rate unit per product | No |
| `app/database/models.py` | Data | Tables and constraints | — |
| `streamlit_app.py` | UI | Chat, rate board, deals, Gramik live. Draws rows; holds no logic | No |

Dependency rule: `streamlit_app` → `services` → `database`. `intelligence` imports nothing
from `services`. `live.py` and `alerts.py` never call the LLM.

## 2. Tables

Types are as declared in SQLAlchemy. Money is `Numeric`, never float. All timestamps are UTC.

### 2.1 `listings` (existing): what a seller offers now

| Column | Type | Notes |
| --- | --- | --- |
| `id` | int PK | |
| `vendor_id` | int FK → vendors, indexed | |
| `product_id` | int FK → products, indexed | |
| `price` | Numeric(12,2) | As the seller said it: 1350 |
| `price_unit` | varchar(20) | As the seller said it: `bag`, `kg`, `quintal`, `ton` |
| `package_size_kg` | Numeric(10,3) null | 50 for a DAP bag |
| `normalized_price_per_kg` | Numeric(12,4) | 27.0000. Every comparison uses this |
| `quantity_available_kg` | Numeric(12,3) | Stock, in kg. 0 = sold out |
| `status` | varchar(20), indexed | `active`, `removed`, `expired` |
| `price_flag` | varchar(20) | `ok`, `high`, `low`, `unknown` |
| `expires_at` | timestamptz | Now + 7 days on every save |
| `created_at`, `updated_at` | timestamptz | |

Constraints: `UNIQUE (vendor_id, product_id)`; `price > 0`; `normalized_price_per_kg > 0`;
`quantity_available_kg >= 0`; `status` and `price_flag` in their lists.

### 2.2 `listing_events` (new): one row per change, never edited

| Column | Type | Notes |
| --- | --- | --- |
| `id` | int PK | Increasing. This is the order of events and the cursor for every reader |
| `listing_id` | int FK → listings (cascade), indexed | |
| `vendor_id` | int FK → vendors | Copied from the listing so a reader needs no join to filter |
| `product_id` | int FK → products, indexed | Same |
| `cluster_id` | int FK → clusters, null | The seller's district at the time |
| `kind` | varchar(20) | `listed`, `updated`, `sold`, `removed`, `expired` (CHECK) |
| `old_price_per_kg` | Numeric(12,4) null | Null when there was no "before" |
| `new_price_per_kg` | Numeric(12,4) null | Null for `removed` and `expired` |
| `old_quantity_kg` | Numeric(12,3) null | |
| `new_quantity_kg` | Numeric(12,3) null | Null for `removed` and `expired` |
| `package_size_kg` | Numeric(10,3) null | To show the change in bags |
| `order_id` | int FK → orders (set null), null | Set on `sold` |
| `notified` | JSON null | `[{"name": "Imran Ali", "role": "seller"}, ...]`: who was messaged |
| `created_at` | timestamptz, indexed | |

Which fields each kind fills:

| Kind | Written by | old rate | new rate | old stock | new stock | order |
| --- | --- | --- | --- | --- | --- | --- |
| `listed` | `save_listing`, when the listing was not active before | — | ✓ | — | ✓ | — |
| `updated` | `save_listing`, when rate or stock differs from before | ✓ | ✓ | ✓ | ✓ | — |
| `sold` | `confirm_purchase`, once per listing in the deal | ✓ | ✓ (same) | ✓ | ✓ | ✓ |
| `removed` | `remove_listing` | ✓ | — | ✓ | — | — |
| `expired` | `expire_stale` | ✓ | — | ✓ | — | — |

A save that changes neither rate nor stock writes no event.

### 2.3 `interests` (new): a buyer asked

| Column | Type | Notes |
| --- | --- | --- |
| `id` | int PK | |
| `buyer_phone` | varchar(20), indexed | |
| `buyer_name` | varchar(120) null | |
| `product_id` | int FK → products, indexed | |
| `district` | varchar(100) | Where freight is counted from. Any of the 75 UP districts |
| `quantity_kg` | Numeric(12,3) null | Null when he only asked the rate |
| `asked_at` | timestamptz | Reset each time he asks again |

Constraint: `UNIQUE (buyer_phone, product_id)`.

### 2.4 `messages` (existing): how an alert is stored

Every inbound text and its reply is one row. An alert reuses the table, so the chat thread
needs no second source:

| Column | Value for an alert |
| --- | --- |
| `original_message` | `""` (the person sent nothing) |
| `sender_phone`, `sender_name` | The **receiver** |
| `intent` | `unknown` |
| `processing_status` / `confirmation_status` | `completed` / `not_required` |
| `reply_text` | The alert text |
| `extracted_data` | `{"kind": "alert", "role": "seller" or "buyer", "product": "DAP", "event_id": 42}` |

Because its status is `completed`, an alert is never mistaken for an open question, and
because `original_message` is empty it is skipped when the chat's language is worked out.

### 2.5 `orders`, `order_allocations` (existing)

One `orders` row per buyer request; one `order_allocations` row per seller in it, holding
`allocated_quantity_kg` and `agreed_price_per_kg`. A 250-bag order split across two sellers
has two allocations and produces two `sold` events.

## 3. Lifecycles

### 3.1 A listing

```mermaid
stateDiagram-v2
    [*] --> active: save_listing writes listed
    active --> active: save_listing writes updated
    active --> active: confirm_purchase writes sold
    active --> removed: remove_listing writes removed
    active --> expired: expire_stale writes expired
    removed --> active: save_listing writes listed
    expired --> active: save_listing writes listed
```

"Sold out" is not a status. It is `active` with `quantity_available_kg = 0`: shown on the
board as "0 (sold out)", never offered to a buyer, and back on sale when the seller posts stock.

### 3.2 A buyer's interest

```mermaid
stateDiagram-v2
    [*] --> waiting: asks to buy or asks the rate
    waiting --> waiting: asks again, the 24 hours restart
    waiting --> [*]: deal confirmed, forget_interest
    waiting --> lapsed: 24 hours pass
    lapsed --> waiting: asks again
```

`lapsed` is not stored. `waiting_interests` filters on `asked_at >= now - INTEREST_HOURS`.

### 3.3 An open question (`messages.processing_status`)

```mermaid
stateDiagram-v2
    [*] --> needs_input: a field is missing, the bot asks for it
    needs_input --> awaiting_confirmation: every field known, the bot reads it back
    [*] --> awaiting_confirmation: the message was complete
    awaiting_confirmation --> completed: haan, claimed and applied
    awaiting_confirmation --> rejected: nahi, or the person moved on
    awaiting_confirmation --> failed: stock or rate changed
    needs_input --> rejected: the person moved on
```

## 4. Write paths

All four run inside the caller's SQLAlchemy session. The chat handler commits once per
inbound message, so a listing change, its event and its alerts commit together or not at all.

### 4.1 `save_listing(session, vendor, *, product_name, price, price_unit, package_size_kg, quantity_kg, keep_quantity) -> Listing`

```
product = get_product(product_name)                       # CatalogueError if unknown
per_kg  = price_per_kg(price, price_unit, package_size_kg, product)
listing = find_listing(vendor.id, product.id)             # at most one: UNIQUE(vendor, product)
before  = (listing.per_kg, listing.stock) if listing is active else None

if listing is None:  insert it (stock is required)
else:                rewrite rate, unit, bag size; status = active; expires_at = now + 7 days
                     stock = quantity_kg unless keep_quantity
flush

if before is None:                         log_event(listing, LISTED)
elif before != (listing.per_kg, stock):    log_event(listing, UPDATED, old rate, old stock)

recompute_flags(product, vendor's cluster)                # HIGH / LOW against the median
```

### 4.2 `remove_listing(session, vendor, product_name) -> Listing | None`

Logs `removed` with the old rate and stock if the listing was active, sets
`status = removed`, re-flags the cluster. Returns `None` if there was nothing to remove.

### 4.3 `confirm_purchase(session, *, buyer_name, buyer_phone, buyer_location, cluster_id, product_id, requested_kg, legs) -> Order`

```
open a savepoint
    insert the order
    for each leg (listing_id, quantity_kg):
        listing = get(listing_id)
        if not active, or expired, or listing.stock < quantity:
            raise InsufficientStockError            # the savepoint rolls back every leg
        had = listing.stock
        listing.stock -= quantity
        log_event(listing, SOLD, old rate, old stock = had, order_id)
        insert an allocation at the listing's rate now
close the savepoint
```

All legs succeed or none does. A two-seller split can never cut one seller's stock and fail
on the other.

### 4.4 `expire_stale(session, now=None) -> int`

Sets `status = expired` on active listings past `expires_at` and logs `expired` for each.
Called at the start of every read of the board and every match, so a stale listing is never
shown or offered. (In production a scheduled job does this each minute; see 12.6.)

### 4.5 `log_event(session, listing, kind, *, old_price_per_kg=None, old_quantity_kg=None, order_id=None) -> ListingEvent`

The caller passes only the "before" side. The "after" side is read from the listing as it
stands, so it cannot disagree with the row. For `removed` and `expired` the "after" side is null.

## 5. Where the alert engine is called

`chat.py` wraps each write in a before-and-after pair:

```
_apply_listing (seller said haan):
    market = alerts.snapshot(session, product.id)        # sellers with stock, last event id
    inventory.save_listing(...)  or  inventory.remove_listing(...)
    alerts.fan_out(session, market)

_apply_deal (buyer said haan):
    market = alerts.snapshot(session, product_id)
    inventory.confirm_purchase(...)
    notify each seller in the deal (who bought, how much, stock left)
    alerts.forget_interest(session, buyer.phone, product_id)
    alerts.fan_out(session, market)

_offer_saved_items / _price_check (buyer asked):
    alerts.remember_interest(session, phone, name, product, district, quantity_kg)
```

## 6. The alert engine (`app/services/alerts.py`)

### 6.1 Types

```python
@dataclass(frozen=True)
class Standing:  # one seller's place in the market for a product
    listing_id: int
    vendor_id: int
    cluster_id: int
    per_kg: Decimal


@dataclass(frozen=True)
class Snapshot:  # the market for one product at one moment
    product_id: int
    last_event_id: int  # fan_out handles events with a higher id
    standings: tuple[Standing, ...]
```

`snapshot` lists active, unexpired listings with stock above zero. A sold-out seller is not
in the market, which is what makes a sell-out move the others up.

### 6.2 `fan_out(session, before: Snapshot) -> int`

```
events = listing_events where product_id = before.product_id
                          and id > before.last_event_id
                          and kind != expired
                        order by id
after  = snapshot(product_id)
told   = {}                                   # phones already messaged in this call
for event in events:
    sent  = _tell_rivals(event, before, after, told)
    sent += _tell_buyers(event, told)
    event.notified = sent or None
return len(told)
```

`told` enforces **one message per person per change**. A split deal writes two `sold` events;
a seller who is affected by both hears once.

### 6.3 `_tell_rivals`: the seller rule

```
if event is SOLD and the listing still has stock:  return      # nobody's place changed
near = clusters within ALERT_RADIUS_KM of the event's cluster, plus that cluster
was  = before.standings in `near`
now  = after.standings  in `near`
lowest_moved = min rate of `was` != min rate of `now`

for mine in now, except the seller who made the change:
    rank_now = 1 + number of sellers in `now` with a lower rate than mine
    rank_was = the same over `was`, or None if mine was not on the board
    if rank_now == rank_was and not lowest_moved:  continue    # nothing changed for him
    if mine's phone in told, or cooling:           continue
    text = headline(event) + position(mine's rate, rank_now, count)
    if rank_now > 1:  text += lowest(min rate of `now`)
    send; add to told
```

- **Ties share a rank.** Two sellers at ₹1330 are both #1. Rank counts strictly cheaper sellers.
- **Rank is by rate, not landed cost.** A seller can check it against the board himself.
- The headline depends on the event: `repriced` ("ne rate ₹1360 → ₹1300/bag kiya"), `listed`,
  `sold_out`, `gone`.

Worked cases, with Imran ₹1330, Ramesh ₹1350, Anita ₹1360 (Lucknow and Barabanki, 26 km apart):

| Event | `was` ranks | `now` ranks | Lowest | Sent to |
| --- | --- | --- | --- | --- |
| Anita → ₹1355 | I1 R2 A3 | I1 R2 A3 | 1330 = 1330 | nobody |
| Anita → ₹1320 | I1 R2 A3 | A1 I2 R3 | 1330 → 1320 | Imran, Ramesh |
| Anita → ₹1340 | I1 R2 A3 | I1 A2 R3 | 1330 = 1330 | Ramesh (2 → 3). Imran is still #1 |
| Imran sells his last bag | I1 R2 A3 | R1 A2 | 1330 → 1350 | Ramesh, Anita |
| Imran sells 20 of his 80 bags | — | — | — | nobody (guard on the first line) |
| Imran changes stock only | I1 R2 A3 | I1 R2 A3 | same | nobody |
| A new seller lists at ₹1325 | I1 R2 A3 | N1 I2 R3 A4 | 1330 → 1325 | Imran, Ramesh, Anita |

Each row was run against the code on the demo data and gives this result. The demo data has a
fourth DAP seller, Deepak at ₹2000 (flagged HIGH). He is last in every case, so his rank never
moves, and he is messaged only in the rows where the lowest rate moved.

### 6.4 `_tell_buyers`: the buyer rule

```
news = _good_news(event)        # "fresh": listed, or stock went from 0 to above 0
                                # "drop":  updated with new rate < old rate
                                # None:    a rise, a removal, a sale, a stock-only change
if news is None or the listing has no stock:  return

for interest in waiting_interests(product):           # asked within INTEREST_HOURS
    if interest is the seller's own, or the phone is in told:  continue
    origin = buyer_origin(interest.district)          # any UP district
    best   = match_product(product, origin, interest.quantity or one bag,
                           exclude_phone = buyer).options[0]
    if best is not the listing that changed:  continue     # someone else is still cheaper
    if cooling:  continue
    send "drop" or "fresh" text: rate, freight if any, seller, place, stock, how to order
    add to told
```

The test for "matters to this buyer" reuses the same matcher that builds an offer, so an
alert never points at a seller the bot would not then offer first.

### 6.5 Supporting functions

| Function | Behaviour |
| --- | --- |
| `_nearby(session, centre) -> set[int]` | Cluster ids within `ALERT_RADIUS_KM` by straight-line distance between district headquarters |
| `_lowest(standings) -> Decimal or None` | The minimum ₹/kg |
| `_rank(standings, mine) -> int or None` | 1 + count of strictly cheaper sellers; `None` if not present |
| `remember_interest(...)` | Upsert on (phone, product); resets `asked_at`; keeps the last known quantity |
| `forget_interest(session, phone, product_id)` | Delete after a confirmed deal |
| `waiting_interests(session, product_id=None)` | Rows with `asked_at` inside the window, newest first |
| `chat_language(session, phone)` | The language of most of the person's last 5 own messages; alerts are written in it |
| `_cooling(session, phone, product)` | True if this person got an alert for this product within `ALERT_COOLDOWN_SECONDS`. 0 turns it off |
| `_send(...)` | Insert the alert row described in 2.4 |

### 6.6 Alert texts

Eight templates, each in English, Hindi and Hinglish (`_TEXTS`). No LLM writes an alert.

| Key | Hinglish |
| --- | --- |
| `repriced` | `{place} {product}: {seller} ne rate {old} → {new} kiya.` |
| `listed` | `{place} {product}: {seller} ne {new} par {stock} lagaya.` |
| `sold_out` | `{place} {product}: {seller} ka stock bik gaya.` |
| `gone` | `{place} {product}: {seller} ne listing hata di.` |
| `position` | `Aapka rate {mine}. Ab aap {count} sellers me #{rank} par ho.` |
| `lowest` | `Sabse kam rate ab {low}.` |
| `drop` | `Rate kam hua: {product} ab {rate}{freight}, {seller}, {place}{km}. Stock {stock}. Lena ho to likho: {product} {want} chahiye` |
| `fresh` | `Naya stock: {product} {rate}{freight}, {seller}, {place}{km}. Stock {stock}. Lena ho to likho: {product} {want} chahiye` |

### 6.7 Cost of one `fan_out`

With `s` sellers of the product and `b` waiting buyers: the seller rule is `O(s²)` (a rank is
a count over `s`), the buyer rule is `O(b × s)` (one match per buyer). For a district market
`s` is under 20, so both are small. If `b` grows, filter buyers by district distance before
matching.

## 7. The rate re-check at `Haan` (`app/services/chat.py`)

```mermaid
sequenceDiagram
    autonumber
    participant B as Buyer
    participant C as _apply_pending
    participant K as _check_rates
    participant D as _apply_deal
    participant O as _offer_again
    B->>C: haan
    C->>C: _claim the open offer with one conditional UPDATE
    C->>K: every order in the offer
    alt every rate is as shown
        K-->>C: ok
        C->>D: confirm_purchase, notify sellers, fan_out
        D-->>B: deal confirmed, phone numbers
    else a rate moved
        K-->>C: PriceChangedError with the old and new rate
        C->>C: close the old offer as failed
        C->>O: same product, quantity and district
        O-->>B: who changed the rate, then the offers as they stand now
    end
```

- `_claim(session, pending) -> bool` runs `UPDATE messages SET processing_status='completed'
  WHERE id=? AND processing_status='awaiting_confirmation'` and commits. Of two fast `haan`s,
  only the one whose update touches a row goes on.
- `_check_rates(session, order, option_index)` compares the `per_kg` saved in the offer with
  `listing.normalized_price_per_kg` now, for every leg, **before any stock is cut**. A
  multi-product order is checked whole first, so it is never half-applied.
- `_offer_again(session, speaker, draft, note, language)` rebuilds the request from the saved
  draft, runs the normal matching, and puts the note above the new offer. The new offer is a
  fresh open question that needs its own `Haan`.

## 8. Matching (`app/services/matching.py`), as the alert engine uses it

```
landed_per_kg = listing.normalized_price_per_kg + FREIGHT_RS_PER_KG_KM × distance_km
offers sorted by (landed_per_kg, -min(stock, requested), listing.id)
split:  if one seller can fill the order, take the cheapest such seller
        else fill from the cheapest landed cost upward
```

`match_product(..., exclude_phone)` drops the buyer's own listings.

## 9. Read models (`app/services/live.py`)

Each function takes a session and returns plain dicts and strings. The screen only draws them.

| Function | Returns | Source |
| --- | --- | --- |
| `latest_event_id(session) -> int` | The highest event id | `max(listing_events.id)` |
| `feed(session, limit=40, after_id=0)` | Rows: `id`, `When`, `Seller`, `District`, `Product`, `Change`, `Alert sent to`. Newest first. `after_id` gives only what is new | `listing_events` |
| `last_changes(session)` | `{listing_id: latest event}` | `listing_events` |
| `ladder(session, product, district=None)` | Rows: `#`, `Seller`, `District`, `Rate`, `Above lowest`, `Stock`, `Last change`, `Flag`. Sold-out sellers have no rank | `listings` + `last_changes` |
| `spread(session, product, district=None)` | `sellers`, `lowest`, `highest`, `gap`, leaving out flagged rates | `listings` |
| `rate_history(session, product, district=None)` | Chart points: `time`, `seller`, `rate` (₹ per bag), `change`. One per rate change plus a point at "now" | `listing_events` |
| `overview(session)` | One row per product per district: `Sellers`, `Lowest`, `Middle`, `Highest`, `Gap`, `Stock`, `Flagged`, `Last change` | `listings` |
| `numbers(session)` | Six headline figures | `listings`, `listing_events`, `orders`, `interests` |
| `waiting(session)` | Rows: `Buyer`, `District`, `Product`, `Wants`, `Lowest rate now` or "no seller", `Asked` | `interests` + `listings` |
| `seller_slots(session, product)` | A fixed colour slot per seller, by who listed first | `listing_events` |

Text helpers: `describe(event)` gives "Rate ₹1360 → ₹1300/bag (↓ ₹60)", "Sold 80 bag, sold
out", "Listed 40 bag at ₹1700/bag". `short(event)` gives "↓ ₹60 · 20 s ago". `ago(moment)` is
coarse on purpose ("just now", "30 s ago", "5 min ago") so a table does not change every tick.

**One unit.** `rate_text(per_kg, bag_kg)` shows every seller of a product in its standard
bag, even one who quoted per kg. Without this ₹27/kg and ₹1350/bag sit in one column.

## 10. The screens (`streamlit_app.py`)

| View | Function | Refresh |
| --- | --- | --- |
| Chat thread | `_thread()` | `@st.fragment(run_every="2s")` |
| Rate board | `_board()` | same |
| Gramik live | `_live()` | same |
| Deals | `_deals()` | on click |

- A fragment re-runs alone on its timer; the rest of the page, including the message box, is
  not redrawn, so typing is not interrupted.
- **Toasts.** `_live` keeps `st.session_state.seen_event`. Each run it asks
  `feed(after_id=seen_event)` and raises a toast per new event, then stores the newest id.
  This is the same cursor idea the production WebSocket uses.
- **Chart.** `_rate_chart` draws step-after lines (a rate holds until it changes), one fixed
  colour per seller, a dot at each change, a label at each line's end. Flagged sellers are
  left out so a ₹2000 outlier does not flatten ₹50 gaps.
- An alert row is drawn in the receiver's thread with a bell.

## 11. Settings, errors and tests

### 11.1 Settings (`app/core/config.py`, all from the environment)

| Name | Default | Meaning |
| --- | --- | --- |
| `ALERT_RADIUS_KM` | 50 | Sellers this close are rivals |
| `INTEREST_HOURS` | 24 | How long a buyer who asked stays on the list |
| `ALERT_COOLDOWN_SECONDS` | 0 | Minimum gap between alerts to one person for one product. 0 = off |
| `LISTING_TTL_DAYS` | 7 | A listing expires this long after its last save |
| `FREIGHT_RS_PER_KG_KM` | 0.004 | Freight in the landed cost |
| `OUTLIER_LOW_RATIO`, `OUTLIER_HIGH_RATIO` | 0.75, 1.25 | A rate outside this band of the median is flagged |
| `MIN_PEER_LISTINGS` | 2 | Rivals needed before a median means anything |

### 11.2 Errors

| Error | Raised when | What the person sees | Data effect |
| --- | --- | --- | --- |
| `PriceChangedError` | A rate in the offer differs from the listing at `Haan` | "X ne DAP ka rate badla: old → new. Ab ka offer yeh hai." and a new offer | None; old offer closed as failed |
| `InsufficientStockError` | Stock is short at `Haan` | "Stock badal gaya. Dobara poochho." | Savepoint rolled back |
| `CatalogueError` | Unknown product or place, or a rate that cannot be converted | A question asking for the missing or wrong field | None |
| LLM failure or HTTP 429 | The API errors or is rate-limited | Nothing: one retry, then the rule parser answers | None |

### 11.3 Tests (`tests/test_live_market.py`, 20 tests)

| Rule | Test |
| --- | --- |
| Every change writes an event with before and after | `test_every_change_is_logged_with_before_and_after` |
| New lowest rate → every nearby seller | `test_a_new_lowest_rate_is_told_to_every_nearby_seller` |
| A cut that moves nobody → no message | `test_a_cut_that_moves_nobody_is_not_sent` |
| Stock-only change → no seller message | `test_a_stock_change_alone_tells_no_seller` |
| Buyer who asked hears of a drop | `test_a_buyer_who_asked_the_rate_hears_when_it_drops` |
| A rise, or a dearer seller, is not sent to a buyer | `test_a_rise_or_a_dearer_seller_is_not_news_for_a_buyer` |
| A buyer who bought gets no more alerts | `test_a_buyer_who_bought_is_left_alone` |
| Unserved demand is told when stock arrives | `test_a_buyer_nobody_could_serve_hears_when_stock_arrives` |
| A sell-out moves the others up | `test_a_sell_out_moves_the_sellers_below_up` |
| A partial sale tells no seller | `test_a_sale_that_leaves_stock_tells_no_seller` |
| Cooldown | `test_cooldown_holds_back_a_second_alert_for_the_same_product` |
| `Haan` after a rate move re-offers and cuts nothing | `test_haan_after_the_rate_moved_shows_the_new_offer_and_cuts_nothing` |
| The suggested median ignores flagged rates | `test_the_suggested_median_ignores_a_flagged_rate` |
| Feed, ladder, units, sold-out row, headline numbers, chart, `ago` | the seven `test_the_feed…` to `test_ago…` tests |

The whole suite is 179 tests.

## 12. Production design (not built)

### 12.1 New tables

```sql
-- One inbound WhatsApp message, exactly once.
CREATE TABLE inbound_messages (
    wa_message_id  text PRIMARY KEY,           -- WhatsApp's id; a redelivery hits this key
    sender_phone   text NOT NULL,
    body           text NOT NULL,
    received_at    timestamptz NOT NULL DEFAULT now(),
    processed_at   timestamptz
);

-- One alert to one person for one event, exactly once.
CREATE TABLE alert_deliveries (
    event_id       bigint NOT NULL REFERENCES listing_events(id),
    receiver_phone text   NOT NULL,
    role           text   NOT NULL CHECK (role IN ('seller', 'buyer')),
    body           text   NOT NULL,
    channel        text   NOT NULL CHECK (channel IN ('session', 'template')),
    status         text   NOT NULL DEFAULT 'queued'
                   CHECK (status IN ('queued', 'sent', 'delivered', 'failed', 'held')),
    attempts       int    NOT NULL DEFAULT 0,
    wa_message_id  text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    sent_at        timestamptz,
    PRIMARY KEY (event_id, receiver_phone)     -- the idempotency key
);

-- Where each reader of the event log has got to.
CREATE TABLE event_cursors (
    reader         text PRIMARY KEY,           -- 'notifier'
    last_event_id  bigint NOT NULL
);

-- Opt-outs.
CREATE TABLE alert_preferences (
    phone          text PRIMARY KEY,
    alerts_on      boolean NOT NULL DEFAULT true,
    updated_at     timestamptz NOT NULL DEFAULT now()
);
```

`listing_events.notified` is then derived from `alert_deliveries` and can be dropped.

Indexes to add on Postgres:

```sql
CREATE INDEX ix_events_product_id   ON listing_events (product_id, id);
CREATE INDEX ix_events_listing_id   ON listing_events (listing_id, id DESC);
CREATE INDEX ix_listings_live       ON listings (product_id) WHERE status = 'active';
CREATE INDEX ix_interests_product   ON interests (product_id, asked_at DESC);
CREATE INDEX ix_deliveries_queue    ON alert_deliveries (status, created_at) WHERE status = 'queued';
```

### 12.2 Webhook

```
POST /webhooks/whatsapp
    verify X-Hub-Signature-256 against the app secret        -> 401 if wrong
    for each message in the payload:
        INSERT INTO inbound_messages ... ON CONFLICT (wa_message_id) DO NOTHING
        if inserted: enqueue {wa_message_id, sender_phone}
    return 200                                                # within a second, always
```

Delivery-status callbacks update `alert_deliveries.status` by `wa_message_id`.

### 12.3 Chat worker

```
take a job; take a per-sender lock (so one person's messages are handled in order)
reply = handle_message(session, speaker, body)               # today's function, unchanged
commit                                                        # listing + event together
send reply through the Sender
mark inbound_messages.processed_at
```

Stock cuts change from the SQLite savepoint to row locks:

```sql
SELECT * FROM listings WHERE id = ANY(:ids) ORDER BY id FOR UPDATE;
```

Locking in id order means two split deals over the same sellers cannot deadlock.

### 12.4 Notifier

```
loop:
    wait for NOTIFY listing_event, or 1 second
    begin
        cursor = SELECT last_event_id FROM event_cursors WHERE reader='notifier' FOR UPDATE
        events = SELECT * FROM listing_events WHERE id > cursor ORDER BY id LIMIT 100
        for event in events:
            receivers = seller rule + buyer rule                # section 6, unchanged
            for r in receivers:
                skip if alert_preferences says off
                INSERT INTO alert_deliveries (event_id, receiver_phone, ...)
                    ON CONFLICT DO NOTHING                      # a replay inserts nothing
            publish to Redis channel 'events': the payload in 12.6
        UPDATE event_cursors SET last_event_id = last event's id
    commit
```

The rules need the market just before and just after each event, and the Notifier may be a
few events behind the database. So it does not read `listings` for this. It keeps the market
per product in memory, and for each event in id order takes `was` = that market, applies the
event's `new_price_per_kg` and `new_quantity_kg` to get `now`, and judges the event on that
pair. On start it rebuilds the market by replaying events. That is why each event stores both
sides, and why the prototype's `fan_out(before, after)` signature carries over unchanged.

A gap in ids (an event whose transaction is still open) is handled by reading only ids below
the oldest open transaction, or by taking the same advisory lock in writers and the Notifier.

### 12.5 Sender

```
take queued deliveries, oldest first
channel = 'session'  if the receiver messaged us within 24 hours     # free text, free
          'template' otherwise                                       # approved template, paid
if cooldown is active for (receiver, product): status = 'held'       # sent later as one summary
POST to the WhatsApp Cloud API
    2xx        -> status = 'sent', keep wa_message_id
    429 / 5xx  -> attempts += 1, retry after 2^attempts seconds, at most 5 times
    4xx        -> status = 'failed'                                  # shown on the Gramik feed
```

Templates to register. They would be submitted as utility templates; Meta's review decides the
category, and a template it classes as marketing costs more per message:

| Name | Body |
| --- | --- |
| `rival_rate_change` | `{{1}} {{2}}: {{3}} ne rate {{4}} → {{5}} kiya. Aapka rate {{6}}. Ab aap {{7}} sellers me #{{8}} par ho.` |
| `rival_gone` | `{{1}} {{2}}: {{3}} ka stock ab nahi hai. Aapka rate {{4}}. Ab aap {{5}} sellers me #{{6}} par ho.` |
| `buyer_rate_drop` | `Rate kam hua: {{1}} ab {{2}}, {{3}}, {{4}}. Stock {{5}}. Lena ho to reply karo.` |
| `market_summary` | `{{1}} {{2}}: pichhle {{3}} minute me {{4}} badlav. Sabse kam rate {{5}}. Aapka rate {{6}}, #{{7}}.` |

### 12.6 Dashboard API and WebSocket

```
GET /api/numbers                                 -> the six figures
GET /api/products                                -> products on the board
GET /api/ladder?product=DAP&district=Lucknow     -> ladder rows + spread
GET /api/history?product=DAP&district=Lucknow    -> chart points
GET /api/feed?after_id=0&limit=40                -> feed rows
GET /api/overview                                -> one row per product per district
GET /api/waiting                                 -> waiting buyers
WS  /ws/events?after_id=41                       -> events with id > 41, then live
```

Each endpoint returns what the matching `live.py` function returns today. One pushed event:

```json
{
  "id": 42,
  "kind": "updated",
  "at": "2026-12-10T09:14:03Z",
  "listing_id": 3,
  "seller": "Anita Sharma",
  "product": "DAP",
  "district": "Lucknow",
  "bag_kg": 50,
  "old": {"per_kg": "27.2000", "stock_kg": "3000.000"},
  "new": {"per_kg": "26.0000", "stock_kg": "3000.000"},
  "change": "Rate ₹1360 → ₹1300/bag (↓ ₹60)",
  "notified": [
    {"name": "Imran Ali", "role": "seller"},
    {"name": "Sunil", "role": "buyer"}
  ]
}
```

The screen keeps `last_id`. On an event it ignores any id not above `last_id`, prepends the
feed row, and re-fetches the ladder and history only if `product` is the one on show. On
reconnect it opens the socket with `after_id=last_id` and receives what it missed.

A scheduled job replaces the read-time `expire_stale`: each minute it expires listings past
`expires_at` and writes their events, so an expiry reaches the feed on time.

### 12.7 What does not change

`handle_message`, the three `inventory` write functions, the two alert rules and every
`live.py` function are used as they are. Production adds transport around them: a webhook in
front, a queue between, a worker loop around `fan_out`, and HTTP and WebSocket in front of
`live.py`. The code is already split along those lines, which is why the prototype's 20
live-market tests remain the tests of the production rules.
