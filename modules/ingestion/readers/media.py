"""Sound and moving pictures, a few minutes at a time.

A two hour recording is never decoded into memory at once: audio comes as pieces of about five minutes, cut at the
quietest moment so that a word is not split, and video as single frames. Every position is counted from the start
of the file as a player shows it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

import av
import numpy as np

RATE = 16_000
PIECE_S = 300
LOOK_BACK_S = 15   # the cut is made at the quietest moment in the last seconds of a piece
QUIET_DB = -50.0   # below this a stretch is called silence; above it, sound in which no speech was found
VAD = {"threshold": 0.2, "min_silence_duration_ms": 300, "speech_pad_ms": 300}  # low: a doubtful stretch is transcribed
JOIN_S, WINDOW_S = 2.0, 28.0  # speech with shorter pauses than this is heard together, up to what Whisper hears at once
SHORTEST_SKIP_S = 0.5
VERSION = f"audio-2/{PIECE_S}/{'-'.join(map(str, VAD.values()))}"


@dataclass(frozen=True)
class MediaInfo:
    seconds: float
    has_audio: bool
    has_video: bool
    created: Optional[str] = None  # the container's own creation time


def media_info(path: Path) -> MediaInfo:
    with av.open(str(path)) as c:
        video = [s for s in c.streams.video if not (s.disposition & av.stream.Disposition.attached_pic)]  # cover art is not video
        seconds = c.duration / av.time_base if c.duration else 0.0
        return MediaInfo(seconds, bool(c.streams.audio), bool(video), _created({**c.metadata, **{k: v for s in c.streams for k, v in s.metadata.items()}}))


def _created(tags: dict) -> Optional[str]:
    for key in ("com.apple.quicktime.creationdate", "creation_time"):
        raw = tags.get(key)
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
        except ValueError:
            continue
        if moment and moment.year >= 2000:  # an unset clock is written as 1904 or 1970
            return raw
    return None


# ---- sound -------------------------------------------------------------------------------------------------------

def decode_audio(path: Path, bad: Optional[list] = None) -> Iterator[np.ndarray]:
    """16 kHz mono from the start of the file. A gap in the file's own clock becomes silence, so positions stay true."""
    with av.open(str(path)) as c:
        stream = c.streams.audio[0]
        stream.thread_type = "AUTO"
        origin = (c.start_time or 0) / av.time_base
        resample = av.AudioResampler(format="flt", layout="mono", rate=RATE)
        made = 0
        for packet in c.demux(stream):
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                if bad is not None:
                    bad.append(float(packet.pts * packet.time_base) - origin if packet.pts is not None else None)
                continue
            for frame in frames:
                if frame.time is not None:
                    gap = int((frame.time - origin) * RATE) - made
                    while gap > RATE // 5:
                        block = min(gap, RATE * 60)
                        made, gap = made + block, gap - block
                        yield np.zeros(block, np.float32)
                for out in resample.resample(frame):
                    block = out.to_ndarray().reshape(-1).astype(np.float32, copy=False)
                    made += len(block)
                    yield block
        for out in resample.resample(None):
            yield out.to_ndarray().reshape(-1).astype(np.float32, copy=False)


@dataclass
class Piece:
    start: int  # samples from the beginning of the file
    audio: np.ndarray
    last: bool

    @property
    def end(self) -> int:
        return self.start + len(self.audio)


def audio_pieces(path: Path, start: int = 0, bad: Optional[list] = None) -> Iterator[Piece]:
    """Pieces from sample `start` on. Going on from where an earlier piece ended gives the same pieces as one full run."""
    held: list[np.ndarray] = []
    size, passed, at = 0, 0, start
    want = PIECE_S * RATE
    for block in decode_audio(path, bad):
        if passed < start:
            cut = min(len(block), start - passed)
            passed += cut
            block = block[cut:]
            if not len(block):
                continue
        held.append(block)
        size += len(block)
        while size > want:
            whole = np.concatenate(held)
            cut = _quietest(whole[:want])
            yield Piece(at, whole[:cut], False)
            at += cut
            held = [whole[cut:].copy()]
            size = len(held[0])
    yield Piece(at, np.concatenate(held) if held else np.zeros(0, np.float32), True)


def _quietest(audio: np.ndarray) -> int:
    step = RATE // 5
    tail = audio[-LOOK_BACK_S * RATE:]
    n = len(tail) // step
    loud = np.square(tail[:n * step]).reshape(n, step).mean(axis=1)
    return len(audio) - len(tail) + int(loud.argmin()) * step + step // 2


def level_db(audio: np.ndarray) -> float:
    power = float(np.square(audio).mean()) if len(audio) else 0.0
    return round(max(-120.0, 10 * np.log10(power + 1e-12)), 1)


