# High-level design: live rates and stock for NPL trade

| | |
| --- | --- |
| System | Gramik trading bot: live rate board, alerts and the Gramik live screen |
| Scope | NPL products traded between retailers (B2R / B2B) on WhatsApp |
| Status | Steps 1–5 of the build order are built in this repository; the rest is designed here |
| Related | [`LLD.md`](LLD.md) (tables, functions, algorithms), [`REALTIME.md`](REALTIME.md) (short version), [`DESIGN_NOTE.md`](DESIGN_NOTE.md) (the chat bot itself) |

Where this document says **prototype** it means what runs in this repository today. Where it
says **production** it means the target design, which is not built.

## 1. Problem

Gramik sells NPL products: brands it distributes but does not make, so it does not set their
price. Retailers A, B and C hold the same product ₹50–70 a bag apart, and each changes its
rate and stock through the day by sending a WhatsApp message.

Today a change by A is seen by nobody until someone asks. The system must make one change
visible, within seconds, to three groups:

1. **Other sellers** (B, C), so they can respond to the market.
2. **Buyers** who want that product, so they buy at the better rate.
3. **Gramik**, which must see every rate and every stock figure as it changes.

## 2. Goals and non-goals

**Goals**

- G1. A confirmed change reaches the Gramik screen in under 2 seconds.
- G2. A confirmed change reaches the sellers and buyers it matters to as a WhatsApp message
  in under 10 seconds.
- G3. No change is lost, and no person is messaged twice for the same change.
- G4. A person is messaged only when the change changes something for them.
- G5. A buyer never pays a rate different from the one confirmed.
- G6. Gramik can replay how any rate reached its present value.

**Non-goals**

- PL products. They have one seller and one price list, so there is no market to show.
- Payments, credit, delivery tracking and invoicing.
- Setting or capping prices. Gramik observes NPL rates; it does not control them.
- A mobile app for traders. The trader's only interface is WhatsApp.

## 3. Users

| Actor | Interface | What they do | What they must see |
| --- | --- | --- | --- |
| Seller (retailer or distributor) | WhatsApp | Lists stock, changes rate or stock, removes a listing | Rival moves that change their own position |
| Buyer (retailer) | WhatsApp | Asks a rate, asks to buy, confirms a deal | A better rate or new stock for what they asked |
| Gramik operations | Web screen | Watches the market | Every rate, stock figure, change, deal and unmet demand |

## 4. Requirements

### 4.1 Functional

| # | Requirement |
| --- | --- |
| F1 | Every change to a listing (new, rate, stock, sale, removal, expiry) is recorded with its before and after values |
| F2 | A seller is told when a rival's change moves the seller's rank or the lowest rate |
| F3 | A buyer who asked for a product in the last 24 hours is told when it becomes cheaper for them or comes into stock |
| F4 | The Gramik screen shows, per product: each seller's rate, stock, rank and gap to the lowest; the rate over time; a feed of every change with who was messaged |
| F5 | The Gramik screen shows buyers who asked and have not bought, including demand no seller serves |
| F6 | A `Haan` is honoured only at the rate that was shown; if the rate moved, the buyer gets a fresh offer |
| F7 | Rates quoted in different units (per kg, per bag, per quintal) are compared in one unit |

### 4.2 Non-functional

| Area | Target | How |
| --- | --- | --- |
| Freshness (screen) | under 2 s | Prototype: 2 s polling. Production: WebSocket push |
| Freshness (WhatsApp) | under 10 s, most under 3 s | Notifier worker reads events as they commit |
| Durability | No confirmed change lost | The event is written in the same transaction as the change |
| Delivery | At least once to WhatsApp, made effectively once by an idempotency key | Key = (event id, receiver) |
| Ordering | Per listing, in commit order | Events carry an increasing id |
| Message volume | A seller gets a message only when their position changes | Rule in section 8, plus a cooldown |
| Availability | The bot answers even when the LLM is down | Rule parser fallback (already built) |
| Money and stock | Exact | `Decimal`, stock in kg, rates in ₹/kg |
| Auditability | Every inbound message and every change kept | `messages` and `listing_events` are append-only in effect |

