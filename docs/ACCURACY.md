# Extraction accuracy

Four labelled sets. Read the **blind3** rows as the real expectation for new messages.

- **dev** (`data/messages.json`): written while the rule parser was built. 100% here means the rules fit these messages, nothing more.
- **holdout** (`data/messages_holdout.json`): 40 messages written by a separate agent that never saw the code. Its first score was blind, but later prompt fixes were made after reading its misses, so later scores on it are optimistic.
- **blind2** (`data/messages_blind2.json`): 40 messages by another fresh agent that saw neither code nor prompt. Its first run was blind; later fixes were made from its misses.
- **blind3** (`data/messages_blind3.json`): 40 messages by a third fresh agent, written after those fixes. Scored once, with no changes made for it.

A field is correct when it matches the label exactly; an empty label must stay empty.
Price and stock include the unit, and stock includes the bag size when one is written.
Sender name is usually not in the text; the WhatsApp profile supplies it.

| Reader | Set | Messages | Fully correct | Intent | Location | Name | Product | Price | Stock |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rules | dev | 61 | **100%** | 100% | 100% | 100% | 100% | 100% | 100% |
| rules, after fixes (first run: 60%) | holdout | 40 | **62%** | 78% | 100% | 98% | 100% | 89% | 89% |
| rules, after fixes made from its misses (first run: 48%) | blind2 | 40 | **62%** | 85% | 100% | 90% | 98% | 84% | 77% |
| **rules, first and only run** | **blind3** | 40 | **57%** | 85% | 98% | 92% | 100% | 81% | 81% |
| llm (openai/gpt-oss-120b), prompt tuned on its misses | holdout | 40 | **82%** | 95% | 95% | 98% | 100% | 100% | 95% |
| llm (openai/gpt-oss-120b), first blind run | blind2 | 40 | **70%** | 95% | 90% | 100% | 100% | 95% | 84% |
| llm (openai/gpt-oss-120b), after fixes made from its misses | blind2 | 40 | **95%** | 100% | 100% | 100% | 100% | 98% | 95% |
| **llm (openai/gpt-oss-120b), first and only run** | **blind3** | 40 | **88%** | 98% | 100% | 98% | 100% | 93% | 100% |

**The honest number for new messages is blind3: the LLM path gets 88% fully right, the rules 57%.**
Later, one quantity for two products ("dono 20 bag", "each", "500-500") was added to the rules after a
live chat, and one blind3 message (c27) uses it, so the evaluate command now prints 60% for rules on
blind3. 57% is the blind number.
blind3 was written by a fresh agent after every fix, and scored once with nothing changed for it.
Every other number after a set's first run was measured after changes made from its misses, so it
is optimistic. The holdout's 82% was also measured with a prompt that quoted two holdout
messages; that has been removed.

## How the numbers moved

| Run | Set | Fully correct | Intent | Price | Stock |
| --- | --- | ---: | ---: | ---: | ---: |
| Rules, first blind run | holdout | 60% | 78% | 89% | 84% |
| LLM `gpt-oss-20b`, first prompt, first blind run | holdout | 38% | 78% | 45% | 59% |
| LLM `gpt-oss-20b`, prompt + checks against the text | holdout* | 60% | 72% | 80% | 73% |
| LLM `gpt-oss-120b`, + product aliases | holdout* | 80% | 92% | 100% | 95% |
| LLM `gpt-oss-120b`, full prompt (flow, intents, picks, deal questions) | holdout* | 82% | 95% | 100% | 95% |
| **Rules, first blind run** | **blind2** | **48%** | 85% | 84% | 68% |
| **LLM `gpt-oss-120b`, frozen prompt, first blind run** | **blind2** | **70%** | 95% | 95% | 84% |
| Rules, after the fixes below | blind2* | 62% | 85% | 84% | 77% |
| LLM `gpt-oss-120b`, after the fixes below | blind2* | 95% | 100% | 98% | 95% |
| **Rules, frozen, first and only run** | **blind3** | **57%** | 85% | 81% | 81% |
| **LLM `gpt-oss-120b`, frozen, first and only run** | **blind3** | **88%** | 98% | 93% | 100% |

