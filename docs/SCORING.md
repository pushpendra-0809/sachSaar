# How a flag's confidence is scored

Code: `modules/flags/scoring.py`. Every flag carries `confidence` and the `confidence_steps` that add up to it,
so a reviewer can check the arithmetic.

**It is not a probability.** It says how directly the records support the flag. The points were chosen in advance,
are the same for every case, and were not tuned to the evaluation results.

## Start

| Start | When |
|---|---|
| 0.90 | the rule compares two written values exactly (for example a file modified before it was created) |
| 0.70 | the rule links two records by a time window or by what the words mean (for example a stated amount and the nearest debit) |
| 0.40 | a language model suggested the flag (only with `--llm`; its values are checked against the records first) |

## Subtract, once per reason

| Points | Reason |
|---|---|
| −0.25 | a date may be misread (day and month order could not be confirmed) |
| −0.20 | speech recognition was unsure about the segment |
| −0.15 | the time zone is assumed, not stated |
| −0.15 | a forwarded message |
| −0.15 | the statement is implied, not said outright |
| −0.10 | a value read aloud and written as heard (a spoken UPI ID or OTP) |
| −0.10 | a value filled in by a language model |

The lowest score is 0.05. A low score means "check the original record before relying on this flag", not
"probably wrong".

## Example

Case B, amount mismatch: start 0.70 (a chat statement linked to the nearest debit by time), nothing subtracted,
so 0.70. See `docs/FLAG_FORMAT.md`.
