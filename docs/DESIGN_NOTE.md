# Gramik design note

## Vendor message to a confirmed deal

A vendor types a normal message. A reader turns it into an intent and the five listing fields: who, where, product, price, stock. The reader is an LLM when `GRAMIK_LLM_API_KEY` is set, and the rule parser otherwise. Irrelevant chat stops there. Who and where come from the WhatsApp profile when the text does not say them. The bot reads the result back, including any bag-size assumption and a cluster median if two other listings exist, and asks `Haan / Nahi`. Only `Haan` writes the listing. A buyer message is handled the same way: the bot shows the best three offers and a split if one vendor is short, and stock moves only after `Haan`. The agreed ₹/kg is copied onto the allocation, so a later price edit does not rewrite the deal. Every inbound text and bot reply is stored.

## WhatsApp versus the backend

WhatsApp is the inbox and the speaker. It identifies the phone number, delivers the short reply, and later delivers a template if the 24-hour window has closed. The backend owns the catalogue, clusters, the one current listing per vendor per product, expiry, price flags, matching, and stock. The model that reads Hindi and Hinglish may propose a structure. It never inserts a row. A service validates the proposal and commits inside a transaction.

## 24-hour window and templates

Inside 24 hours of the user's last message, the bot can send free-form text: the read-back, the three options, the deal confirmation. After 24 hours, WhatsApp only allows a pre-approved template. Keep templates for three events: "your listing expired, reply with a new rate", "a buyer confirmed N bags, open the chat to respond", and "your rate is far from the cluster, reply if it is still right". The template opens the window. The actual negotiation continues as normal messages.

## Fake rates

Publishing requires an explicit `Haan`, so a garbled parse is not silently listed. Each vendor has one live row per product, so they cannot stack five prices. A rate more than 25% from the cluster median, when at least two peers exist, is flagged on the board and in the reply. It is not deleted and it is not hidden from matching: a high price loses on price by itself, and Gramik should not quietly pick winners. Phone identity ties the listing to an account. A new account with no history can still post; the flag and the read-back are what a retailer sees.

## Should the buyer see the vendor before confirming?

Yes, the name and the district. The retailer is choosing a person they may already buy from, and a cheap rate in another district is not the same offer. No, the phone number. That is shared only after both sides have a confirmed quantity, which cuts harvesting of numbers from the public board.

## One field to add

Payment terms: cash on delivery, or credit in days. In this trade a lower rate on 30-day credit is not cheaper than cash. The board should show it beside the price, and matching should not treat the two as the same rupee.

## Three numbers

1. **Read-back acceptance.** Share of listing drafts confirmed with `Haan` without an edit. If this is low, the parser is misunderstanding people.
2. **Board freshness.** Share of active listings updated or removed within 7 days, and the count of expired rows still shown. The second number should stay at zero.
3. **Fill rate.** Share of confirmed buyer quantity that was actually allocated, including splits, and the median hours from first buyer message to `Haan`. This is whether the bot is closing trade, not just chatting.

## Price suggestion

When a vendor names a rate and the cluster already has two other live prices for that product, the read-back includes the median in the vendor's unit. It is a suggestion, not a correction. The vendor can still confirm a different number, and the flag will show if it is far off.