\* changes were made after reading that set's misses, so not blind any more.

### What the blind2 misses taught us, and the fixes

Most misses were in our code, not the model. The fixes are general, with invented examples in the
prompt and tests, not lines from any labelled set:

- **Number words** (`app/intelligence/numbers.py`): "3k", "2.5k", "dhai sau", "4 hazar", Devanagari
  digits. The model read them, but the code check deleted them as "not written". Rules and the
  check now share one normaliser.
- **Variety and grade numbers** ("HD-2967", "1121 basmati", "NPK 12:32:16", "zinc 33%") are removed
  before numbers are read, so they are never taken as a price or quantity.
- **Short district names**: "bbk", "rbl", "lkw" added; when the model leaves the district empty,
  the one the text names is used.
- **Rate changes**: when the rules see clear change words and the model says "new listing", the
  rules win. The prompt now says "kar do", "ghata do", "ab" mark a change.
- **Units**: "nag", "bora" = bag; "kunttal" = quintal.
- **Rule parser**: "200 bag 1350/bag" took 200 as the price; the 1350 per bag is now the price.

Still wrong after the fixes: a variety code next to the price ("HD-2967 ... 2400 qtl" reads 2400 as
stock), and bottles, which are not a catalogue unit.

### blind3 misses (not fixed, so the 88% stays honest)

- "saadhe chaar sau" (450): "saadhe" (+ half) is not in the number reader, so the price was dropped.
- A Devanagari rate change ("रेट अब 2300") read as a new listing; the change-word backup only
  knows Latin words.
- Two rates where the message gave no unit; the bot filled "bag" (the usual unit for MOP and urea)
  and the label says no unit. Arguably right for the bot, wrong for the label.
- A Devanagari name returned in Devanagari; the label wrote it in Latin letters.
- One prompt phrase ("ka maal khatam") also occurs in one blind3 message. The agent that wrote
  blind3 never saw the prompt; it is a common phrase.

## Misses: rules on holdout

- h01 intent: got 'price_check' expected 'new_listing' :: DAP avl 200bag lko me, rate 1350/- per bag. IFFCO ka maal h
- h01 price: got 'None None' expected '1350 bag' :: DAP avl 200bag lko me, rate 1350/- per bag. IFFCO ka maal h
- h01 stock: got 'None None pack=None' expected '200 bag pack=None' :: DAP avl 200bag lko me, rate 1350/- per bag. IFFCO ka maal h
- h02 intent: got 'price_check' expected 'new_listing' :: यूरिया 500 बोरी उपलब्ध है, रेट ₹266 प्रति बोरी, बाराबंकी
- h02 price: got '266 None' expected '266 bag' :: यूरिया 500 बोरी उपलब्ध है, रेट ₹266 प्रति बोरी, बाराबंकी
- h09 stock: got 'None None pack=None' expected '200 None pack=None' :: Glyphosate 41% available, 200 bottle of 1 ltr, Rs 450 per bottle. Lucknow
- h10 intent: got 'price_check' expected 'new_listing' :: 2 hz bori urea avl h barabanki godown me, sarkari rate 266/bori. jaldi contact kare
- h12 stock: got '50 kg pack=None' expected '60 bag pack=50' :: Gonda se hu, potash 60 bora 1650 rs bag. 50 kg pack hai
- h13 stock: got 'None None pack=45' expected '400 bag pack=45' :: Sharma Fertilizers, Unnao. Urea 45kg bags x 400 @ ₹266/- per bag. Also SSP 100 bags @ 520/bag.
- h16 intent: got 'new_listing' expected 'update_listing' :: मेरा यूरिया अब सिर्फ 150 बोरी बचा है, बाकी बिक गया
- h16 price: got '150 None' expected 'None None' :: मेरा यूरिया अब सिर्फ 150 बोरी बचा है, बाकी बिक गया
- h18 price: got '1750 None' expected '1690 None' :: potash ka rate 1750 se 1690 kar do
- h19 intent: got 'new_listing' expected 'update_listing' :: Gehu beej ab 2300/qtl me de denge, stock same 40 qtl. raebareli
- h20 intent: got 'price_check' expected 'update_listing' :: bahraich wala zinc ka rate kam karo, 65 rs kg
- h22 intent: got 'price_check' expected 'remove_listing' :: कृपया मेरी धान बीज की लिस्टिंग हटा दें, सब बिक गया। सीतापुर
- h23 sender_name: got None expected 'Vinod' :: Pls remove my urea listing, sold out. - Vinod
- h25 intent: got 'new_listing' expected 'remove_listing' :: glyphosate band karo, ab nahi bechna
- h28 price: got '2400 quintal' expected 'None None' :: Need 20 quintal wheat seed HD 3086 near Hardoi. Budget 2400/qtl max.
- h32 intent: got 'price_check' expected 'buy' :: Looking for SSP, around 2 ton. Anyone in Barabanki?
- h32 stock: got 'None None pack=None' expected '2 ton pack=None' :: Looking for SSP, around 2 ton. Anyone in Barabanki?
- h33 stock: got 'None None pack=None' expected '50 None pack=None' :: glyphosate ki 50 bottle chahiye, gonda delivery