def speech(audio: np.ndarray) -> tuple[list[tuple[int, int]], list[tuple[int, int, str, float]]]:
    """(stretches to transcribe, stretches left out with why and how loud they are), in samples.

    Stretches start and end in a pause: cutting anywhere else made twice as many mistakes.
    """
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    if not len(audio):
        return [], []
    keep: list[tuple[int, int]] = []
    for s in get_speech_timestamps(audio, VadOptions(**VAD)):
        if keep and s["start"] - keep[-1][1] < JOIN_S * RATE and s["end"] - keep[-1][0] <= WINDOW_S * RATE:
            keep[-1] = (keep[-1][0], s["end"])
        else:
            keep.append((s["start"], s["end"]))
    left_out, at = [], 0
    for s, e in [*keep, (len(audio), len(audio))]:
        if s - at >= SHORTEST_SKIP_S * RATE:
            db = level_db(audio[at:s])
            left_out.append((at, s, "silence" if db < QUIET_DB else "sound, but no speech found", db))
        at = max(at, e)
    return keep, left_out


# ---- pictures ----------------------------------------------------------------------------------------------------

THUMB = (160, 90)
CHANGED_BY, CHANGED_PART = 10, 0.003  # changed: 0.3% of the small picture moved by 10 of 255 levels, about one new chat bubble
EVERY_S = 1.0           # how often a video with rare key frames is looked at
KEY_GAP_S = 2.5         # key frames alone are enough when they are never further apart than this
SCENE_VERSION = f"scene-1/{CHANGED_BY}/{CHANGED_PART}/{EVERY_S}"


@dataclass
class Scene:
    t: float
    picture: object  # PIL image
    changed: bool


@dataclass
class VideoPlan:
    key_frames_only: bool
    longest_gap: float = 0.0
    notes: list[str] = field(default_factory=list)


def video_plan(path: Path) -> VideoPlan:
    """Reads packet headers only: how far apart are the frames that can be decoded on their own?"""
    with av.open(str(path)) as c:
        stream = c.streams.video[0]
        keys = sorted(float(p.pts * p.time_base) for p in c.demux(stream) if p.is_keyframe and p.pts is not None)
        ends = [*keys[1:], (c.duration or 0) / av.time_base + (c.start_time or 0) / av.time_base]
    gap = max((b - a for a, b in zip(keys, ends)), default=float("inf"))
    return VideoPlan(gap <= KEY_GAP_S, gap)


def frames(path: Path, plan: VideoPlan, start: float) -> Iterator[tuple[float, "av.VideoFrame"]]:
    """(seconds, frame) from `start` on, about one a second at most."""
    with av.open(str(path)) as c:
        stream = c.streams.video[0]
        stream.thread_type = "AUTO"
        if plan.key_frames_only:
            stream.codec_context.skip_frame = "NONKEY"
        origin = (c.start_time or 0) / av.time_base
        if start > 0:
            c.seek(int((start + origin) * av.time_base), backward=True)
        last = -1.0
        for packet in c.demux(stream):
            try:
                got = packet.decode()
            except av.error.InvalidDataError:
                continue
            for frame in got:
                if frame.time is None:
                    continue
                t = frame.time - origin
                if t + 1e-3 < start or (last >= 0 and t - last < EVERY_S - 0.05):
                    continue
                last = t
                yield max(0.0, t), frame


def small(frame: "av.VideoFrame") -> np.ndarray:
    return frame.reformat(width=THUMB[0], height=THUMB[1], format="gray").to_ndarray().astype(np.int16)


def scene_changed(before: Optional[np.ndarray], now: np.ndarray) -> bool:
    return before is None or float((np.abs(now - before) > CHANGED_BY).mean()) >= CHANGED_PART


def picture(frame: "av.VideoFrame"):
    image = frame.to_image()
    turn = int(getattr(frame, "rotation", 0) or 0)
    return image.rotate(turn, expand=True) if turn else image


# ---- for the source viewer ----------------------------------------------------------------------------------------

def clip(path: Path, start: float, end: float, pad: float = 3.0) -> bytes:
    """A few seconds of sound around an event as WAV, so that a long recording is never loaded to play one line."""
    import io
    import wave

    first, last = max(0.0, start - pad), min(end, start + 60) + pad
    out = []
    with av.open(str(path)) as c:
        stream = c.streams.audio[0]
        origin = (c.start_time or 0) / av.time_base
        c.seek(int((max(0.0, first - 2) + origin) * av.time_base), backward=True)
        resample = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        for frame in c.decode(stream):
            t = (frame.time or 0) - origin
            if t > last:
                break
            if t >= first:
                out += [r.to_ndarray().reshape(-1) for r in resample.resample(frame)]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.concatenate(out).tobytes() if out else b"")
    return buf.getvalue()


def frame_at(path: Path, t: float):
    """The picture shown at t seconds."""
    with av.open(str(path)) as c:
        stream = c.streams.video[0]
        origin = (c.start_time or 0) / av.time_base
        c.seek(int((max(0.0, t) + origin) * av.time_base), backward=True)
        best = None
        for frame in c.decode(stream):
            if frame.time is None:
                continue
            if best is not None and frame.time - origin > t + 1e-3:
                break
            best = frame
        return picture(best) if best is not None else None