### 4.3 Scale used for sizing

These figures are assumptions for sizing, not data from Gramik.

| Quantity | Assumed |
| --- | --- |
| Retailers on the bot | 1,000 |
| Products per seller | 5 |
| Changes per listing per day | 2 |
| Events per day | about 10,000 (roughly 1 every 3 seconds in trading hours) |
| Alerts per event | 0 to 10; most events move nobody and send none |
| Inbound WhatsApp messages per day | about 30,000 |

One Postgres instance and one worker of each kind carry this with a wide margin. The design
choices below are about correctness and delay, not throughput.

## 5. Context

```mermaid
flowchart LR
    S["Sellers"] -->|"rate, stock, remove"| WA["WhatsApp"]
    B["Buyers"] -->|"rate question, order, haan"| WA
    WA <-->|"messages"| SYS["Gramik trading bot"]
    SYS -->|"reads a message"| LLM["LLM API"]
    SYS -->|"live screen"| OPS["Gramik operations"]
    SYS -->|"alerts"| WA
```

## 6. Architecture

### 6.1 The one idea

**A change is an event, written once, in the same transaction as the change. Everything else
reads events.** The alerts, the screen, the board's "↓ ₹60 · 20 s ago" and the rate chart are
four readers of one table. A fifth reader (a daily price report, say) needs no change upstream.

### 6.2 Prototype (what runs today)

```mermaid
flowchart TB
    UI["Streamlit app: chat, rate board, deals, Gramik live"]
    subgraph APP["One Python process"]
        CHAT["Chat handler: read, check, confirm"]
        INV["Inventory: the only writer"]
        ALERT["Alert rules"]
        LIVE["Read models for the screens"]
    end
    DB[("SQLite: listings, listing_events, interests, messages, orders")]
    LLM["Groq LLM API"]
    UI -->|"a chat message"| CHAT
    CHAT -->|"message text"| LLM
    CHAT --> INV
    INV -->|"listing + event, one transaction"| DB
    CHAT --> ALERT
    ALERT -->|"alert rows in the receiver's chat"| DB
    UI -->|"every 2 seconds"| LIVE
    LIVE --> DB
```

- One process, one database file. An alert is a row in the receiver's chat, standing in for a
  WhatsApp message.
- The screens re-read the database every 2 seconds. With one database this can never show a
  value the database does not hold.

### 6.3 Production (target)

Two halves, joined only by the database. The write side turns a WhatsApp message into a
committed change and its event. The read side turns committed events into alerts and screen
updates.

**Write side: a message becomes a change**

```mermaid
flowchart LR
    WA["WhatsApp Cloud API"] -->|"webhook"| HOOK["Webhook service"]
    HOOK --> Q["Inbound queue"]
    Q --> CW["Chat workers: read, check, confirm"]
    CW -->|"message text"| LLM["LLM API"]
    CW -->|"listing + event, one transaction"| PG[("Postgres")]
    CW -->|"the reply"| WA
```

**Read side: an event becomes alerts and a screen update**

```mermaid
flowchart LR
    PG[("Postgres")] -->|"new events, in id order"| NOTE["Notifier: applies the alert rules"]
    NOTE -->|"alert jobs"| SEND["Sender"]
    SEND -->|"free text or template"| WA["WhatsApp Cloud API"]
    NOTE -->|"publish event"| RD[("Redis pub/sub")]
    RD --> PUSH["WebSocket gateway"]
    PUSH -->|"push"| DASH["Gramik live screen"]
    DASH -->|"first load, filters"| API["Dashboard API"]
    API --> PG
```

### 6.4 Components