## Misses: rules on blind2

- b02 intent: got 'price_check' expected 'new_listing' :: Urea 45kg bags available, rate 266 per bag, qty 500 bags. Pickup from Sitapur mandi road. - Mahesh
- b02 sender_name: got None expected 'Mahesh' :: Urea 45kg bags available, rate 266 per bag, qty 500 bags. Pickup from Sitapur mandi road. - Mahesh
- b03 price: got '1700 None' expected '1700 bag' :: नमस्ते, हमारे पास पोटाश 1700 रुपये प्रति बोरी में उपलब्ध है, 80 बोरी, उन्नाव
- b05 intent: got 'price_check' expected 'new_listing' :: gehun beej HD-2967 avl h 2400 qtl, 60 kunttal maal h lko me. Suresh bol raha hu
- b05 sender_name: got None expected 'Suresh' :: gehun beej HD-2967 avl h 2400 qtl, 60 kunttal maal h lko me. Suresh bol raha hu
- b05 price: got 'None None' expected '2400 quintal' :: gehun beej HD-2967 avl h 2400 qtl, 60 kunttal maal h lko me. Suresh bol raha hu
- b05 stock: got 'None None pack=None' expected '60 quintal pack=None' :: gehun beej HD-2967 avl h 2400 qtl, 60 kunttal maal h lko me. Suresh bol raha hu
- b07 price: got '1 None' expected '450 None' :: Glyphosate 41% 1 ltr bottle 450 each, 200 bottles in stock, Sultanpur
- b07 stock: got 'None None pack=None' expected '200 None pack=None' :: Glyphosate 41% 1 ltr bottle 450 each, 200 bottles in stock, Sultanpur
- b08 intent: got 'price_check' expected 'new_listing' :: NPK 12:32:16 50kg bag 1480 me, 120 nag ready h. Sitapur
- b08 price: got 'None None' expected '1480 bag' :: NPK 12:32:16 50kg bag 1480 me, 120 nag ready h. Sitapur
- b08 stock: got 'None None pack=50' expected '120 bag pack=50' :: NPK 12:32:16 50kg bag 1480 me, 120 nag ready h. Sitapur
- b15 price: got '200 None' expected 'None None' :: urea ab sirf 200 bag bacha h, update kr do. Sitapur
- b15 stock: got 'None None pack=None' expected '200 bag pack=None' :: urea ab sirf 200 bag bacha h, update kr do. Sitapur
- b17 product: got [''] expected ['SSP'] :: मेरा एसएसपी का भाव बदल दो, अब 540 रुपये बोरी, स्टॉक 100 बोरी
- b18 sender_name: got None expected 'Vinod' :: gehu beej rate update - 2400 nahi 2350 qtl kar do, 45 qtl bacha h. - Vinod, Hardoi
- b19 price: got '480 None' expected '430 None' :: glyphosate ka rate 480 se 430 kardo bottle, maal jaldi nikalna h
- b20 stock: got 'None None pack=None' expected 'None None pack=50' :: NPK 1500/bag kar do aur DAP 1360/bag, dono 50kg wale. Raebareli wali listing
- b20 stock: got '50 kg pack=None' expected 'None None pack=50' :: NPK 1500/bag kar do aur DAP 1360/bag, dono 50kg wale. Raebareli wali listing
- b24 sender_name: got None expected 'Rakesh' :: dhan beej wala maal khatam, band kar do post. - Rakesh, Sultanpur
- b28 price: got '2300 quintal' expected 'None None' :: Need 50 quintal wheat seed urgently near Hardoi, budget 2300 per quintal
- b30 intent: got 'price_check' expected 'buy' :: potash 40 katta aur zinc 100 kilo lena h, raebareli. koi h kya
- b30 stock: got 'None None pack=None' expected '40 bag pack=None' :: potash 40 katta aur zinc 100 kilo lena h, raebareli. koi h kya
- b30 stock: got 'None None pack=None' expected '100 kg pack=None' :: potash 40 katta aur zinc 100 kilo lena h, raebareli. koi h kya
- b31 intent: got 'price_check' expected 'buy' :: glyphosate ki 50 bottle chahiye, unnao side. rate sahi lagao
- b31 stock: got 'None None pack=None' expected '50 None pack=None' :: glyphosate ki 50 bottle chahiye, unnao side. rate sahi lagao
- b33 intent: got 'price_check' expected 'buy' :: paddy seed 20 qtl lena h pusa 1509, sultanpur me koi supplier?
- b33 stock: got 'None None pack=None' expected '20 quintal pack=None' :: paddy seed 20 qtl lena h pusa 1509, sultanpur me koi supplier?

