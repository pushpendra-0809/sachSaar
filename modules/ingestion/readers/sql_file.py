"""Static SQL dump parser: extracts schemas and INSERT records WITHOUT executing any SQL.

Untrusted SQL dumps may contain DROP, ATTACH DATABASE, triggers, shell pragmas, or
malicious expressions. This parser reads SQL strictly as static text and never opens
a database engine on dump statements.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from modules.ingestion.readers.common import ParseContext, detect_language, open_text, parse_amount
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

MAX_SQL_EVENTS = 5000

SQL_INDICATOR = re.compile(
    r"(?im)^\s*(?:CREATE\s+(?:TEMP\w*\s+)?TABLE|INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE\s+\w+|"
    r"DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE|BEGIN\s+TRANSACTION|COMMIT\s*;|PRAGMA\s+|"
    r"SET\s+|USE\s+|LOCK\s+TABLES|--\s*(?:MySQL|PostgreSQL|SQLite|MariaDB|Dump|Table))",
)
CREATE_TABLE_RE = re.compile(
    r"CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:[`\"'\[]?\w+[`\"'\]]?\.)?[`\"'\[]?(\w+)[`\"'\]]?\s*\((.*)\)",
    re.I | re.S,
)
INSERT_RE = re.compile(
    r"INSERT\s+(?:OR\s+\w+\s+|IGNORE\s+)?INTO\s+(?:[`\"'\[]?\w+[`\"'\]]?\.)?[`\"'\[]?(\w+)[`\"'\]]?\s*(?:\(([^)]*)\))?\s*VALUES\s*(.+)",
    re.I | re.S,
)
_TIME_COLS = ("timestamp", "time", "datetime", "date", "created", "created_at", "updated_at", "ts", "logged_at")
_SENDER_COLS = ("sender", "user", "username", "actor", "author", "from", "account", "name")


def looks_like_sql(text: str) -> bool:
    return bool(SQL_INDICATOR.search(text[:16_384]))


def _iter_statements(lines: Iterator[str]) -> Iterator[tuple[int, str]]:
    """Stream semicolon-terminated SQL statements while tracking starting 1-based line numbers."""
    buf: list[str] = []
    start_line = 0
    in_single = False
    in_double = False
    in_block_comment = False

    for lineno, raw_line in enumerate(lines, start=1):
        i = 0
        n = len(raw_line)
        cleaned: list[str] = []
        while i < n:
            ch = raw_line[i]
            nxt = raw_line[i + 1] if i + 1 < n else ""
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if not in_single and not in_double:
                if ch == "-" and nxt == "-":
                    break  # single-line SQL comment
                if ch == "/" and nxt == "*":
                    in_block_comment = True
                    i += 2
                    continue
                if ch == ";":
                    cleaned.append(" ")
                    chunk = "".join(cleaned)
                    if chunk.strip() and not start_line:
                        start_line = lineno
                    buf.append(chunk)
                    stmt = "".join(buf).strip()
                    if stmt:
                        yield start_line or lineno, stmt
                    buf = []
                    start_line = 0
                    cleaned = []
                    i += 1
                    continue
                if ch == "'":
                    in_single = True
                elif ch == '"':
                    in_double = True
            elif in_single:
                if ch == "'" and nxt == "'":
                    cleaned.append("''")
                    i += 2
                    continue
                if ch == "\\" and nxt:
                    cleaned.append(ch + nxt)
                    i += 2
                    continue
                if ch == "'":
                    in_single = False
            elif in_double:
                if ch == '"' and nxt == '"':
                    cleaned.append('""')
                    i += 2
                    continue
                if ch == '"':
                    in_double = False
            cleaned.append(ch)
            i += 1
        tail = "".join(cleaned)
        if tail.strip():
            if not start_line:
                start_line = lineno
            buf.append(tail + "\n")
    rem = "".join(buf).strip()
    if rem:
        yield start_line or 1, rem


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_s = False
    in_d = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_s:
            cur.append(ch)
            if ch == "'" and nxt == "'":
                cur.append(nxt)
                i += 2
                continue
            if ch == "\\" and nxt:
                cur.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_s = False
        elif in_d:
            cur.append(ch)
            if ch == '"':
                in_d = False
        else:
            if ch == "'":
                in_s = True
                cur.append(ch)
            elif ch == '"':
                in_d = True
                cur.append(ch)
            elif ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == sep and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _unquote(val: str) -> str:
    s = val.strip()
    if s.upper() == "NULL":
        return ""
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'").replace("\\'", "'")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def _parse_columns(body: str) -> list[str]:
    cols: list[str] = []
    skip_prefix = ("primary ", "foreign ", "unique ", "constraint ", "check ", "key ", "index ")
    for item in _split_top_level(body):
        low = item.lstrip().lower()
        if any(low.startswith(p) for p in skip_prefix):
            continue
        m = re.match(r"^[`\"'\[]?(\w+)[`\"'\]]?", item.strip())
        if m:
            cols.append(m.group(1))
    return cols


def _extract_tuples(values_sql: str) -> list[list[str]]:
    tuples: list[list[str]] = []
    i = 0
    n = len(values_sql)
    while i < n:
        if values_sql[i] == "(":
            depth = 1
            in_s = False
            in_d = False
            start = i + 1
            i += 1
            while i < n and depth > 0:
                ch = values_sql[i]
                nxt = values_sql[i + 1] if i + 1 < n else ""
                if in_s:
                    if ch == "'" and nxt == "'":
                        i += 2
                        continue
                    if ch == "\\" and nxt:
                        i += 2
                        continue
                    if ch == "'":
                        in_s = False
                elif in_d:
                    if ch == '"':
                        in_d = False
                else:
                    if ch == "'":
                        in_s = True
                    elif ch == '"':
                        in_d = True
                    elif ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                i += 1
            if depth == 0:
                inner = values_sql[start : i - 1]
                tuples.append([_unquote(v) for v in _split_top_level(inner)])
        else:
            i += 1
    return tuples


def _row_time(mapping: dict[str, str], text: str, ctx: ParseContext) -> NormalizedTime:
    lower = {k.lower(): v for k, v in mapping.items()}
    for col in _TIME_COLS:
        raw = lower.get(col, "").strip()
        if not raw:
            continue
        if is_epoch_ms(raw):
            return parse_epoch_ms(raw)
        t = parse_local(raw, TABLE_FORMATS, ctx.meta.timezone, ctx.meta.timezone_confirmed)
        if t.utc is not None:
            return t
    found = single_time(text, ctx.meta)
    return found if found is not None else from_aware(None, "")


def parse_sql(ctx: ParseContext) -> list[Event]:
    """Statically extract CREATE TABLE schemas and INSERT records from a .sql dump."""
    schemas: dict[str, list[str]] = {}
    row_counts: dict[str, int] = {}
    events: list[Event] = []

    with open_text(ctx.path) as f:
        for start_line, stmt in _iter_statements(f):
            if len(events) >= MAX_SQL_EVENTS:
                ctx.log.append(f"{ctx.display_name}: SQL record cap ({MAX_SQL_EVENTS}) reached; remaining statements omitted")
                break

            m_create = CREATE_TABLE_RE.match(stmt)
            if m_create:
                table = m_create.group(1)
                cols = _parse_columns(m_create.group(2))
                schemas[table.lower()] = cols
                events.append(
                    Event(
                        event_id=ctx.event_id(f"S{len(events) + 1}"),
                        case_id=ctx.case_id,
                        time_utc=None,
                        time_ist=None,
                        time_status="missing",
                        raw_time="",
                        source=SourceRef(
                            evidence_id=ctx.evidence_id,
                            file=ctx.display_name,
                            line=start_line,
                            segment=f"table {table} schema",
                        ),
                        source_kind="sql",
                        type="sql_schema",
                        sender="",
                        text=f"CREATE TABLE {table} ({', '.join(cols)})",
                        language="en",
                        meta={"table": table, "columns": cols, "statement": "CREATE TABLE"},
                        needs_review=False,
                    )
                )
                continue

            m_ins = INSERT_RE.match(stmt)
            if m_ins:
                table = m_ins.group(1)
                col_list_raw = m_ins.group(2)
                if col_list_raw:
                    cols = [re.sub(r"[`\"'\[\]]", "", c).strip() for c in col_list_raw.split(",") if c.strip()]
                else:
                    cols = schemas.get(table.lower(), [])
                for vals in _extract_tuples(m_ins.group(3)):
                    if len(events) >= MAX_SQL_EVENTS:
                        break
                    row_counts[table] = row_counts.get(table, 0) + 1
                    row_no = row_counts[table]
                    mapping = {
                        (cols[i] if i < len(cols) else f"col_{i + 1}"): vals[i]
                        for i in range(len(vals))
                    }
                    summary = f"{table}: " + ", ".join(f"{k}={v}" for k, v in mapping.items() if v != "")
                    t = _row_time(mapping, summary, ctx)
                    lower = {k.lower(): v for k, v in mapping.items()}
                    sender = next((lower[k] for k in _SENDER_COLS if lower.get(k)), "")
                    events.append(
                        Event(
                            event_id=ctx.event_id(f"R{len(events) + 1}"),
                            case_id=ctx.case_id,
                            time_utc=t.utc,
                            time_ist=t.ist,
                            time_status=t.status,
                            raw_time=t.raw,
                            source=SourceRef(
                                evidence_id=ctx.evidence_id,
                                file=ctx.display_name,
                                line=start_line,
                                row=row_no,
                                segment=f"table {table}",
                            ),
                            source_kind="sql",
                            type="sql_record",
                            sender=sender[:120],
                            text=summary[:2000],
                            language=detect_language(summary),
                            amount=parse_amount(summary),
                            meta={"table": table, "columns": list(mapping.keys())},
                            needs_review=t.status not in ("exact", "missing"),
                        )
                    )
    return events


def sql_preview(path: Path, max_chars: int = 30_000) -> dict[str, Any]:
    """Static summary + bounded text preview of a SQL dump (never executes SQL)."""
    tables: dict[str, list[str]] = {}
    insert_counts: dict[str, int] = {}
    with open_text(path) as f:
        for _line, stmt in _iter_statements(f):
            mc = CREATE_TABLE_RE.match(stmt)
            if mc:
                tables[mc.group(1)] = _parse_columns(mc.group(2))
            else:
                mi = INSERT_RE.match(stmt)
                if mi:
                    tbl = mi.group(1)
                    insert_counts[tbl] = insert_counts.get(tbl, 0) + len(_extract_tuples(mi.group(3)))
    raw = path.read_bytes().decode("utf-8-sig", errors="replace")
    return {
        "tables": tables,
        "insert_counts": insert_counts,
        "truncated": len(raw) > max_chars,
        "text": raw[:max_chars],
    }
