# flags.json: what the timeline and flag engine writes

For Priyanshi (review screens) and Pushpendra (integration), from Himanshu. Written by `python -m modules.flags.run <case folder> --out <dir>`
or `run_events(events, notes).write(dir)`. The JSON Schema is `schemas/flags.schema.json`, generated from the code by
`python -m modules.flags.schema`.

## Shape

`{"case_id": "...", "flags": [ ... ]}`. One flag is one question for a reviewer. It never says who is right.

| Field | Always | Meaning |
|---|---|---|
| `flag_id` | yes | `FLAG_001`... in this run. Numbers can change between runs. |
| `case_id` | yes | The case. |
| `type` | yes | `time_conflict`, `missing_timestamp`, `claim_vs_evidence`, `metadata_mismatch`, `possible_duplicate`, `pattern` (a sequence to check, not a disagreement), `llm_contradiction` (only with `--llm`). |
| `subtype` | yes | The rule's short name: `location`, `amount`, `upi_id`, `otp_then_debit`, `missing_timestamp`, `repeated_sms`, `sender_id`, `asleep_but_active`, `call_time`, `file_dates`. |
| `reason` | yes | One plain sentence: what the two records say. |
| `not_shown` | yes | What these records do **not** establish. Show it next to the reason. |
| `record_a` | yes | The first record: `what`, `value`, `event_id`, `file`, `line` / `row` / `audio_start` + `audio_end` / `segment`, `source_text`, `time_ist`, `time_utc`, `original_time`, `time_status`. |
| `record_b` | no | The record it disagrees with, same fields. `null` when the flag is about one record (missing time, unknown SMS sender). |
| `event_ids` | yes | Every event the flag uses; each one exists in `timeline.json`. |
| `time_gap` | no | `{seconds, text}` between the two records. `null` when there is one record or one has no time. |
| `confidence` | yes | 0 to 1. Rule strength from a fixed points table, **not a probability**. |
| `confidence_steps` | yes | `[{why, points}]`; they add up to `confidence`. Show them so the score can be checked. |
| `detected_by` | yes | `rule` or `LLM`. |
| `rule_id`, `rule_settings` | rule flags | The rule and its fixed settings (windows, tolerances). |
| `status` | yes | Always `"open, not reviewed"`. The engine never changes it. |

## For the review screen (Priyanshi)

- Show `record_a` and `record_b` side by side: `value`, then `file` with its line, row or seconds, then `source_text`
  and `original_time`. A reviewer must be able to open the original at that position.
- Show `reason` and `not_shown` together. Never show a flag as a confirmed fact.
- Mark `time_status` other than `exact` (`assumed`, `ambiguous`, `missing`) next to the time.
- Keep reviewer decisions (accept, reject with a note, edit) in a separate store, keyed by `case_id` and the sorted
  `event_ids` plus `subtype`, because `flag_id` can change between runs. Do not write them into `flags.json`.

## For integration (Pushpendra)

- Input: `events.json` in the format of `docs/EVENT_FORMAT.md`, plus the case's `case_notes.json` (account holder,
  contacts, known bank sender IDs, home city). Check it first with `python -m modules.timeline.validate_events events.json`.
- Output: `timeline.json` and `flags.json` in the folder you give. Records that could not be used are listed in
  `result.problems`, never dropped silently.

## A real example

Case B (synthetic), flag 1 of `python -m modules.flags.run data/synthetic_cases/case_b --out data/processed/case_b`, unedited:

```json
{
  "flag_id": "FLAG_001",
  "case_id": "CASE-B-SYNTHETIC",
  "type": "claim_vs_evidence",
  "subtype": "amount",
  "reason": "These records disagree: Meena Gupta says Rs 15,000 was sent (\"15,000\") at 18 Mar 2026 10:38:00 IST, and the nearest debit is Rs 1,50,000 at 18 Mar 2026 10:36:10 IST.",
  "not_shown": "The debit may be a different payment. Other accounts and payment apps are not in the evidence.",
  "record_a": {
    "what": "stated amount",
    "value": "Rs 15,000",
    "event_id": "EV05-L6",
    "file": "SYNTHETIC_caseB_chat_caller.txt",
    "line": 6,
    "row": null,
    "audio_start": null,
    "audio_end": null,
    "segment": null,
    "source_text": "sir 15,000 bhej diye",
    "time_ist": "2026-03-18T10:38:00+05:30",
    "time_utc": "2026-03-18T05:08:00+00:00",
    "original_time": "18/03/26, 10:38 am",
    "time_status": "exact"
  },
  "record_b": {
    "what": "debited amount",
    "value": "Rs 1,50,000",
    "event_id": "EV01-R1",
    "file": "SYNTHETIC_caseB_bank_sms.csv",
    "line": null,
    "row": 1,
    "audio_start": null,
    "audio_end": null,
    "segment": null,
    "source_text": "Rs 1,50,000.00 debited from A/c XX7710 to VPA fastcash22@ybl on 18-03-26. Ref 608811110001. If not you, call 1800-000-0001 -SBI",
    "time_ist": "2026-03-18T10:36:10+05:30",
    "time_utc": "2026-03-18T05:06:10+00:00",
    "original_time": "18-03-2026 10:36:10",
    "time_status": "exact"
  },
  "event_ids": [
    "EV05-L6",
    "EV01-R1"
  ],
  "time_gap": {
    "seconds": 110,
    "text": "1 min 50 s"
  },
  "confidence": 0.7,
  "confidence_steps": [
    {
      "why": "records linked by time or meaning",
      "points": 0.7
    }
  ],
  "detected_by": "rule",
  "rule_id": "R2_amount",
  "rule_settings": {
    "before_min": 30,
    "after_min": 5,
    "tolerance_rs": 1
  },
  "status": "open, not reviewed"
}
```
