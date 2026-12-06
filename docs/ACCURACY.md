# Extraction accuracy

Rule-based parser scored against the labelled messages in `data/messages.json`.
A field counts as correct when the label is null and the parser also leaves it empty.
Vendor or sender name is usually absent from the text. The phone profile supplies it.
Three messages contain a name. Elsewhere an empty name is the correct read.
The parser does not look up message ids. A new wording can still miss.
Stock includes the quantity, the quantity unit, and the bag size when one was written.

Messages: **61**

Full message exact match: **100.0%**

| Field | Correct | Total | Accuracy |
| --- | ---: | ---: | ---: |
| intent | 61 | 61 | 100.0% |
| location | 61 | 61 | 100.0% |
| sender_name | 61 | 61 | 100.0% |
| product | 61 | 61 | 100.0% |
| price | 64 | 64 | 100.0% |
| stock | 64 | 64 | 100.0% |

No misses on the labelled set.

