# Live rates and stock: flow, logic, and how I would build it

Gramik's trade with retailers here is in NPL products: brands Gramik sells but does not make,
so it does not set their price. Retailers A, B and C hold the same product ₹50–70 a bag apart,
and the rates move. When A changes a rate or sells stock, three groups should know at once:
the other sellers, the buyers, and Gramik.

This note is the flow and the logic. A working version of it is in the app (`Gramik live`);
the last section says what the prototype does and what production would add.

The full design is in two documents: [`HLD.md`](HLD.md) (requirements, architecture,
decisions, failure handling) and [`LLD.md`](LLD.md) (tables, functions, algorithms,
interfaces). This note is the short version.

## 1. The idea in three lines

1. **Every change is an event.** A rate change, a stock change, a sale, a removal and an
   expiry each write one row that is never edited.
2. **There is one place that writes.** The chat handler changes the listing and writes the
   event together, so a change cannot happen without its event.
3. **Everything else reads events.** The alerts, the live screen, the board's "↓ ₹60" and the
   rate chart are all readers. Adding a new reader changes nothing upstream.

## 2. The flow of one change

```mermaid
sequenceDiagram
    autonumber
    participant A as Seller A
    participant Bot as Bot
    participant DB as Database
    participant Rules as Alert rules
    participant BC as Sellers B and C
    participant Buy as Waiting buyers
    participant G as Gramik live screen
    A->>Bot: DAP ka rate 1300 kar do
    Bot->>A: DAP, 1300 per bag. Sahi hai?
    A->>Bot: haan
    Bot->>DB: update the listing and add an event, in one transaction
    DB->>Rules: the new event
    Rules->>BC: A changed the rate, here is your rank now
    Rules->>Buy: DAP is cheaper for you now
    DB->>G: the feed, the table and the chart update
```

Steps 1 to 3 are the existing bot: the LLM reads, code checks every number, the seller
confirms. Nothing below happens for a message that was never confirmed.

| Who | What they need | How it reaches them |
| --- | --- | --- |
| Other sellers (B, C) | A's new rate, and where it leaves them | A WhatsApp message, only when it changes something for them |
| Buyers | A lower rate, or stock arriving, for a product they asked about | A WhatsApp message, only when it is now their cheapest offer |
| Gramik | Everything | The live screen |

A trader has no screen to refresh, so for a trader real time is a message. Gramik has a
screen, so for Gramik real time is a view that updates by itself.

## 3. The data

Three tables carry it. The first existed; the other two are new.

| Table | One row is | Key columns |
| --- | --- | --- |
| `listings` | What a seller offers **now**. One per seller per product | rate (₹/kg), stock (kg), status, expires_at |
| `listing_events` | One **change** to a listing. Never edited | listing, seller, product, district, kind, old and new rate, old and new stock, order, who was messaged, time |
| `interests` | A buyer **asked** for a product or its rate. One per buyer per product | buyer, product, district, quantity, asked_at |

`kind` is one of `listed`, `updated`, `sold`, `removed`, `expired`. Rates are stored in ₹/kg
and stock in kg, so a seller who quoted ₹27/kg and one who quoted ₹1350/bag can be ranked.
The screen shows both in the product's standard bag.

## 4. The logic: who is messaged

Three sellers ₹50 apart who each trim ₹10 would message each other all day, and outside
WhatsApp's 24-hour window every message is a paid template. So the rule is: **message a
person only when the change changes something for them.**

```mermaid
flowchart TD
    E["A listing changed"] --> S["Each other seller of the product within 50 km"]
    S --> Q1{"Did their rank change, or did the lowest rate move?"}
    Q1 -- No --> X1["No message"]
    Q1 -- Yes --> Q2{"Already messaged about this product inside the cooldown?"}
    Q2 -- Yes --> X1
    Q2 -- No --> M1["Message: what changed, your rate, your rank, the lowest rate"]
    E --> B["Each buyer who asked for the product in the last 24 hours"]
    B --> Q3{"A lower rate, a new listing, or stock coming back?"}
    Q3 -- No --> X2["No message"]
    Q3 -- Yes --> Q4{"Is this listing now their cheapest, freight counted?"}
    Q4 -- No --> X2
    Q4 -- Yes --> M2["Message: the rate, the seller, the stock, how to order"]
    E --> G["Gramik live: always shown, no rule"]
```

