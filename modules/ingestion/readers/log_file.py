"""Streaming application/system/web log file parser (.log).

Parses timestamps, log levels, components/loggers, messages, and HTTP/syslog/JSONL
entries line-by-line while keeping memory bounded for large logs.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from modules.ingestion.readers.common import ParseContext, detect_language, open_text, parse_amount
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import (
    TABLE_FORMATS,
    NormalizedTime,
    from_aware,
    is_epoch_ms,
    parse_epoch_ms,
    parse_local,
)

MAX_LOG_EVENTS = 5000

# Standard ISO / app log: 2026-03-12 10:42:05,123 [ERROR] auth.svc - Message
ISO_LOG = re.compile(
    r"^\[?(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\]?"
    r"\s+[\[\(]?(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERR(?:OR)?|CRIT(?:ICAL)?|FATAL|ALERT)[\]\)]?"
    r"(?:\s+[\[\(]?(?P<comp>[\w.\-/:]+)[\]\)]?)?\s*[:-]?\s*(?P<msg>.*)$",
    re.I,
)
# Timestamped line without explicit level
TS_ONLY = re.compile(
    r"^\[?(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\]?\s+(?P<msg>.+)$"
)
# Apache/Nginx combined/common access log
APACHE_LOG = re.compile(
    r'^(?P<ip>\S+)\s+\S+\s+(?P<user>\S+)\s+\[(?P<ts>\d{2}/[A-Za-z]{3}/\d{4}:\d{2}:\d{2}:\d{2}\s+[+-]\d{4})\]\s+'
    r'"(?P<req>[^"]*)"\s+(?P<status>\d{3})\s+(?P<size>\S+)'
)
# Syslog RFC 3164: Mar 12 10:42:05 host process[pid]: message
SYSLOG_LINE = re.compile(
    r"^(?P<ts>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+(?P<host>\S+)\s+(?P<comp>[\w.\-/]+)(?:\[\d+\])?:\s*(?P<msg>.*)$"
)
LEVEL_IN_TEXT = re.compile(r"\b(CRITICAL|FATAL|ALERT|ERROR|WARN(?:ING)?|INFO|DEBUG)\b", re.I)

_LEVEL_NORM = {
    "ERR": "ERROR",
    "WARN": "WARNING",
    "CRIT": "CRITICAL",
}


def _norm_level(raw: str) -> str:
    up = (raw or "").strip().upper()
    return _LEVEL_NORM.get(up, up) or "INFO"


def _parse_ts(raw: str, ctx: ParseContext) -> NormalizedTime:
    s = (raw or "").strip()
    if not s:
        return from_aware(None, "")
    if is_epoch_ms(s):
        return parse_epoch_ms(s)
    cleaned = re.sub(r",(\d{3,6})", r".\1", s)
    t = parse_local(cleaned, TABLE_FORMATS, ctx.meta.timezone, ctx.meta.timezone_confirmed)
    if t.utc is not None:
        return t
    # Apache timestamp: 12/Mar/2026:10:42:05 +0530
    try:
        dt = datetime.strptime(s, "%d/%b/%Y:%H:%M:%S %z")
        return from_aware(dt, s, zone_confirmed=True)
    except ValueError:
        pass
    return from_aware(None, s)


def _parse_json_log_line(line: str, ctx: ParseContext) -> tuple[NormalizedTime, str, str, str, dict[str, Any]] | None:
    if not (line.startswith("{") and line.endswith("}")):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    raw_ts = str(obj.get("timestamp") or obj.get("time") or obj.get("ts") or obj.get("@timestamp") or "")
    level = _norm_level(str(obj.get("level") or obj.get("severity") or "INFO"))
    comp = str(obj.get("logger") or obj.get("service") or obj.get("component") or obj.get("source") or "")
    msg = str(obj.get("message") or obj.get("msg") or obj.get("event") or line)
    return _parse_ts(raw_ts, ctx), level, comp, msg, {"format": "jsonl"}


def parse_log(ctx: ParseContext) -> list[Event]:
    """Stream a .log file line-by-line into structured timeline events."""
    events: list[Event] = []
    with open_text(ctx.path) as f:
        ctx.stream = f
        for lineno, raw_line in enumerate(f, start=1):
            line = raw_line.strip()
            if not line:
                continue
            if len(events) >= MAX_LOG_EVENTS:
                ctx.log.append(f"{ctx.display_name}: log line cap ({MAX_LOG_EVENTS}) reached; remaining lines omitted")
                break

            extra_meta: dict[str, Any] = {}
            parsed_json = _parse_json_log_line(line, ctx)
            if parsed_json is not None:
                t, level, comp, msg, extra_meta = parsed_json
            elif m := ISO_LOG.match(line):
                t = _parse_ts(m.group("ts"), ctx)
                level = _norm_level(m.group("level"))
                comp = (m.group("comp") or "").strip()
                msg = m.group("msg").strip() or line
            elif m := APACHE_LOG.match(line):
                t = _parse_ts(m.group("ts"), ctx)
                status_code = int(m.group("status"))
                level = "ERROR" if status_code >= 500 else ("WARNING" if status_code >= 400 else "INFO")
                comp = m.group("ip")
                user = "" if m.group("user") == "-" else f" user={m.group('user')}"
                msg = f"{m.group('req')} -> HTTP {status_code} ({m.group('size')} B){user}"
                extra_meta = {"http_status": status_code, "client_ip": m.group("ip")}
            elif m := SYSLOG_LINE.match(line):
                t = from_aware(None, m.group("ts"))
                hit_lvl = LEVEL_IN_TEXT.search(m.group("msg"))
                level = _norm_level(hit_lvl.group(1)) if hit_lvl else "INFO"
                comp = f"{m.group('host')}/{m.group('comp')}"
                msg = m.group("msg").strip()
            elif m := TS_ONLY.match(line):
                t = _parse_ts(m.group("ts"), ctx)
                hit_lvl = LEVEL_IN_TEXT.search(m.group("msg"))
                level = _norm_level(hit_lvl.group(1)) if hit_lvl else "INFO"
                comp = ""
                msg = m.group("msg").strip()
            else:
                t = from_aware(None, "")
                hit_lvl = LEVEL_IN_TEXT.search(line)
                level = _norm_level(hit_lvl.group(1)) if hit_lvl else "INFO"
                comp = ""
                msg = line

            ev_type = "log_error" if level in ("ERROR", "CRITICAL", "FATAL", "ALERT") else (
                "log_warning" if level == "WARNING" else "log_entry"
            )
            events.append(
                Event(
                    event_id=ctx.event_id(f"L{lineno}"),
                    case_id=ctx.case_id,
                    time_utc=t.utc,
                    time_ist=t.ist,
                    time_status=t.status,
                    raw_time=t.raw,
                    source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, line=lineno),
                    source_kind="log",
                    type=ev_type,
                    sender=comp[:120],
                    text=f"[{level}] {msg}" if level not in msg.upper()[:16] else msg,
                    language=detect_language(msg),
                    amount=parse_amount(msg),
                    meta={"level": level, **({"component": comp} if comp else {}), **extra_meta},
                    needs_review=level in ("ERROR", "CRITICAL", "FATAL", "ALERT") or t.status not in ("exact", "missing"),
                )
            )
    return events
