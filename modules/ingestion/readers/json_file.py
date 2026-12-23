"""Structured JSON evidence parser (.json).

Handles nested objects, arrays of structured records, and NDJSON/JSONL while
preserving JSONPath source references, timestamps, actors, amounts, and bounded
size limits for large JSON files.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from modules.ingestion.readers.common import ParseContext, detect_language, parse_amount
from modules.ingestion.readers.written_time import single_time
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import (
    TABLE_FORMATS,
    NormalizedTime,
    from_aware,
    is_epoch_ms,
    parse_epoch_ms,
    parse_local,
)

MAX_JSON_EVENTS = 5000
MAX_FLATTEN_DEPTH = 4
_TIME_KEYS = ("timestamp", "time", "datetime", "date", "created_at", "updated_at", "created", "ts", "event_time", "@timestamp")
_SENDER_KEYS = ("sender", "user", "username", "actor", "author", "from", "account", "source", "name")
_TEXT_KEYS = ("message", "text", "body", "description", "content", "summary", "event", "title")
_RECORD_LIST_KEYS = ("records", "events", "items", "entries", "messages", "logs", "data", "rows", "transactions")


def load_json_document(data: bytes) -> Any:
    """Parse standard JSON or newline-delimited JSON (NDJSON)."""
    text = data.decode("utf-8-sig")
    try:
        return json.loads(text)
    except json.JSONDecodeError as err:
        # Fallback: check newline-delimited JSON objects
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if len(lines) >= 2 and all(ln.startswith("{") and ln.endswith("}") for ln in lines[:10]):
            try:
                return [json.loads(ln) for ln in lines]
            except json.JSONDecodeError:
                pass
        raise err


def _flatten(obj: Any, prefix: str = "", depth: int = 0) -> dict[str, str]:
    out: dict[str, str] = {}
    if depth > MAX_FLATTEN_DEPTH:
        out[prefix or "value"] = str(obj)[:300]
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (dict, list)):
                out.update(_flatten(v, key, depth + 1))
            elif v is not None and str(v).strip() != "":
                out[key] = str(v).strip()
    elif isinstance(obj, list):
        if all(not isinstance(x, (dict, list)) for x in obj):
            joined = ", ".join(str(x).strip() for x in obj if x is not None)
            if joined:
                out[prefix or "items"] = joined[:500]
        else:
            for i, item in enumerate(obj[:20]):
                out.update(_flatten(item, f"{prefix}[{i}]", depth + 1))
    elif obj is not None and str(obj).strip() != "":
        out[prefix or "value"] = str(obj).strip()
    return out


def _extract_time(flat: dict[str, str], summary: str, ctx: ParseContext) -> NormalizedTime:
    by_leaf = {k.split(".")[-1].lower(): v for k, v in flat.items()}
    for key in _TIME_KEYS:
        raw = by_leaf.get(key, "").strip()
        if not raw:
            continue
        if is_epoch_ms(raw):
            return parse_epoch_ms(raw)
        t = parse_local(raw, TABLE_FORMATS, ctx.meta.timezone, ctx.meta.timezone_confirmed)
        if t.utc is not None:
            return t
    found = single_time(summary, ctx.meta)
    return found if found is not None else from_aware(None, "")


def _iter_records(doc: Any) -> list[tuple[str, Any]]:
    if isinstance(doc, list):
        return [(f"$[{i}]", item) for i, item in enumerate(doc)]
    if isinstance(doc, dict):
        # Extract any primary nested record arrays plus top-level metadata
        records: list[tuple[str, Any]] = []
        scalar_meta = {k: v for k, v in doc.items() if not isinstance(v, list)}
        list_keys = [k for k, v in doc.items() if isinstance(v, list) and v]
        preferred = [k for k in _RECORD_LIST_KEYS if k in list_keys] + [k for k in list_keys if k not in _RECORD_LIST_KEYS]
        if preferred:
            if scalar_meta:
                records.append(("$.metadata", scalar_meta))
            for k in preferred:
                for i, item in enumerate(doc[k]):
                    records.append((f"$.{k}[{i}]", item))
            return records
        # Pure nested object: emit top-level sections or single record
        if any(isinstance(v, dict) for v in doc.values()) and len(doc) > 1:
            for k, v in doc.items():
                records.append((f"$.{k}", {k: v} if not isinstance(v, dict) else v))
            return records
        return [("$", doc)]
    return [("$", {"value": doc})]


def parse_json_evidence(ctx: ParseContext) -> list[Event]:
    """Parse structured JSON objects, nested trees, and record arrays into timeline events."""
    doc = load_json_document(ctx.path.read_bytes())
    records = _iter_records(doc)
    events: list[Event] = []

    for idx, (jpath, item) in enumerate(records, start=1):
        if len(events) >= MAX_JSON_EVENTS:
            ctx.log.append(f"{ctx.display_name}: JSON record cap ({MAX_JSON_EVENTS}) reached; remaining records omitted")
            break
        flat = _flatten(item)
        if not flat:
            continue
        by_leaf = {k.split(".")[-1].lower(): v for k, v in flat.items()}
        main_text = next((by_leaf[k] for k in _TEXT_KEYS if by_leaf.get(k)), "")
        kv_summary = ", ".join(f"{k}={v}" for k, v in list(flat.items())[:24])
        text = f"{main_text} ({kv_summary})" if main_text and len(flat) > 1 else (main_text or kv_summary)
        sender = next((by_leaf[k] for k in _SENDER_KEYS if by_leaf.get(k)), "")
        t = _extract_time(flat, text, ctx)
        events.append(
            Event(
                event_id=ctx.event_id(f"J{idx}"),
                case_id=ctx.case_id,
                time_utc=t.utc,
                time_ist=t.ist,
                time_status=t.status,
                raw_time=t.raw,
                source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment=jpath),
                source_kind="json",
                type="json_record",
                sender=sender[:120],
                text=text[:2000],
                language=detect_language(text),
                amount=parse_amount(text),
                meta={"json_path": jpath, "keys": list(flat.keys())[:20]},
                needs_review=t.status not in ("exact", "missing"),
            )
        )
    return events


def json_preview(path: Path, max_chars: int = 30_000) -> dict[str, Any]:
    """Bounded formatted preview of a JSON evidence file for the Source Viewer."""
    doc = load_json_document(path.read_bytes())
    top_type = type(doc).__name__
    count = len(doc) if isinstance(doc, (list, dict)) else 1
    pretty = json.dumps(doc, indent=2, ensure_ascii=False)
    return {
        "top_type": top_type,
        "item_count": count,
        "truncated": len(pretty) > max_chars,
        "text": pretty[:max_chars],
    }