| Component | Responsibility | State it owns | Prototype |
| --- | --- | --- | --- |
| Webhook service | Verify the WhatsApp signature, store the raw message, answer 200 at once, enqueue | None | Streamlit chat input stands in |
| Inbound queue | Absorb bursts; one message per sender at a time | Messages in flight | Not needed: one process |
| Chat worker | LLM reads, code checks every number, the person confirms, then it calls Inventory | None (stateless) | `app/services/chat.py`, `app/intelligence` |
| Inventory | The only code that changes a listing or stock. Writes the event with the change | `listings`, `orders`, `listing_events` | `app/services/inventory.py` |
| Notifier | For each new event: decide who it changes something for, create alert jobs, publish the event to the screen | Its cursor (last event id handled) | `app/services/alerts.py`, called in-process |
| Sender | Send one alert to WhatsApp: free text inside 24 hours, a template outside. Retry with backoff | Delivery status per (event, receiver) | A `messages` row in the receiver's chat |
| Dashboard API | Read models: ladder, feed, overview, numbers, waiting buyers | None | `app/services/live.py` |
| WebSocket gateway | Hold the screen's connection and forward published events | Connections | 2 s polling |
| Postgres | Source of truth | Everything | SQLite |
| Redis | Pub/sub between Notifier and gateway; cooldown counters | Nothing durable | Not used |

## 7. Main flows

### 7.1 A seller changes a rate

```mermaid
sequenceDiagram
    autonumber
    participant A as Seller A
    participant W as Chat worker
    participant I as Inventory
    participant DB as Database
    participant N as Notifier
    participant R as Sellers B, C and waiting buyers
    participant G as Gramik screen
    A->>W: DAP ka rate 1300 kar do
    W->>A: DAP, 50 kg, 1300 per bag, Lucknow. Sahi hai?
    A->>W: haan
    W->>I: save_listing
    I->>DB: update listing and insert event, one transaction
    DB-->>N: event 42 is committed
    N->>DB: market before and after, buyers who asked
    N->>R: alert to each person the change matters to
    N->>DB: record who was messaged on event 42
    N->>G: publish event 42
    G->>G: redraw the ladder, feed and chart
```

### 7.2 A buyer asks, a rate moves, the buyer confirms

```mermaid
sequenceDiagram
    autonumber
    participant B as Buyer
    participant W as Chat worker
    participant DB as Database
    participant S as Seller
    B->>W: DAP 20 bag chahiye
    W->>DB: remember the interest (buyer, DAP, district, 20 bag)
    W->>B: Offer: Imran 1330 per bag. Haan?
    S->>W: DAP ka rate 1400 kar do, haan
    W->>DB: listing 1400, event written
    B->>W: haan
    W->>DB: compare each offered rate with the listing now
    W->>B: Imran ne rate badla 1330 to 1400. Ab ka offer yeh hai
    B->>W: haan
    W->>DB: order, allocations, stock cut, sold event, one transaction
    W->>DB: forget the interest
    W->>B: Deal confirmed, seller's phone number
    W->>S: Sunil ne 20 bag liya, bacha stock 60 bag
```

### 7.3 Gramik watches

1. The screen opens and loads the read models over HTTP: ladder, feed, overview, numbers,
   waiting buyers.
2. It opens one WebSocket and remembers the last event id it has drawn.
3. For each pushed event it re-reads only the product that event belongs to.
4. On reconnect it asks for events after its last id, so a dropped connection loses nothing.

In the prototype steps 2–4 are a 2-second timer that re-reads everything.

## 8. The alert rule (summary)

Full pseudo-code and worked cases are in [`LLD.md`](LLD.md), section 6.

| Receiver | Candidates | Sent only if |
| --- | --- | --- |
| Seller | Sellers of the same product with stock, in the changer's district or within 50 km | Their rank changed, or the lowest rate moved |
| Buyer | Buyers who asked for the product or its rate in the last 24 hours and have not bought | The change is a lower rate, a new listing or a restock, and that listing is now their cheapest with freight from their own district |
| Gramik | — | Always: the feed has no filter |

Volume limits: one message per person per change, and a cooldown per person per product.

