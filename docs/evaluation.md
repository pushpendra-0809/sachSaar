# Evaluation

Written by `python -m modules.flags.evaluate`. LLM check off. All data is SYNTHETIC.

**Our results: 21 correct flags, 0 false alarms, 4 missed.**

| Case | Planted | Correct | False alarms | Missed | Precision | Recall | Traps wrongly flagged |
|---|---|---|---|---|---|---|---|
| case_a | 7 | 7 | 0 | 0 | 1.00 (7/7) | 1.00 (7/7) | 0 of 4 |
| case_b | 6 | 5 | 0 | 1 | 1.00 (5/5) | 0.83 (5/6) | 0 of 3 |
| case_c | 7 | 4 | 0 | 3 | 1.00 (4/4) | 0.57 (4/7) | 0 of 2 |
| case_d | 5 | 5 | 0 | 0 | 1.00 (5/5) | 1.00 (5/5) | 0 of 2 |
| TOTAL | 25 | 21 | 0 | 4 | 1.00 (21/21) | 0.84 (21/25) | 0 of 11 |

## Missed

- **case_b P3** (otp_then_debit): OTP spoken on call 2, Rs 40,000 debited minutes later
  Cause: no otp shared was recognised in "OTP IEG, SOT, TEEN, NOW, EGG, PUNCH, ZERO"
- **case_c P2** (claim_vs_evidence_location): 'Dehli' typo at 10:20, card used in Noida at 10:25. The US-format date is misread as 3 Dec, so the two never meet.
  Cause: SYNTHETIC_caseC_chat_zoya_US_format.txt line 12, written "3/12/26, 10:20:49 AM", was read as 03 Dec 2026 10:20:49 IST, and the engine warned that this file's day/month order looks wrong; so the two records are 265 d 23 h 55 min 49 s apart, outside the 30 min window
- **case_c P3** (amount_mismatch): 'pachaas hazaar' (50,000) said, Rs 5,000 debited at 11:04. The message is in the US-format chat, so its date is misread unless date_order is set to MDY.
  Cause: SYNTHETIC_caseC_chat_zoya_US_format.txt line 14, written "3/12/26, 11:05:20 AM", was read as 03 Dec 2026 11:05:20 IST, and the engine warned that this file's day/month order looks wrong; so the two records are 266 d 1 min 20 s apart, outside the 30 min window
- **case_c P4** (claim_vs_evidence_location): 'ghar pe hoon' at 12:30 (home is Delhi per case story), card used in Jaipur at 12:40
  Cause: "main ghar pe hoon, ab bhejo" means at home, and the case notes give no home_city

## False alarms

None.

## Files that could not be used

None.

## Read before quoting

- These are a few small synthetic cases. The numbers are not a general accuracy claim.
- The rules and the cases were made by the same team, so this is not a blind test.
- Case C was built to fail in known ways. The rules were not changed to catch its misses.