**The seller rule, in code terms** (`app/services/alerts.py`):

```
before = sellers with stock, and their rates      # taken just before the write
... the listing is changed and the event written ...
after  = sellers with stock, and their rates

for each seller S in `after`, except the one who made the change:
    only if S is in the same district or within 50 km
    rank_before = 1 + how many sellers were cheaper than S in `before`
    rank_after  = 1 + how many sellers are cheaper than S in `after`
    if rank_before == rank_after and lowest(before) == lowest(after):
        skip                                       # nothing changed for S
    send: "<district> <product>: <who> ne rate ₹old → ₹new kiya.
           Aapka rate ₹X. Ab aap N sellers me #rank par ho. Sabse kam rate ab ₹Y."
```

Worked example with Imran ₹1330, Ramesh ₹1350, Anita ₹1360:

| Change | Ranks | Lowest rate | Messages |
| --- | --- | --- | --- |
| Anita ₹1360 → ₹1355 | nobody moves | still ₹1330 | none (the feed still shows it) |
| Anita ₹1360 → ₹1320 | Anita 1st, Imran 2nd, Ramesh 3rd | ₹1330 → ₹1320 | Imran, Ramesh |
| Imran sells his last bag | everyone below moves up | ₹1330 → ₹1350 | Ramesh, Anita |
| Ramesh sells 20 of 200 bags | nobody moves | same | none |

**The buyer rule:**

```
only for: a new listing, a lower rate, or stock that came back    # a rise is not news
for each buyer who asked for this product in the last 24 hours and has not bought it:
    best = the cheapest offer for this buyer, rate + freight from the buyer's district
    if best is the listing that just changed:
        send: "Rate kam hua: DAP ab ₹1300/bag, Anita Sharma, Lucknow. Stock 60 bag.
               Lena ho to likho: DAP 20 bag chahiye"
```

24 hours is also WhatsApp's free-reply window, so these messages cost nothing. A buyer who
asked for something nobody sells stays on the list, and is told when the first seller lists
it. A buyer who buys is taken off.

**Limits on volume:** one message per person per change, and a cooldown per person per
product (`ALERT_COOLDOWN_SECONDS`; off in the demo so each change can be seen).

## 5. The logic: keeping it correct while rates move

| Risk | What happens | Guard | In the prototype |
| --- | --- | --- | --- |
| A buyer says `haan` to an old rate | The total he agreed to is no longer true | `Haan` re-checks every rate in the offer. If one moved, no stock is cut and he gets "Imran Ali ne DAP ka rate badla: ₹1330/bag → ₹1400/bag. Ab ka offer yeh hai." | Built, tested |
| Two buyers confirm the last bags together | Stock would go below zero | The stock check and the cut are one transaction; the second buyer gets "Stock badal gaya" | Built, tested |
| A change without its event | A screen or an alert misses it | The listing and the event are written in the same transaction | Built |
| A seller's rate from last week still on the board | Buyers are offered stale rates | Listings expire after 7 days, and the expiry is an event | Built |
| The same alert sent twice after a retry | A seller is spammed | A send is keyed by (event, receiver) | Not needed yet: the alert is written in the same transaction as the change. Needed once a separate worker sends to WhatsApp |
| An old rate drawn over a newer one | The screen shows a wrong rate | Events have increasing ids and are applied in order | Not needed yet: the screen re-reads the database. Needed once changes are pushed |

## 6. How I would build it, in order

Each step works on its own and the next one does not undo it.

