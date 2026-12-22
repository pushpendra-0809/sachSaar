"""Provenance continuity regression tests across timeline, flags, and UI engine."""

from __future__ import annotations

import json
import unittest

from modules.flags.flags import Flag, Record, ScoreStep, record
from modules.flags.pipeline import run_events
from modules.timeline.models import Claim, Event, SourceRef
from modules.timeline.timeline import build_timeline
from ui.services.engine import convert as convert_to_ui_flag


def _audio_event(
    event_id: str = "EVT-AUD-1",
    evidence_id: str = "EV-AUD-01",
    transcript_id: str = "T_EV-AUD-01",
    text: str = "Maine 5000 rupees Rahul ko bhej diye.",
    amount: str = "5000",
    time_utc: str = "2026-03-12T06:09:00Z",
    time_ist: str = "2026-03-12T11:39:00+05:30",
) -> Event:
    return Event(
        event_id=event_id,
        case_id="SYNTH_PROV",
        time_utc=time_utc,
        time_ist=time_ist,
        time_status="exact",
        raw_time="12/03/26 11:39",
        source=SourceRef(
            evidence_id=evidence_id,
            file="SYNTHETIC_call.wav",
            audio_start=1.0,
            audio_end=4.5,
            segment="SEG_001",
            transcript_id=transcript_id,
        ),
        source_kind="audio",
        type="call_segment",
        sender="Speaker",
        text=text,
        claims=[Claim(kind="amount_sent", value=amount, quote="5000 rupees")],
    )


def _sms_event(
    event_id: str = "EVT-SMS-1",
    evidence_id: str = "EV-SMS-01",
    amount: float = 50000.0,
    time_utc: str = "2026-03-12T06:08:05Z",
    time_ist: str = "2026-03-12T11:38:05+05:30",
) -> Event:
    return Event(
        event_id=event_id,
        case_id="SYNTH_PROV",
        time_utc=time_utc,
        time_ist=time_ist,
        time_status="exact",
        raw_time="12-03-2026 11:38:05",
        source=SourceRef(
            evidence_id=evidence_id,
            file="SYNTHETIC_bank_sms.csv",
            row=4,
        ),
        source_kind="sms",
        type="payment_debit",
        sender="AX-HDFCBK",
        text="Rs 50,000.00 debited from A/c XX4821.",
        amount=amount,
    )


class TestProvenanceContinuity(unittest.TestCase):
    def test_audio_event_retains_evidence_and_transcript_id_through_timeline(self) -> None:
        ev = _audio_event()
        tl = build_timeline([ev])
        self.assertEqual(len(tl.timed), 1)
        kept = tl.timed[0]
        self.assertEqual(kept.event_id, "EVT-AUD-1")
        self.assertEqual(kept.source.evidence_id, "EV-AUD-01")
        self.assertEqual(kept.source.transcript_id, "T_EV-AUD-01")
        self.assertEqual(kept.source.segment, "SEG_001")
        self.assertEqual(kept.source.audio_start, 1.0)
        self.assertEqual(kept.source.audio_end, 4.5)

    def test_non_audio_event_retains_evidence_id_without_transcript_id(self) -> None:
        ev = _sms_event()
        tl = build_timeline([ev])
        self.assertEqual(len(tl.timed), 1)
        kept = tl.timed[0]
        self.assertEqual(kept.event_id, "EVT-SMS-1")
        self.assertEqual(kept.source.evidence_id, "EV-SMS-01")
        self.assertIsNone(kept.source.transcript_id)
        self.assertEqual(kept.source.row, 4)

    def test_mixed_audio_and_non_audio_flags_preserve_all_provenance(self) -> None:
        ev_audio = _audio_event()
        ev_sms = _sms_event()
        payload = [ev_audio.model_dump(mode="json"), ev_sms.model_dump(mode="json")]
        result = run_events(payload, {"account_holder": "Speaker", "account_last4": "4821"})

        amt_flags = [f for f in result.flags if f.subtype == "amount"]
        self.assertTrue(amt_flags, "Expected an amount mismatch flag")
        flag = amt_flags[0]

        self.assertCountEqual(flag.event_ids, ["EVT-AUD-1", "EVT-SMS-1"])
        self.assertCountEqual(flag.evidence_ids, ["EV-AUD-01", "EV-SMS-01"])
        self.assertEqual(flag.transcript_ids, ["T_EV-AUD-01"])
        self.assertEqual(flag.status, "open, not reviewed")

        # Record-level provenance check
        self.assertEqual(flag.record_a.evidence_id, "EV-AUD-01")
        self.assertEqual(flag.record_a.transcript_id, "T_EV-AUD-01")
        self.assertEqual(flag.record_b.evidence_id, "EV-SMS-01")
        self.assertIsNone(flag.record_b.transcript_id)

        # Serialization round-trip preserves provenance
        serialized = json.dumps(flag.model_dump(mode="json"))
        restored = Flag.model_validate(json.loads(serialized))
        self.assertEqual(restored.evidence_ids, flag.evidence_ids)
        self.assertEqual(restored.transcript_ids, flag.transcript_ids)
        self.assertEqual(restored.record_a.evidence_id, "EV-AUD-01")
        self.assertEqual(restored.record_a.transcript_id, "T_EV-AUD-01")
        self.assertEqual(restored.status, "open, not reviewed")

        # UI compatibility & direct provenance fields
        ui_flag = convert_to_ui_flag("SYNTH_PROV", flag)
        self.assertCountEqual(ui_flag.event_ids, ["EVT-AUD-1", "EVT-SMS-1"])
        self.assertCountEqual(ui_flag.evidence_ids, ["EV-AUD-01", "EV-SMS-01"])
        self.assertEqual(ui_flag.transcript_ids, ["T_EV-AUD-01"])
        self.assertEqual(ui_flag.status, "open")

    def test_missing_source_ids_never_fabricated(self) -> None:
        rec = Record(what="claim", value="test", file="note.txt", line=1)
        self.assertIsNone(rec.evidence_id)
        self.assertIsNone(rec.transcript_id)

        flag = Flag(
            flag_id="FLAG_TEST",
            case_id="SYNTH_PROV",
            type="missing_timestamp",
            subtype="missing_timestamp",
            reason="Missing timestamp",
            not_shown="Exact event time",
            record_a=rec,
            event_ids=["EVT-1"],
            confidence=0.7,
            confidence_steps=[ScoreStep(why="missing timestamp", points=0.7)],
            detected_by="rule",
        )
        self.assertEqual(flag.evidence_ids, [])
        self.assertEqual(flag.transcript_ids, [])
        self.assertEqual(flag.status, "open, not reviewed")

    def test_record_helper_copies_provenance_from_event(self) -> None:
        rec = record(_audio_event(), "amount_sent", "5000")
        self.assertEqual(rec.evidence_id, "EV-AUD-01")
        self.assertEqual(rec.transcript_id, "T_EV-AUD-01")
        self.assertEqual(rec.segment, "SEG_001")


if __name__ == "__main__":
    unittest.main()
