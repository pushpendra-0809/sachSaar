"""Read-only SQLite forensic reader (.sqlite, .sqlite3, .db).

Always validates the 16-byte SQLite 3 file magic header and opens databases using
``mode=ro&immutable=1`` with ``PRAGMA query_only = ON`` so original evidence files
are never modified (no journal/WAL writes). Large tables are streamed in batches
with bounded row caps.
"""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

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

SQLITE_MAGIC = b"SQLite format 3\x00"
BATCH_SIZE = 200
MAX_ROWS_PER_TABLE = 500
MAX_TOTAL_ROWS = 5000

_TIME_COLS = ("timestamp", "time", "datetime", "date", "created", "created_at", "updated_at", "ts", "date_sent", "logged_at")
_SENDER_COLS = ("sender", "user", "username", "actor", "author", "from", "address", "phone", "number", "account")


def is_sqlite_bytes(data: bytes) -> bool:
    return len(data) >= 16 and data[:16] == SQLITE_MAGIC


def validate_sqlite_bytes(data: bytes) -> None:
    if not is_sqlite_bytes(data):
        raise ValueError("The file does not have a valid SQLite 3 header.")
    # Quick structural check using an immutable read-only temp file so corrupt DBs are rejected early
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(data)
    try:
        conn = _open_readonly(tmp_path)
        try:
            conn.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 1").fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"The SQLite database appears corrupted or encrypted: {exc}") from exc
    finally:
        tmp_path.unlink(missing_ok=True)


def _open_readonly(path: Path) -> sqlite3.Connection:
    resolved = path.resolve().as_posix()
    uri = f"file:{quote(resolved, safe='/:')}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _cell_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (bytes, bytearray)):
        return f"<BLOB {len(val)} bytes>"
    return str(val).strip()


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


def parse_sqlite(ctx: ParseContext) -> list[Event]:
    """Stream tables, schemas, and bounded rows from a SQLite database read-only."""
    conn = _open_readonly(ctx.path)
    events: list[Event] = []
    total_rows = 0
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        for table in tables:
            quoted = _quote_ident(table)
            col_rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
            cols = [str(c[1]) for c in col_rows]
            col_types = [f"{c[1]} {c[2]}".strip() for c in col_rows]
            try:
                count = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
            except sqlite3.DatabaseError:
                count = 0

            events.append(
                Event(
                    event_id=ctx.event_id(f"T{len(events) + 1}"),
                    case_id=ctx.case_id,
                    time_utc=None,
                    time_ist=None,
                    time_status="missing",
                    raw_time="",
                    source=SourceRef(
                        evidence_id=ctx.evidence_id,
                        file=ctx.display_name,
                        segment=f"table {table} schema",
                    ),
                    source_kind="sqlite",
                    type="db_schema",
                    sender="",
                    text=f"Table {table} ({count:,} rows): {', '.join(col_types)}",
                    language="en",
                    meta={"table": table, "columns": cols, "row_count": count},
                    needs_review=False,
                )
            )

            if total_rows >= MAX_TOTAL_ROWS:
                continue

            cur = conn.execute(f"SELECT * FROM {quoted}")
            table_seen = 0
            while table_seen < MAX_ROWS_PER_TABLE and total_rows < MAX_TOTAL_ROWS:
                batch = cur.fetchmany(min(BATCH_SIZE, MAX_ROWS_PER_TABLE - table_seen, MAX_TOTAL_ROWS - total_rows))
                if not batch:
                    break
                for row in batch:
                    table_seen += 1
                    total_rows += 1
                    mapping = {cols[i]: _cell_str(row[i]) for i in range(min(len(cols), len(row)))}
                    summary = f"{table}: " + ", ".join(f"{k}={v}" for k, v in mapping.items() if v != "")
                    t = _row_time(mapping, summary, ctx)
                    lower = {k.lower(): v for k, v in mapping.items()}
                    sender = next((lower[k] for k in _SENDER_COLS if lower.get(k)), "")
                    events.append(
                        Event(
                            event_id=ctx.event_id(f"R{total_rows}"),
                            case_id=ctx.case_id,
                            time_utc=t.utc,
                            time_ist=t.ist,
                            time_status=t.status,
                            raw_time=t.raw,
                            source=SourceRef(
                                evidence_id=ctx.evidence_id,
                                file=ctx.display_name,
                                row=table_seen,
                                segment=f"table {table}",
                            ),
                            source_kind="sqlite",
                            type="db_record",
                            sender=sender[:120],
                            text=summary[:2000],
                            language=detect_language(summary),
                            amount=parse_amount(summary),
                            meta={"table": table, "columns": cols},
                            needs_review=t.status not in ("exact", "missing"),
                        )
                    )
            if count > table_seen:
                ctx.log.append(
                    f"{ctx.display_name} table '{table}': indexed first {table_seen} of {count} rows (bounded preview)"
                )
    finally:
        conn.close()
    return events


def sqlite_preview(path: Path, table: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Read-only paginated SQLite preview for the Source Viewer."""
    conn = _open_readonly(path)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        summary = []
        for tname in tables:
            q = _quote_ident(tname)
            cols = [f"{c[1]} ({c[2]})" if c[2] else str(c[1]) for c in conn.execute(f"PRAGMA table_info({q})").fetchall()]
            cnt = int(conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0])
            summary.append({"table": tname, "rows": cnt, "columns": cols})

        chosen = table if table in tables else (tables[0] if tables else None)
        headers: list[str] = []
        rows: list[list[str]] = []
        total = 0
        if chosen:
            q = _quote_ident(chosen)
            headers = [str(c[1]) for c in conn.execute(f"PRAGMA table_info({q})").fetchall()]
            total = int(conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0])
            fetched = conn.execute(f"SELECT * FROM {q} LIMIT ? OFFSET ?", (limit, offset)).fetchall()
            rows = [[_cell_str(v)[:200] for v in r] for r in fetched]
        return {
            "tables": summary,
            "selected_table": chosen,
            "headers": headers,
            "rows": rows,
            "total_rows": total,
            "limit": limit,
            "offset": offset,
        }
    finally:
        conn.close()