| Step | What | State |
| --- | --- | --- |
| 1 | **Event log.** `listing_events`, written by the same functions that change a listing | Built |
| 2 | **Alert rules** as plain functions of (event, market before, market after), with tests for every row of the table above | Built |
| 3 | **Buyer interest.** Record who asked for what; drop it on a deal | Built |
| 4 | **Rate re-check at `Haan`** | Built |
| 5 | **Gramik live screen**, reading only the tables above | Built, by polling every 2 seconds |
| 6 | **Postgres** in place of SQLite, with a row lock on the listings in a deal | Next |
| 7 | **WhatsApp Cloud API**: a webhook in, a queue, and a worker that sends the alerts from the events table | Next |
| 8 | **Push to the screen** over a WebSocket, fed by the same worker | Next |
| 9 | **Volume control**: turn the cooldown on, send held-back changes as one summary, let a seller mute alerts | Later |
| 10 | **Brand** on every product, so a seller is ranked against the same brand | Later |

## 7. Production shape

```mermaid
flowchart LR
    WA["WhatsApp Cloud API"] -->|webhook| API["API service"]
    API --> Q["Queue"]
    Q --> W["Chat worker: read, check, confirm"]
    W -->|one transaction| PG[("Postgres: listings and listing_events")]
    PG --> N["Notifier: reads new events in order, applies the alert rules"]
    N --> OUT["WhatsApp messages to sellers and buyers"]
    N --> R["Redis pub/sub"]
    R --> WS["WebSocket"]
    WS --> D["Gramik live screen"]
```

- **Webhook, then queue.** WhatsApp retries if the reply is slow, and the LLM takes a second
  or more. The API stores the message and answers at once; a worker does the reading.
  WhatsApp can deliver a message twice, so each message id is processed once.
- **The events table is the outbox.** The notifier remembers the last event id it handled.
  If it crashes it resumes from there, so no change is lost and none is sent twice.
- **WhatsApp's 24-hour rule.** Inside 24 hours of the person's last message the alert is free
  text. Outside it, it must be an approved template ("{{product}} {{district}}: lowest rate
  is now {{rate}}. Yours is {{mine}}."), which is paid. This is why the rules in section 4
  are narrow.
- **The screen is pushed, not polled.** The notifier publishes each event; the screen holds
  one WebSocket and redraws the rows that event touches.
- **Size.** About 250 retailers with a few changes each a day is a few thousand events a
  day. One Postgres and one worker carry that easily. Push matters for the delay a trader
  feels, not for load.

## 8. The Gramik live screen

| Part | What it answers |
| --- | --- |
| Six figures | How big is the market now: sellers, listings, sold out, rate changes in the last hour, deals in 24 hours, buyers waiting |
| Who sells at what | For one product: every seller ranked by rate, how far each is above the lowest, stock, last change. The gap between lowest and highest is stated, without flagged rates |
| Rate per seller | The same product over time. A step is a rate change |
| Live feed | Every change, newest first, and who was messaged about it |
| All products | One row per product per district: sellers, lowest, middle, highest, stock |
| Buyers waiting | Who asked and has not bought. "no seller" is demand Gramik could source |

## 9. NPL only

Every product on the board is NPL. Gramik's own PL products have one seller and one price
list, which is not a market, so they are not here. Within NPL the brand matters: IFFCO DAP
and another maker's DAP are different goods. Brand is step 10 above.

## 10. What the prototype does and does not do

It does steps 1 to 5: the event log, both alert rules, buyer interest, the re-check at
`Haan`, and the live screen. It was checked with 20 tests and by hand in two browser windows.

- The screens re-read the database every 2 seconds. Nothing is pushed.
- An alert is a row in the receiver's chat in the app, standing in for a WhatsApp message.
- Alerts held back by the cooldown are dropped, not sent later as one summary.
- An expiry is logged when the board is next read, not at the exact minute.
- Sellers are ranked by rate alone. Buyers are matched on rate plus freight, so a seller's
  rank is a fair guide, not the exact order every buyer sees.

## 11. See it

Run the app and open it in two browser windows side by side.

1. Window 1: **Gramik live**.
2. Window 2: **Sunil, buying in Lucknow**, send `DAP ka rate kya hai`.
3. Window 2: **Anita, selling in Lucknow**, send `DAP ka rate 1300 kar do`, then `haan`.
4. Window 1 changes without a click: Anita moves to the top, the feed shows
   "Rate ₹1360 → ₹1300/bag (↓ ₹60)" and who was messaged, the chart steps down.
5. Window 2: open **Imran**, **Ramesh** or **Sunil**. Each has a message marked with a bell.