**Why narrow.** With three sellers ₹50 apart, each ₹10 trim would otherwise message the
other two. Outside WhatsApp's 24-hour window a business message must be an approved template,
which is charged per message. A seller who is still third and still ₹30 above the lowest has
nothing to act on.

## 9. Data model (overview)

```mermaid
erDiagram
    CLUSTER ||--o{ VENDOR : "sells from"
    VENDOR ||--o{ LISTING : "offers"
    PRODUCT ||--o{ LISTING : "is offered as"
    LISTING ||--o{ LISTING_EVENT : "changes"
    PRODUCT ||--o{ INTEREST : "is wanted in"
    PRODUCT ||--o{ ORDER : "is bought in"
    ORDER ||--o{ ORDER_ALLOCATION : "is filled by"
    LISTING ||--o{ ORDER_ALLOCATION : "fills"
    ORDER ||--o{ LISTING_EVENT : "causes sold"
    LISTING {
        int id
        decimal normalized_price_per_kg
        decimal quantity_available_kg
        string status
        datetime expires_at
    }
    LISTING_EVENT {
        int id
        string kind
        decimal old_price_per_kg
        decimal new_price_per_kg
        decimal old_quantity_kg
        decimal new_quantity_kg
        json notified
        datetime created_at
    }
    INTEREST {
        string buyer_phone
        string district
        decimal quantity_kg
        datetime asked_at
    }
```

- `listings` is the present: one row per seller per product, rewritten on change.
- `listing_events` is the history: one row per change, never edited.
- `interests` is demand: one row per buyer per product, refreshed when they ask again,
  deleted when they buy.

## 10. Design decisions

| # | Decision | Alternatives considered | Why this one |
| --- | --- | --- | --- |
| D1 | Record changes as rows in an events table | Diff the listings table on a timer; database triggers | A diff cannot tell a sale from a seller's edit, and misses two changes inside one interval. Triggers hide logic in the database. An explicit event says what happened and why |
| D2 | Write the event in the same transaction as the change (outbox) | Write to the database, then publish to a queue | Two writes can half-fail: a change with no message, or a message for a change that rolled back. One transaction cannot |
| D3 | Alert on rank or lowest-rate change, not on every change | Broadcast every change; let sellers subscribe to thresholds | Broadcast floods and costs money. Thresholds need set-up a trader will not do on WhatsApp. Rank is the thing a seller acts on |
| D4 | Buyer interest is implied by asking | An explicit "alert me" command | A trader who asked the rate has already said what he wants. 24 hours matches WhatsApp's free-reply window |
| D5 | Rank sellers by rate; match buyers by rate plus freight | One ranking for both | A seller's rank must be one number he can check. A buyer's best offer depends on where he is |
| D6 | Push to the screen with WebSocket | Polling; server-sent events | Polling is what the prototype does and is acceptable at this size. Push removes the delay and the load. SSE would also do; WebSocket is chosen because the screen will later send filters back |
| D7 | Re-check the rate at `Haan` and re-offer | Lock the rate when the offer is shown; honour the old rate | A lock lets a buyer hold stock he may never take. Honouring an old rate makes the seller sell at a price he withdrew |
| D8 | Postgres as the only store of truth | Kafka as the log; an event store | At about 10,000 events a day a table is the log. One system to run, back up and query |
| D9 | The LLM only reads a message; it never decides an alert or writes data | LLM-written alerts | Alerts are money-adjacent and must be exact and repeatable. They are filled-in templates |
| D10 | Store ₹/kg and kg; show the product's standard bag | Store what the seller typed | Sellers quote per kg, per bag and per quintal. Ranking needs one unit; the screen needs the trade's unit |

## 11. Consistency and failure handling

