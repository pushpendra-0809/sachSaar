"""Turn a transcript into timeline events with an explicit uncertainty marker."""
from __future__ import annotations

from datetime import timedelta

from modules.timeline.time_normalizer import TABLE_FORMATS, from_aware, parse_local
from modules.timeline.models import AsrSignals, Event, SourceRef, Transcript
from modules.ingestion.readers.common import ParseContext, detect_language

LOW_LOGPROB = -1.0
HIGH_NO_SPEECH = 0.6
HIGH_COMPRESSION = 2.4


def uncertainty(avg_logprob, no_speech_prob, compression_ratio) -> tuple[bool, str]:
    reasons = []
    if avg_logprob is not None and avg_logprob < LOW_LOGPROB:
        reasons.append(f"avg_logprob {avg_logprob} < {LOW_LOGPROB}")
    if no_speech_prob is not None and no_speech_prob > HIGH_NO_SPEECH:
        reasons.append(f"no_speech_prob {no_speech_prob} > {HIGH_NO_SPEECH}")
    if compression_ratio is not None and compression_ratio > HIGH_COMPRESSION:
        reasons.append(f"compression_ratio {compression_ratio} > {HIGH_COMPRESSION} (possible repetition)")
    return bool(reasons), "; ".join(reasons)


def transcript_to_events(ctx: ParseContext, transcript: Transcript) -> list[Event]:
    start = parse_local(ctx.meta.recording_start or "", TABLE_FORMATS, ctx.meta.timezone,
                        ctx.meta.timezone_confirmed)
    if start.status == "missing":
        ctx.log.append(f"{ctx.display_name}: no recording start time, so segments have no clock time")
    events = []
    for seg in transcript.segments:
        if start.dt_utc is not None:
            t = from_aware(start.dt_utc + timedelta(seconds=seg.start), start.raw,
                           zone_confirmed=start.status == "exact")
        else:
            t = from_aware(None, "")
        unsure, why = uncertainty(seg.avg_logprob, seg.no_speech_prob, seg.compression_ratio)
        if not seg.text.strip():
            unsure, why = True, "empty segment"
        signals = AsrSignals(engine=transcript.engine, model=transcript.model, transcript_kind=transcript.kind,
                             avg_logprob=seg.avg_logprob, no_speech_prob=seg.no_speech_prob,
                             compression_ratio=seg.compression_ratio, uncertain=unsure, uncertain_reason=why)
        events.append(Event(
            event_id=ctx.event_id(f"S{seg.index}"), case_id=ctx.case_id,
            time_utc=t.utc, time_ist=t.ist, time_status=t.status,
            raw_time=f"{ctx.meta.recording_start or '?'} + {seg.start:.1f}s",
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name,
                             audio_start=seg.start, audio_end=max(seg.end, seg.start)),
            source_kind="audio", type="call_segment", sender=seg.speaker or "speaker ?",
            text=seg.text.strip(), language=detect_language(seg.text),
            meta={"segment": seg.index, "transcript": transcript.kind},
            asr=signals, confidence="low" if unsure else None,
            needs_review=unsure or t.status != "exact",
        ))
    return events
