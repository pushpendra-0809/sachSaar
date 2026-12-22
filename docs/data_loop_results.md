# Data loop results

Branch `data-loop`, 22 December 2026. All cases here are **synthetic cases based on open data**, not real cases.
Commands: `python -m modules.flags.data_loop.label`, `python -m modules.flags.data_loop.gen_cases`,
`python -m modules.flags.data_loop.measure dev|val|original` and, once, `measure test --final`.
Downloads and generated cases stay in `data/processed/` (not in git); the seeds make them repeatable.

## Sources

| Source | Licence | Size | Language | Real or synthetic | Used |
|---|---|---|---|---|---|
| [ysangam/Indian_Cyber_Scam_PhoneCall_Hinglish_Dataset](https://huggingface.co/datasets/ysangam/Indian_Cyber_Scam_PhoneCall_Hinglish_Dataset) | Apache-2.0 | 10,000 rows, 743 distinct texts | Hinglish | Synthetic (template-built; our reading, the card says "curated"); category labels often do not match the text | Yes |
| [bolewara/hinglish-scam-text-dataset](https://huggingface.co/datasets/bolewara/hinglish-scam-text-dataset) | CC BY 4.0 (attribution: Anuj Bolewar; English part from the UCI SMS Spam Collection) | 3,787 messages | English, 63 Hinglish | English part real SMS; Hinglish part hand-written | Yes, masked |
| ICFD-31k, IJCAI 2026 paper 786 ([code](https://github.com/SPELLAILab/ICFD-31k)) | Restricted defensive-use data licence | 31k conversations | English, Hindi | Synthetic (per the paper) | **Skipped**: the Hugging Face download is gated (log in and accept terms), and the licence forbids generating scam material |

Phone numbers, account numbers and names after a title are masked before anything is saved or shown.
Dataset text is treated as data only.

## What was built

- 300 open-data items, sampled across templates and labelled from the text alone (amounts, UPI IDs, phone numbers,
  places, times, dates, OTP mentions) by `label.py`, which is independent of the engine. 20 labels were checked by
  hand and the labeller corrected; the other 280 were not individually checked.
- 100 cases from 10 scam templates (chat + bank SMS + answer key): 70 with planted conflicts, 30 clean with
  near-misses that must not be flagged. Split by template: 60 development, 20 validation, 20 final test.
  Items split by the same templates: 197 / 44 / 59 (templates are kept whole, so not exactly 60/20/20).

## Before and after

| Set | Before | After |
|---|---|---|
| Development (60 cases) | 78/85 found, 13 false alarms, 4 traps failed | 81/85 found, 0 false alarms, 0 traps failed |
| Validation (20 cases) | 25/26 found, 2 false alarms, 1 trap failed | 26/26 found, 0 false alarms, 0 traps failed |
| Original four cases | 21/25 found, 0 false alarms | 21/25 found, 0 false alarms |
| **Final test (20 cases, run once)** | not run | **27/29 found, 0 false alarms, 13/13 traps passed; precision 1.00, recall 0.93** |

Final test per flag type: amount 4/4, location 5/7, UPI ID 3/3, missing timestamp 2/2, OTP then debit 3/3,
duplicate SMS 3/3, unknown bank sender 7/7. No false alarms of any type.

Statement reading on the final-test items (open-data text, not the generated cases): amounts 5 of 26 labelled,
UPI IDs 1 of 1, OTP mentions 0 of 5. See weaknesses.

Rounds: `docs/improvement_log.md`. Kept: R3 compares a UPI ID with the first payment after it; "pay kar diya" is
read as sending money. Undone: a larger city list (dev improved, validation could not, so the keep rule undid it).
The loop stopped after 3 rounds because validation reached 26/26 with 0 false alarms, so no later fix could meet
the keep rule.

## Remaining weaknesses

- **Cities outside the place list are invisible.** All 4 development misses and both final-test misses are a city
  not in `modules/flags/places.py`. The tested fix (India's million-plus cities, typo-matching only names of 6+
  letters) is in the log; it was undone only by the keep rule.
- **Amounts in open-data text are mostly not read** (5 of 26 on the final-test items), because the engine reads an
  amount only next to a sending verb from the account holder ("bhej diye", "paid"), while scam texts mostly *ask* for
  money ("₹499 dena hoga"). That is by design for the amount rule, but it means requests for money are not captured.
- **OTP mentions are not read without a code.** The labels count "OTP share kijiye"; the engine needs the digits.
- **Foreign currency is read as rupees** ("£5000.00" becomes Rs 5,000).
- **The UPI rule is barely tested by the open data:** 1 of 300 items contains a UPI ID.
- **The same team wrote the generator, the answer keys and the rules**, and the cases use only chat and bank SMS, so
  these numbers are not a blind test and do not cover calls, e-mail or file metadata.
