"""Text in pictures, read on this computer by macOS (Vision). Hindi and English. Nothing leaves the machine.

On a computer without it, available() is False: files are still listed and dated, and marked "text not read".

The reading is done by a helper process that is replaced when it fails. macOS itself can also stop reading for a while
(seen on a Mac with a nearly full disk, where the system could not prepare its model): then every picture fails after
about 40 seconds. Down says so once, and at once for the pictures after it, so that a case does not wait for hours.
"""
from __future__ import annotations

import atexit
import io
import os
import pickle
import select
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Optional, Union

LANGUAGES = ["hi-IN", "en-US"]
LOWEST = 0.3  # lines Vision itself is less sure of than this are dropped
VERSION = "vision-accurate-hi-en-1"
DOWN = "text recognition is not working on this Mac at the moment; free some disk space or restart the Mac, then resume"
TRIES = 2
FRESH_AFTER = 300  # pictures
WAIT_S = 90
REST_S = 600  # how long to leave it alone once macOS does not answer
ROOT = Path(__file__).resolve().parents[3]
HELPER = [sys.executable, "-m", "modules.ingestion.readers.ocr"]  # this file, run as a program of its own

_helper: Optional[subprocess.Popen] = None
_done = 0
_down_until = 0.0


class Down(RuntimeError):
    """macOS reads no picture at all at the moment."""


def _tesseract_available() -> bool:
    try:
        import shutil
        import pytesseract  # noqa: F401

        return bool(shutil.which("tesseract"))
    except ImportError:
        return False


def _vision_available() -> bool:
    try:
        import Vision  # noqa: F401
        import objc  # noqa: F401
        return True
    except ImportError:
        return False


@lru_cache(maxsize=1)
def available() -> bool:
    return _vision_available() or _tesseract_available()


def _read_tesseract(source: Union[Path, "Image.Image"]) -> list[dict]:
    import pytesseract
    from PIL import Image

    img = Image.open(source) if isinstance(source, Path) else source
    text = pytesseract.image_to_string(img)
    out = []
    for ln in text.splitlines():
        cleaned = ln.strip()
        if cleaned:
            out.append({"text": cleaned, "confidence": 0.75, "box": [0, 0, img.width, img.height]})
    return out


def read(source: Union[Path, "Image.Image"], width: int, height: int) -> list[dict]:
    """[{text, confidence, box: [x, y, width, height] in pixels from the top left}], top to bottom."""
    global _down_until
    if time.time() < _down_until:
        raise Down(DOWN)
    if _tesseract_available() and not _vision_available():
        return _read_tesseract(source)
    if isinstance(source, Path):
        given: Union[str, bytes] = str(source)
    else:
        buf = io.BytesIO()
        source.convert("RGB").save(buf, "JPEG", quality=92)
        given = buf.getvalue()
    for left in reversed(range(TRIES)):
        try:
            return _ask(given, width, height)
        except (RuntimeError, OSError, EOFError, pickle.UnpicklingError) as err:
            close()
            if not left:
                if not _reads_anything():
                    _down_until = time.time() + REST_S
                    raise Down(DOWN) from err
                raise RuntimeError(f"text recognition failed {TRIES} times: {err or err.__class__.__name__}") from err
    return []


def _reads_anything() -> bool:
    """Is it this picture, or every picture? Tried on a plain one of our own."""
    from PIL import Image, ImageDraw

    image, buf = Image.new("RGB", (400, 120), "white"), io.BytesIO()
    ImageDraw.Draw(image).text((20, 40), "SACHSAAR 123", fill="black")
    image.save(buf, "JPEG")
    try:
        _ask(buf.getvalue(), 400, 120)
        return True
    except (RuntimeError, OSError, EOFError, pickle.UnpicklingError):
        close()
        return False


def try_again() -> None:
    """Forget that it was down."""
    global _down_until
    _down_until = 0.0


def _load_with_timeout(pipe, timeout_s: float):
    """Read one pickled response from a helper pipe with a cross-platform timeout."""
    if os.name != "nt":
        if not select.select([pipe], [], [], timeout_s)[0]:
            raise RuntimeError(f"no answer in {timeout_s} s")
        return pickle.load(pipe)

    result: dict[str, object] = {}

    def _reader() -> None:
        try:
            result["value"] = pickle.load(pipe)
        except BaseException as exc:  # propagate EOFError, OSError, UnpicklingError
            result["error"] = exc

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    thread.join(timeout=timeout_s)
    if thread.is_alive():
        raise RuntimeError(f"no answer in {timeout_s} s")
    if "error" in result:
        raise result["error"]  # type: ignore[misc]
    return result["value"]


def _ask(given: Union[str, bytes], width: int, height: int) -> list[dict]:
    global _helper, _done
    if _helper is not None and _done >= FRESH_AFTER:
        close()
    if _helper is None:
        _helper, _done = subprocess.Popen(HELPER, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL), 0
    pickle.dump((given, width, height), _helper.stdin)
    _helper.stdin.flush()
    ok, answer = _load_with_timeout(_helper.stdout, WAIT_S)
    if not ok:
        raise RuntimeError(answer)
    _done += 1
    return answer


def close() -> None:
    global _helper
    if _helper is not None:
        _helper.kill()
        _helper.wait()
        for pipe in (_helper.stdin, _helper.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        _helper = None


atexit.register(close)


def _serve() -> None:
    """The helper: a picture in, its lines out, until the other side is gone. A worker that is killed ends it too."""
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # anything Apple's code prints must not get between the answers
    while True:
        try:
            given = pickle.load(sys.stdin.buffer)
        except EOFError:
            return
        try:
            reply = (True, _read(*given))
        except Exception as err:
            reply = (False, str(err))
        pickle.dump(reply, answers)
        answers.flush()


def _read(source: Union[str, bytes], width: int, height: int) -> list[dict]:
    import objc
    import Vision
    from Foundation import NSURL, NSData

    with objc.autorelease_pool():
        if isinstance(source, str):
            handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(source), None)
        else:
            data = NSData.dataWithBytes_length_(source, len(source))
            handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(LANGUAGES)
        request.setUsesLanguageCorrection_(False)  # correction changes UPI IDs and reference numbers
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"text recognition failed: {error}")
        out = []
        for seen in request.results() or []:
            best = seen.topCandidates_(1)
            if not best or best[0].confidence() < LOWEST:
                continue
            b = seen.boundingBox()
            out.append({"text": str(best[0].string()), "confidence": round(float(best[0].confidence()), 2),
                        "box": [round(b.origin.x * width), round((1 - b.origin.y - b.size.height) * height),
                                round(b.size.width * width), round(b.size.height * height)]})
    return sorted(out, key=lambda r: (r["box"][1], r["box"][0]))


def area(lines: list[dict]) -> str:
    """The smallest box around all the lines, as text for a source pointer."""
    x = min(r["box"][0] for r in lines)
    y = min(r["box"][1] for r in lines)
    right = max(r["box"][0] + r["box"][2] for r in lines)
    low = max(r["box"][1] + r["box"][3] for r in lines)
    return f"x={x} y={y} w={right - x} h={low - y} px"


if __name__ == "__main__":
    _serve()
