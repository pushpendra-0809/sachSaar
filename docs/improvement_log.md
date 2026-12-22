# Improvement log (data loop)

Branch `data-loop`. Measured with `python -m modules.flags.data_loop.measure <split>` on 100 SYNTHETIC cases based on
open data (60 development, 20 validation, 20 locked final test, split by scam template) and the original four cases.
"FA" = false alarms. Keep rule: validation improves, FA do not rise, original four cases keep at least 21 correct and 0 FA.

| Round | Most common error (dev) | Fix | Before (dev / val / original) | After (dev / val / original) | Kept? |
|---|---|---|---|---|---|
| 0 | baseline | none | dev 78/85, 13 FA, 4 traps failed; val 25/26, 2 FA, 1 trap failed; original 21/25, 0 FA | | |
| 1 | false alarm upi_id (13): every later debit within 60 min was compared with a mentioned UPI ID | R3 compares a mentioned UPI ID only with the first debit after it | dev 78/85, 13 FA; val 25/26, 2 FA; original 21, 0 FA | dev 78/85, 0 FA, 0 traps failed; val 25/26, 0 FA, 0 traps failed; original 21, 0 FA | kept |
| 2 | missed location (4; 3 name a city missing from the place list) | add India's 53 million-plus cities; typo-match only names of 6+ letters | dev 78/85, 0 FA; val 25/26, 0 FA; original 21, 0 FA | dev 82/85, 0 FA; val 25/26, 0 FA; original 21, 0 FA | undone: validation did not improve |
| 3 | missed amount (3 dev, the only val miss): "pay kar diya" not read as sending | sending verbs include "pay kar diya/diye/di" and "payment kar di" (not a bare "kar diya") | dev 78/85, 0 FA; val 25/26, 0 FA; original 21, 0 FA | dev 81/85, 0 FA; val 26/26, 0 FA; original 21, 0 FA | kept |
