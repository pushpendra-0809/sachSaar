"""Photos and screenshots: the camera's own time (EXIF), and the text in the picture.

look() does the slow work and returns plain data, which is cached. to_event() turns it into the event.
"""
from __future__ import annotations

import re
import warnings
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from modules.ingestion.readers import ocr
from modules.ingestion.readers.common import ParseContext, detect_language, parse_amount
from modules.ingestion.readers.written_time import single_time
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import NormalizedTime, from_aware, parse_local

EXIF_FORMAT = ["%Y:%m:%d %H:%M:%S"]
TAKEN, DIGITIZED, OFFSET, OFFSET_DIGITIZED = 36867, 36868, 36881, 36882
SURE = 0.5  # a time in a picture is used only when its line was read at least this surely; Vision gives 0.3, 0.5 or 1.0
NAME_DATE = re.compile(r"(?<!\d)(20\d{2})[-_]?(0[1-9]|1[0-2])[-_]?([0-3]\d)(?!\d)")
VERSION = f"image-1/{ocr.VERSION}"


def look(path: Path, read_text: bool = True) -> dict:
    found: dict = {"width": 0, "height": 0, "taken": "", "offset": "", "camera": "", "gps": None, "lines": [], "read": read_text and ocr.available()}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as im:
                found["width"], found["height"] = im.size
                exif = im.getexif()
                more = exif.get_ifd(0x8769)
                gps = exif.get_ifd(0x8825)
                turned = exif.get(274, 1) in (5, 6, 7, 8)
                original = more.get(TAKEN)
                found |= {"taken": str(original or more.get(DIGITIZED) or "").strip("\x00 "),
                          "offset": str(more.get(OFFSET if original else OFFSET_DIGITIZED) or "").strip("\x00 "),
                          "camera": " ".join(str(exif.get(t, "")).strip("\x00 ") for t in (271, 272)).strip(), "gps": _gps(gps)}
    except UnidentifiedImageError:
        found |= _apple_properties(path)  # HEIC and others Pillow cannot open
        turned = False
    w, h = (found["height"], found["width"]) if turned else (found["width"], found["height"])
    if found["read"]:
        found["lines"] = ocr.read(path, w, h)
    return found


def _gps(ifd: dict) -> list[float] | None:
    try:
        deg = lambda v, ref: (float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600) * (-1 if ref in ("S", "W") else 1)
        return [round(deg(ifd[2], ifd[1]), 6), round(deg(ifd[4], ifd[3]), 6)]
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        return None


def _apple_properties(path: Path) -> dict:
    try:
        import Quartz
        from Foundation import NSURL
    except ImportError as err:
        raise ValueError("this kind of image cannot be opened on this computer") from err
    src = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    props = Quartz.CGImageSourceCopyPropertiesAtIndex(src, 0, None) if src else None
    if not props:
        raise ValueError("not a readable image")
    exif, tiff = props.get("{Exif}") or {}, props.get("{TIFF}") or {}
    return {"width": int(props.get("PixelWidth", 0)), "height": int(props.get("PixelHeight", 0)),
            "taken": str(exif.get("DateTimeOriginal") or exif.get("DateTimeDigitized") or ""),
            "offset": str(exif.get("OffsetTimeOriginal") or ""),
            "camera": f"{tiff.get('Make', '')} {tiff.get('Model', '')}".strip()}


def exif_time(found: dict, ctx: ParseContext) -> NormalizedTime:
    """Exact only when the camera wrote its offset, or the case notes confirm the device's zone."""
    raw = found["taken"]
    if re.fullmatch(r"[+-]\d{2}:\d{2}", found["offset"]) and len(raw) == 19:
        t = parse_local(f"{raw[:10].replace(':', '-')} {raw[11:]}{found['offset']}", [], "UTC")
        if t.utc:
            return NormalizedTime(f"{raw} {found['offset']}", t.utc, t.ist, t.status)
    return parse_local(raw, EXIF_FORMAT, ctx.meta.timezone, ctx.meta.timezone_confirmed)


def to_event(ctx: ParseContext, found: dict) -> Event:
    lines = found["lines"]
    text = "\n".join(r["text"] for r in lines)
    t, clock = exif_time(found, ctx), "EXIF, the camera's clock"
    if t.utc is None:
        sure = "\n".join(r["text"] for r in lines if r["confidence"] >= SURE)
        written = single_time(sure, ctx.meta)
        if written:  # read from the picture: never better than "assumed"
            t, clock = NormalizedTime(written.raw, written.utc, written.ist, "assumed"), "written in the picture"
    meta: dict = {"image_size": [found["width"], found["height"]]}
    if t.utc:
        meta |= {"time_kind": "recorded", "time_from": clock}
    else:
        t = from_aware(None, found["taken"])
        hint = NAME_DATE.search(Path(ctx.display_name).name)
        if hint:
            meta["date_in_file_name"] = "-".join(hint.groups())  # a hint for the reviewer, never used as the time
    if found.get("camera"):
        meta["camera"] = found["camera"]
    if found.get("gps"):
        meta["gps"] = found["gps"]
    if lines:
        meta |= {"extraction_confidence": round(sum(r["confidence"] for r in lines) / len(lines), 2), "lines": lines}
    else:
        meta["text_status"] = "no text found" if found["read"] else ("text not read yet: macOS's text recognition was not working" if ocr.available()
                                                                               else "text not read: no text recognition on this computer")
    segment = f"image {found['width']}x{found['height']}" + (f", text at {ocr.area(lines)}" if lines else "")
    return Event(event_id=ctx.event_id("I1"), case_id=ctx.case_id, time_utc=t.utc, time_ist=t.ist, time_status=t.status,
                 raw_time=t.raw, source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment=segment),
                 source_kind="image", type="image_text" if lines else "photo", text=text, language=detect_language(text),
                 amount=parse_amount(text), meta=meta, needs_review=t.status != "exact")