| Failure | Effect without a guard | Guard |
| --- | --- | --- |
| Worker crashes after the change commits, before alerts are sent | Alerts lost | The Notifier works from the events table with a stored cursor and resumes from it |
| Notifier crashes after sending, before saving its cursor | Alerts sent twice | Sender dedupes on (event id, receiver) |
| WhatsApp delivers the same inbound message twice | A listing saved twice, a deal made twice | Inbound message id is unique; the second is dropped |
| Two `haan`s for one offer | Stock cut twice | The open offer is claimed with one conditional update; only one wins (built) |
| Two buyers take the last bags at once | Negative stock | Stock check and cut in one transaction with row locks; the loser gets "Stock badal gaya" (built on SQLite; row locks on Postgres) |
| A rate changes between the offer and `haan` | Buyer pays a rate he did not see, or the seller sells at a withdrawn rate | Rate re-check, then a fresh offer (built) |
| LLM is down or rate-limited | Bot stops answering | One retry, then the rule parser (built) |
| WhatsApp send fails | A person is not told | Retry with backoff; after the last try mark the delivery failed and show it on the Gramik feed |
| Screen loses its connection | Shows stale rates | Reconnect with the last event id; show "reconnecting" and the age of the data |
| Events arrive out of order at the screen | An old rate drawn over a new one | Apply an event only if its id is higher than the last one applied for that listing |

## 12. Security and privacy

- **Phone numbers.** A buyer sees a seller's name and district before confirming, and the
  phone number only after `Haan` (built). Alerts to sellers name the rival and the rate, which
  are already public on the board; they never carry a phone number.
- **Webhook.** Verify the `X-Hub-Signature-256` header on every inbound call; reject the rest.
- **Gramik screen.** Internal only: single sign-on, and a read-only role. It shows every
  trader's rates and phone-linked activity.
- **LLM.** The model receives the message text and the last five turns of that chat. It has no
  database access and cannot write. Secrets come from the environment, never the repository.
- **Opt-in and opt-out.** WhatsApp requires a person's opt-in before a business messages
  them first. A trader must also be able to stop alerts ("alert band karo"). Not built.

## 13. Observability

| Signal | Why |
| --- | --- |
| Seconds from event commit to alert sent (p50, p95) | Goal G2 |
| Seconds from event commit to screen (p95) | Goal G1 |
| Notifier lag: newest event id minus cursor | The first sign the pipeline is stuck |
| Alerts per event, and share of events with zero alerts | Whether the rule is too loud or too quiet |
| Alerts per trader per day | Spam check; drives the cooldown setting |
| Template (paid) messages per day | Cost |
| LLM fallback rate | Reader health |
| Re-offers after a rate moved, per 100 confirmations | How volatile the market is |

## 14. Rollout

| Phase | Delivers | State |
| --- | --- | --- |
| 1 | Event log, alert rules, buyer interest, rate re-check, live screen by polling | Built |
| 2 | Postgres with row locks; migrations | Next |
| 3 | WhatsApp Cloud API: webhook, queue, chat workers, sender with templates | Next |
| 4 | Notifier as its own worker with a cursor; delivery table | Next |
| 5 | WebSocket push to the screen; reconnect by event id | Next |
| 6 | Cooldown on, with held-back changes sent as one summary; opt-out | Later |
| 7 | Brand on products; rank within a brand | Later |
| 8 | Screen access control, metrics and alarms | Before any real traffic |

Each phase is useful alone, and none undoes the one before it.

## 15. Risks and open questions

| # | Item | Note |
| --- | --- | --- |
| R1 | Alerts could start a price war between sellers | The rule tells a seller his rank, not a rate to match. Watch alerts per trader and re-offers per confirmation |
| R2 | A seller could post a low rate to pull buyers, then raise it | The re-check stops a sale at a withdrawn rate. Gramik sees the pattern in the feed: a drop, alerts, then a rise |
| R3 | Template approval and cost on WhatsApp | Needs Gramik's WhatsApp Business account; templates must be approved before phase 3 |
| Q1 | Should sellers see rivals by name? | Today yes, because the board already names them. A setting could show "a seller in Lucknow" instead |
| Q2 | Is 50 km the right radius for "rival"? | A setting (`ALERT_RADIUS_KM`). Should be checked against real deal distances |
| Q3 | Does brand split the market? | If IFFCO DAP and another DAP do not substitute, rank must be per brand (phase 7) |
