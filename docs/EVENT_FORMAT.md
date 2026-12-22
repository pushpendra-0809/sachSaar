# events.json: what the timeline and flag engine needs

For Himani, from Himanshu. This adds fields to `schemas/events.schema.json` (version 1.0) and keeps every field it already
has. The flag rules do not change. Check a file with `python -m modules.timeline.validate_events events.json`.

## Two rules

1. **Unknown means null, never a guess.** Every field below is present in every event. When the record does not say,
   the value is `null`. Do not write "unknown", do not assume IST, and do not turn "kal" or "3 baje" into a date.
   A value that is not in the record cannot be checked by a reviewer.
2. **Chats and bank SMS must arrive as events too**, not only transcripts: one event per chat message and one per SMS
   row, even when nothing in it looks important. The rules compare a statement with a *different* record.
   With transcripts alone, 8 of the 10 rules have nothing to compare.

## Fields

| Field | Req. | Meaning |
|---|---|---|
| `event_id` | yes | Unique in the file. Kept from 1.0. |
| `source_kind` | yes | `chat`, `sms`, `email`, `audio`, `video`, `image`, `call_log`, `file_meta` |
| `event_type` | yes | For `sms`: `payment_debit`, `payment_credit`, `otp_sms`, `bank_notice`, `other_sms`. Otherwise your category. |
| `source.evidence_id` | yes | From ingestion. Kept. |
| `source.file` | yes | The original file name, as ingested. |
| exact position | yes | chat, email: `source.line`. sms, call_log, file_meta: `source.row`. audio, video: `source.start_time` and `source.end_time` in seconds. image: `source.region` `{x, y, width, height}` in pixels. |
| `source.quote` | yes | The original text, exactly as in the record or transcript. Not translated or cleaned. Kept. |
| `time_text` | yes, may be null | The time exactly as written: `"18/03/26, 10:38 am"`. |
| `event_date` | yes, may be null | ISO 8601 with offset if the record gives one. Kept. |
| `timezone` | yes, may be null | IANA name, only if the source or case notes state it: `"Asia/Kolkata"`. |
| `time_kind` | yes, may be null | `happened` (when it took place), `recorded` (when the message, SMS or log entry was made), `file_created`. |
| `date_precision` | optional | Kept: `exact`, `approximate`, `relative`, `unknown`. |
| `sender` | yes, may be null | Who wrote or said it: chat name, SMS header (`AX-SBIINB`), speaker if known. |
| `receiver` | yes, may be null | Who it was sent to or paid to. |
| `amount` | yes, may be null | A number in rupees: `150000`, not `"Rs 1,50,000"`. Required on payment SMS. |
| `upi_id` | yes, may be null | As written, including any spelling mistakes. |
| `location` | yes, may be null | A stated place, or the city of a card payment. Kept. |
| `confidence` | yes | Extraction confidence from 0 to 1. Kept. |
| `phone_number`, `duration_s` | call_log only | Needed by the call-time and asleep rules. |
| `created`, `modified` | file_meta only | ISO 8601. Needed by the file-date rule. |
| `actors`, `description`, `review_status`, `source.transcript_id`, `source.segment_id` | optional | Kept from 1.0. |

`schemas/events.schema.json` sets `additionalProperties: false`. That means `event_models.py` and the schema have to be
updated before these fields can be added; please agree that with Pushpendra.

## Examples (all synthetic)

The shared fields are left out of the last three examples; each still needs every field, with null where the record is silent.

**Chat** (case B)
```json
{"event_id": "EV05-L6", "source_kind": "chat", "event_type": "message",
 "source": {"evidence_id": "EV05", "file": "SYNTHETIC_caseB_chat_caller.txt", "line": 6, "quote": "sir 15,000 bhej diye"},
 "time_text": "18/03/26, 10:38 am", "event_date": "2026-03-18T10:38:00+05:30", "timezone": "Asia/Kolkata",
 "time_kind": "recorded", "sender": "Meena Gupta", "receiver": null, "amount": null, "upi_id": null,
 "location": null, "confidence": 0.95}
```
`amount` is null: "15,000" is something Meena *says*, and the engine reads statements from the quote itself.

**Bank SMS** (case B)
```json
{"event_id": "EV01-R1", "source_kind": "sms", "event_type": "payment_debit",
 "source": {"evidence_id": "EV01", "file": "SYNTHETIC_caseB_bank_sms.csv", "row": 1,
            "quote": "Rs 1,50,000.00 debited from A/c XX7710 to VPA fastcash22@ybl on 18-03-26. Ref 608811110001. If not you, call 1800-000-0001 -SBI"},
 "time_text": "18-03-2026 10:36:10", "event_date": "2026-03-18T10:36:10+05:30", "timezone": "Asia/Kolkata",
 "time_kind": "recorded", "sender": "AX-SBIINB", "receiver": "fastcash22@ybl", "amount": 150000,
 "upi_id": "fastcash22@ybl", "location": null, "confidence": 1.0}
```

**Audio** (case B, call 1)
```json
{"event_id": "EV03-S7", "source_kind": "audio", "event_type": "call_segment",
 "source": {"evidence_id": "EV03", "file": "SYNTHETIC_caseB_call1.wav", "start_time": 31.0, "end_time": 39.0,
            "quote": "UPID Hai, RBI Dot Safe, At The Rate, OKI SISI, Note Car Lidi."},
 "time_text": null, "event_date": null, "timezone": null, "time_kind": null, "sender": null, "upi_id": "rbi.safe@okisisi"}
```
No clock time is spoken, so the time fields are null. The engine adds the recording start from the case notes or the call
log. `sender` is null until a speaker is identified. `upi_id` is written as heard; the engine marks spoken IDs so a reviewer checks the spelling.

**Image** (illustrative: no image case exists yet)
```json
{"event_id": "EV07-I1", "source_kind": "image", "event_type": "payment_screenshot",
 "source": {"evidence_id": "EV07", "file": "SYNTHETIC_caseX_upi_screenshot.png",
            "region": {"x": 40, "y": 310, "width": 620, "height": 180}, "quote": "Paid ₹15,000 to quickpay99@ybl"},
 "time_text": "18 Mar 2026, 10:37 am", "time_kind": "recorded", "amount": 15000, "upi_id": "quickpay99@ybl"}
```

**Video** (illustrative: no video case exists yet)
```json
{"event_id": "EV08-S2", "source_kind": "video", "event_type": "statement",
 "source": {"evidence_id": "EV08", "file": "SYNTHETIC_caseX_video_call.mp4", "start_time": 12.5, "end_time": 16.0,
            "quote": "main abhi Mumbai mein hoon"},
 "time_text": null, "event_date": null, "time_kind": null, "location": "Mumbai"}
```
