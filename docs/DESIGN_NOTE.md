# Gramik design note

## From a vendor's message to a confirmed deal

```
Vendor: "DAP 1350 me 200 bag hai, Barabanki"
  1 READ     LLM -> new_listing, DAP, ₹1350/bag, 200 bag, Barabanki   (no key or error: rule parser)
  2 CHECK    every number must appear in the text; units and catalogue checked in code
  3 CONFIRM  "DAP 50kg, ₹1350, 200 bag, Barabanki. Sahi hai? Haan / Nahi"  (+ cluster median, price flag)
     Haan -> one listing per vendor per product, expires in 7 days
Buyer: "DAP 250 bag chahiye"
  READ + CHECK, then MATCH: landed cost = price + freight; best 3; split if nobody has 250
  "Haan = Imran 80 + Ramesh 170, kul ₹3,35,900. Ya 1 / 2 / 3."
     Haan -> stock cut for every leg in one transaction; buyer gets names and phones;
             each vendor gets "Naya order: buyer, qty, value, stock left"
```

The model only proposes. `Haan` is the only thing that writes.

## WhatsApp versus the backend

WhatsApp is the inbox: it identifies the phone number and delivers short replies. The backend owns everything that must stay correct: catalogue, clusters, listings, expiry, price flags, matching, stock, and the message log.

## 24-hour window and templates

Within 24 hours of the user's last message the bot sends free text (read-backs, options, deal confirmations). After that, only approved templates, kept to three: "listing expired, send a new rate", "a buyer confirmed N bags", "your rate is far from the cluster, still right?". A template reopens the window.

## Fake rates

Nothing is listed without `Haan`. One live row per vendor per product, so nobody can stack prices. A rate more than 25% from the median of at least two peers in the cluster (every cluster, when it has fewer) is flagged, not hidden: a high price loses on price by itself, and Gramik should not pick winners. The phone number ties every listing to an account.

## Should the buyer see the vendor before confirming?

The name and district, yes: retailers buy from people they know, and another district is a different offer. The phone number, no. It is shared only after both sides confirm, so the board cannot be scraped for numbers.

## One field to add

Payment terms: cash, or credit in days. A lower rate on 30-day credit is not the same rupee as cash.

## Three numbers to track

1. **Read-back acceptance:** share of drafts confirmed with `Haan` without an edit.
2. **Board freshness:** share of listings updated within 7 days. Expired rows still shown should stay at zero.
3. **Fill rate:** share of requested quantity actually allocated, and hours from first message to `Haan`.

## LLM or rules, and the cost

LLM first, because messy language is the hard part. On 40 blind messages scored once, the rules got 57% fully right and the LLM 88%, with every product right. Rules break on wordings nobody wrote a rule for ("2 hz bori"). If there is no key or the call fails, the rule parser answers instead. A message is about 1,600 input tokens (instructions plus the last 5 turns) and 150 output. On `gpt-4o-mini` that is about $0.33 per 1,000 messages. The demo uses Groq's free `gpt-oss-120b`: about 100 messages a day and 4 a minute.

## Price suggestion

The read-back shows the median rate of the other sellers in the vendor's unit: from the cluster when it has two other live prices for the product, otherwise from every cluster. The vendor's own old rate is left out. It is a suggestion; the vendor can still confirm their own rate.

## Live rates and stock

Added after the interview: every change is logged, rival sellers and waiting buyers are messaged, and Gramik has a live screen. See `docs/REALTIME.md`.