## Misses: rules on blind3

- c01 intent: got 'price_check' expected 'new_listing' :: Ram Ram bhaiyo 🙏 Sitapur mandi road pe DAP ka maal aa gaya, 50 kg wala, 1350 ka rate per bori, 180 bori stock me hai jaldi karo
- c01 price: got '180 bag' expected '1350 bag' :: Ram Ram bhaiyo 🙏 Sitapur mandi road pe DAP ka maal aa gaya, 50 kg wala, 1350 ka rate per bori, 180 bori stock me hai jaldi karo
- c01 stock: got '50 kg pack=None' expected '180 bag pack=50' :: Ram Ram bhaiyo 🙏 Sitapur mandi road pe DAP ka maal aa gaya, 50 kg wala, 1350 ka rate per bori, 180 bori stock me hai jaldi karo
- c04 sender_name: got None expected 'Suresh Yadav' :: नमस्ते, मेरा नाम सुरेश यादव है। उन्नाव में गेहूं बीज उपलब्ध है, 2400 रुपये प्रति क्विंटल, 50 क्विंटल माल है।
- c04 price: got '2400 None' expected '2400 quintal' :: नमस्ते, मेरा नाम सुरेश यादव है। उन्नाव में गेहूं बीज उपलब्ध है, 2400 रुपये प्रति क्विंटल, 50 क्विंटल माल है।
- c05 price: got '1380 bag' expected '1350 bag' :: DAP ka rate badal do, pehle 1380/bag tha ab 1350/bag kar do. barabanki wala stock
- c08 stock: got 'None None pack=None' expected '20 quintal pack=None' :: dhan ka beej chahiye 20 kuntal, koi hai kya barabanki side? 1121 variety
- c10 price: got '400 None' expected '450 None' :: glyphosate 41% available hai, saadhe chaar sau rupaye litre, 200 litre pada hai, hardoi
- c10 stock: got 'None None pack=None' expected '200 None pack=None' :: glyphosate 41% available hai, saadhe chaar sau rupaye litre, 200 litre pada hai, hardoi
- c12 price: got '90 None' expected '266 None' :: urea stock update - ab sirf 90 bag bache hai, rate wahi 266
- c15 price: got '1340 bag' expected 'None None' :: Need 100 bags DAP 50kg urgently at Raebareli, budget max 1340 per bag
- c15 stock: got '100 bag pack=None' expected '100 bag pack=50' :: Need 100 bags DAP 50kg urgently at Raebareli, budget max 1340 per bag
- c17 intent: got 'price_check' expected 'update_listing' :: zinc ka bhav kam kiya 85 se 70 rs kilo, lucknow
- c20 sender_name: got None expected 'Anil' :: Please delete my glyphosate post, no stock left. - Anil
- c22 stock: got 'None None pack=None' expected '20 bag pack=50' :: zinc 33% 80 rupay kilo, 50 kg ki 20 bori pdi h, barabanki
- c27 stock: got 'None None pack=None' expected '500 bag pack=None' :: Jai kisan! DAP 1350/bag aur urea 266/bag, dono ka 500-500 bag ready hai, Unnao
- c28 location: got None expected 'Raebareli' :: ssp ka maal khatam, listing band karo. R.Bareli
- c30 intent: got 'new_listing' expected 'buy' :: 2k bag SSP ki zarurat hai, lko pahunchana hoga
- c30 price: got '2000 None' expected 'None None' :: 2k bag SSP ki zarurat hai, lko pahunchana hoga
- c34 sender_name: got None expected 'Mohan' :: Mohan bol raha hu Unnao se, gehun beej aur DAP dono hata do list se
- c35 intent: got 'price_check' expected 'buy' :: Looking for zinc 200 kg and SSP 100 bags, Lucknow area
- c35 stock: got 'None None pack=None' expected '200 kg pack=None' :: Looking for zinc 200 kg and SSP 100 bags, Lucknow area
- c35 stock: got 'None None pack=None' expected '100 bag pack=None' :: Looking for zinc 200 kg and SSP 100 bags, Lucknow area
- c37 intent: got 'price_check' expected 'update_listing' :: MOP ka rate 1750 se ghata ke 1680 kar diya hai bhai sab, sitapur
- c37 price: got 'None None' expected '1680 None' :: MOP ka rate 1750 se ghata ke 1680 kar diya hai bhai sab, sitapur
- c39 intent: got 'price_check' expected 'update_listing' :: गेहूं बीज का रेट अब 2300 रुपये क्विंटल, लखनऊ

## Misses: llm (openai/gpt-oss-120b) on blind3

- c04 sender_name: got 'सुरेश यादव' expected 'Suresh Yadav' :: नमस्ते, मेरा नाम सुरेश यादव है। उन्नाव में गेहूं बीज उपलब्ध है, 2400 रुपये प्रति क्विंटल, 50 क्विंटल माल है।
- c10 price: got 'None None' expected '450 None' :: glyphosate 41% available hai, saadhe chaar sau rupaye litre, 200 litre pada hai, hardoi
- c12 price: got '266 bag' expected '266 None' :: urea stock update - ab sirf 90 bag bache hai, rate wahi 266
- c37 price: got '1680 bag' expected '1680 None' :: MOP ka rate 1750 se ghata ke 1680 kar diya hai bhai sab, sitapur
- c39 intent: got 'new_listing' expected 'update_listing' :: गेहूं बीज का रेट अब 2300 रुपये क्विंटल, लखनऊ

