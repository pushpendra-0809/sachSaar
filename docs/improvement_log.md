# Improvement log (data loop)

Branch `data-loop`. Measured with `python -m modules.flags.data_loop.measure <split>` on 100 SYNTHETIC cases based on
open data (60 development, 20 validation, 20 locked final test, split by scam template) and the original four cases.
"FA" = false alarms. Keep rule: validation improves, FA do not rise, original four cases keep at least 21 correct and 0 FA.

| Round | Most common error (dev) | Fix | Before (dev / val / original) | After (dev / val / original) | Kept? |
|---|---|---|---|---|---|
| 0 | baseline | none | dev 61/65 correct, 13 FA, 4 traps failed; val 25/26, 2 FA, 1 trap failed; original 21/25, 0 FA | | |
