"""Secure XML evidence parser using defusedxml (blocks XXE, DTD, and entity expansion)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException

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

MAX_XML_EVENTS = 5000
_TIME_KEYS = ("timestamp", "time", "datetime", "date", "created", "created_at", "updated_at", "ts", "occurred_at")
_SENDER_KEYS = ("sender", "user", "actor", "author", "from", "source", "account", "name")


class UnsafeXmlError(ValueError):
    """Raised when XML contains unsafe DTD/XXE constructs or cannot be parsed."""


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def validate_xml_bytes(data: bytes) -> None:
    """Parse XML strictly with defusedxml to block XXE, DTD, and billion-laughs attacks."""
    if not data.strip():
        raise UnsafeXmlError("The XML file is empty.")
    try:
        DefusedET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException as exc:
        raise UnsafeXmlError(f"Unsafe XML construct blocked (DTD/XXE/entity expansion): {exc}") from exc
    except Exception as exc:
        raise UnsafeXmlError(f"The XML file is malformed or unreadable: {exc}") from exc


def _parse_time_value(raw: str, ctx: ParseContext) -> NormalizedTime:
    s = (raw or "").strip()
    if not s:
        return from_aware(None, "")
    if is_epoch_ms(s):
        return parse_epoch_ms(s)
    t = parse_local(s, TABLE_FORMATS, ctx.meta.timezone, ctx.meta.timezone_confirmed)
    if t.utc is not None:
        return t
    found = single_time(s, ctx.meta)
    return found if found is not None else from_aware(None, s)


def _flatten_element(el) -> tuple[dict[str, str], str]:
    attrs = {_strip_ns(k): str(v).strip() for k, v in el.attrib.items() if str(v).strip()}
    fields: dict[str, str] = dict(attrs)
    parts: list[str] = []
    if attrs:
        parts.append(" ".join(f"{k}={v}" for k, v in attrs.items()))
    direct_text = (el.text or "").strip()
    if direct_text:
        parts.append(direct_text)
    for child in list(el):
        cname = _strip_ns(child.tag)
        ctext = " ".join("".join(child.itertext()).split()).strip()
        if ctext:
            fields.setdefault(cname.lower(), ctext)
            parts.append(f"{cname}: {ctext}")
        for ak, av in child.attrib.items():
            av_s = str(av).strip()
            if av_s:
                fields.setdefault(f"{cname.lower()}.{_strip_ns(ak).lower()}", av_s)
    return fields, " | ".join(parts)


def parse_xml(ctx: ParseContext) -> list[Event]:
    """Parse structured XML elements and attributes securely without external entity resolution."""
    data = ctx.path.read_bytes()
    try:
        root = DefusedET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException as exc:
        raise UnsafeXmlError(f"Unsafe XML blocked (DTD/XXE): {exc}") from exc

    root_tag = _strip_ns(root.tag)
    children = list(root)
    events: list[Event] = []

    if not children:
        fields, summary = _flatten_element(root)
        t = _extract_time(fields, summary, ctx)
        events.append(
            Event(
                event_id=ctx.event_id("X1"),
                case_id=ctx.case_id,
                time_utc=t.utc,
                time_ist=t.ist,
                time_status=t.status,
                raw_time=t.raw,
                source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment=f"/{root_tag}"),
                source_kind="xml",
                type="xml_record",
                sender=_extract_sender(fields),
                text=summary or f"<{root_tag} />",
                language=detect_language(summary),
                amount=parse_amount(summary),
                meta={"xml_path": f"/{root_tag}", "tag": root_tag, "attributes": dict(root.attrib)},
                needs_review=t.status not in ("exact", "missing"),
            )
        )
        return events

    # Unwrap single container wrapper (e.g., <export><records><record>...</record></records></export>)
    records_parent_path = f"/{root_tag}"
    record_nodes = children
    if len(children) == 1 and len(list(children[0])) > 1:
        records_parent_path = f"/{root_tag}/{_strip_ns(children[0].tag)}"
        record_nodes = list(children[0])

    tag_counts: dict[str, int] = {}
    for idx, node in enumerate(record_nodes, start=1):
        if len(events) >= MAX_XML_EVENTS:
            ctx.log.append(f"{ctx.display_name}: XML record cap ({MAX_XML_EVENTS}) reached; remaining elements omitted")
            break
        tag = _strip_ns(node.tag)
        tag_counts[tag] = tag_counts.get(tag, 0) + 1
        xpath = f"{records_parent_path}/{tag}[{tag_counts[tag]}]"
        fields, summary = _flatten_element(node)
        if not summary:
            continue
        t = _extract_time(fields, summary, ctx)
        events.append(
            Event(
                event_id=ctx.event_id(f"X{idx}"),
                case_id=ctx.case_id,
                time_utc=t.utc,
                time_ist=t.ist,
                time_status=t.status,
                raw_time=t.raw,
                source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment=xpath),
                source_kind="xml",
                type="xml_record",
                sender=_extract_sender(fields),
                text=summary[:2000],
                language=detect_language(summary),
                amount=parse_amount(summary),
                meta={
                    "xml_path": xpath,
                    "tag": tag,
                    **({"attributes": dict(node.attrib)} if node.attrib else {}),
                },
                needs_review=t.status not in ("exact", "missing"),
            )
        )
    return events


def _extract_time(fields: dict[str, str], summary: str, ctx: ParseContext) -> NormalizedTime:
    lowered = {k.lower(): v for k, v in fields.items()}
    for key in _TIME_KEYS:
        if key in lowered and lowered[key]:
            t = _parse_time_value(lowered[key], ctx)
            if t.utc is not None:
                return t
    found = single_time(summary, ctx.meta)
    return found if found is not None else from_aware(None, "")


def _extract_sender(fields: dict[str, str]) -> str:
    lowered = {k.lower(): v for k, v in fields.items()}
    for key in _SENDER_KEYS:
        if key in lowered and lowered[key]:
            return lowered[key][:120]
    return ""


def xml_preview(path: Path, max_chars: int = 30_000) -> dict[str, Any]:
    """Safe bounded XML structural preview for Source Viewer."""
    data = path.read_bytes()
    root = DefusedET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    child_tags: dict[str, int] = {}
    for ch in list(root):
        t = _strip_ns(ch.tag)
        child_tags[t] = child_tags.get(t, 0) + 1
    raw_text = data.decode("utf-8-sig", errors="replace")
    return {
        "root_tag": _strip_ns(root.tag),
        "child_tag_counts": child_tags,
        "truncated": len(raw_text) > max_chars,
        "text": raw_text[:max_chars],
    }
