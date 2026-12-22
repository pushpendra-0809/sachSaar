"""Make a large SYNTHETIC case with an answer key, to test the large-case path at its real size. macOS only (voices).

    python tests/make_large_case.py FOLDER --gb 5.2 --speech-hours 4

FOLDER/evidence is the case; FOLDER/truth.json is the answer key and is never given to the engine. People, numbers,
banks and UPI IDs are invented (@demoupi). Speech is read by the computer's own voices: it is clearer than a real call,
so speech results on this case say nothing about real recordings.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HOLDER, FRIEND, CALLER = "Meena Gupta", "Kavya Rao", "Insp Rathore"
DAY0 = datetime(2026, 1, 5)
CITIES = {"दिल्ली": "Delhi", "मुंबई": "Mumbai", "पुणे": "Pune", "जयपुर": "Jaipur", "लखनऊ": "Lucknow"}
AMOUNTS = {"दो हजार": 2000, "पाँच हजार": 5000, "दस हजार": 10000, "पच्चीस हजार": 25000, "पचास हजार": 50000, "एक लाख": 100000}
# (voice, sentence). {c} a city, {a} an amount, {o} an OTP. Hindi, Hindi with English words, and Indian English.
LINES = [
    ("Lekha", "नमस्ते, मैं {c} साइबर सेल से बोल रहा हूँ।"), ("Lekha", "आपके आधार से एक पार्सल {c} में पकड़ा गया है।"),
    ("Lekha", "वेरिफिकेशन के लिए {a} रुपये ट्रांसफर करना होगा।"), ("Lekha", "आपका बैंक अकाउंट आज ब्लॉक हो जाएगा।"),
    ("Lekha", "मैडम, कॉल मत काटना, आप डिजिटल अरेस्ट में हैं।"), ("Lekha", "मैंने कोई पार्सल नहीं भेजा है।"),
    ("Lekha", "अभी {a} रुपये भेज दिए हैं, आप चेक कर लीजिए।"), ("Lekha", "मैं अभी {c} में हूँ, कल वापस आऊँगी।"),
    ("Lekha", "ओटीपी बताइए, जल्दी कीजिए।"), ("Lekha", "ओटीपी है {o}।"), ("Lekha", "किसी को मत बताना, यह गोपनीय है।"),
    ("Lekha", "पेमेंट के लिए क्यूआर कोड भेजा है, उसे स्कैन कीजिए।"), ("Lekha", "मुझे सोचने के लिए थोड़ा समय चाहिए।"),
    ("Lekha", "आपकी नौकरी पक्की है, बस रजिस्ट्रेशन फीस {a} रुपये है।"), ("Lekha", "मेरे खाते से {a} रुपये कट गए हैं।"),
    ("Rishi", "Sir, please share the one time password to stop this transaction."), ("Rishi", "I am calling from the bank head office in {c}."),
    ("Rishi", "Your account will be blocked today if you do not verify."), ("Rishi", "I have not received any money from you."),
    ("Aman", "The courier is on hold at {c} airport."), ("Aman", "Please do not disconnect the call, madam."),
    ("Aman", "I will call my son and ask him about this."),
]
CHATTER = ["ok", "theek hai", "good morning", "kaise ho", "lunch ho gaya", "movie dekhi kya", "haan sahi hai", "photo bhejna party ki", "meeting postponed",
           "happy birthday", "जी बिलकुल", "अच्छा ठीक है", "traffic bahut hai yaar", "see you soon", "dhanyavaad", "kitab mil gayi", "class ka time kya hai"]


def english(text: str) -> str:
    for hi, en in CITIES.items():
        text = text.replace(hi, en)
    return text


def voices(work: Path, rng: random.Random, count: int) -> list[dict]:
    made = []
    for n in range(count):
        voice, line = LINES[n % len(LINES)]
        city, amount, otp = rng.choice(list(CITIES)), rng.choice(list(AMOUNTS)), "".join(rng.choices("123456789", k=6))
        text = line.format(c=city, a=amount, o=" ".join(otp))
        text, rate = english(text) if voice != "Lekha" else text, rng.randint(150, 200)
        name = hashlib.sha256(f"{voice}|{rate}|{text}".encode()).hexdigest()[:16]  # named by what is said, so a reused file is the right one
        made.append({"file": str(work / f"{name}.wav"), "voice": voice, "text": text, "rate": rate,
                     "city": CITIES[city] if "{c}" in line else None, "amount": AMOUNTS[amount] if "{a}" in line else None, "otp": otp if "{o}" in line else None})

    def say(m: dict) -> None:
        if not Path(m["file"]).exists():
            subprocess.run(["say", "-v", m["voice"], "-r", str(m["rate"]), "-o", m["file"], "--data-format=LEI16@16000", m["text"]], check=True)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(say, made))
    return made


def load(path: str) -> np.ndarray:
    with wave.open(path) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    loud = np.flatnonzero(np.abs(x) > .01)
    return x[loud[0]:loud[-1] + 1] if len(loud) else x


def call(rng: random.Random, said: list[dict], seconds: float) -> tuple[np.ndarray, list[dict]]:
    """A phone call at 16 kHz: narrow band, line noise, short pauses, and now and then a long silence."""
    out, truth, at = np.zeros(int(seconds * 16000), np.float32), [], int(16000 * 1.5)
    while True:
        s = rng.choice(said)
        x = load(s["file"])
        if at + len(x) + 16000 > len(out):
            break
        x = np.convolve(x, np.array([-.15, -.2, 1, -.2, -.15], np.float32), "same") * rng.uniform(.4, .9)
        out[at:at + len(x)] = x
        truth.append({"start": round(at / 16000, 2), "end": round((at + len(x)) / 16000, 2), **{k: s[k] for k in ("text", "city", "amount", "otp", "voice")}})
        at += len(x) + int(16000 * (rng.uniform(20, 50) if rng.random() < .04 else rng.uniform(.4, 2.2)))
    noise = np.random.default_rng(rng.randrange(1 << 30)).normal(0, .0012, len(out)).astype(np.float32)
    return np.clip(out + noise, -1, 1), truth


def save_wav(path: Path, x: np.ndarray, times: int) -> None:
    """`times` copies of each sample and two channels: a plain 48 kHz stereo recorder when times is 3."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000 * times)
        for i in range(0, len(x), 160000):
            w.writeframes(np.repeat((x[i:i + 160000] * 32767).astype("<i2"), times * 2).tobytes())


def save_m4a(path: Path, x: np.ndarray, created: str) -> None:
    with av.open(str(path), "w", format="mp4", options={"movflags": "use_metadata_tags"}) as c:
        if created:
            c.metadata["creation_time"] = created
        s = c.add_stream("aac", rate=16000)
        s.layout, s.bit_rate = "mono", 48000
        put_audio(c, s, x)


def put_audio(c, s, x: np.ndarray) -> None:
    for i in range(0, len(x), 1024):
        f = av.AudioFrame.from_ndarray(x[None, i:i + 1024], "fltp", "mono")
        f.rate, f.pts = 16000, i
        c.mux(s.encode(f))
    c.mux(s.encode(None))


def font(size: int):
    return ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", size)


def screen(w: int, h: int, title: str, lines: list[str], size: int) -> Image.Image:
    im = Image.new("RGB", (w, h), (238, 240, 243))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w, size * 3), fill=(24, 92, 78))
    d.text((size, size), title, font=font(int(size * 1.2)), fill="white")
    for i, line in enumerate(lines):
        y = size * 4 + i * size * 3
        d.rounded_rectangle((size, y, w - size * 2, y + size * 2.4), size // 2, fill="white")
        d.text((size * 1.6, y + size * .6), line, font=font(size), fill=(20, 20, 20))
    return im


def photo(path: Path, rng: random.Random, grain: np.ndarray, n: int, taken: datetime) -> dict:
    """Three kinds: camera photo with a clock (EXIF), payment screenshot with a written time, forwarded picture with neither."""
    kind = ("camera", "screenshot", "forwarded")[n % 3]
    amount, ref = rng.randint(100, 99999), f"{rng.randrange(10**11, 10**12)}"
    lines = [f"Paid Rs {amount:,}", f"To shop{n}@demoupi", f"UPI Ref {ref}"]
    if kind == "screenshot":
        lines.append(f"{taken:%d %b %Y, %I:%M %p}".replace(" 0", " "))
    im = screen(1800, 2400, "SYNTHETIC payment" if kind != "camera" else "SYNTHETIC notice board", lines, 64)
    a = np.asarray(im).astype(np.int16)
    y, x = rng.randrange(grain.shape[0] - 2400), rng.randrange(grain.shape[1] - 1800)
    im = Image.fromarray(np.clip(a + grain[y:y + 2400, x:x + 1800, None], 0, 255).astype(np.uint8))
    exif = Image.Exif()
    if kind == "camera":
        exif.get_ifd(0x8769)[36867] = f"{taken:%Y:%m:%d %H:%M:%S}"
        if n % 6 == 0:
            exif.get_ifd(0x8769)[36881] = "+05:30"
    im.save(path, "JPEG", quality=93, exif=exif)
    return {"kind": kind, "taken": None if kind == "forwarded" else f"{taken:%Y-%m-%dT%H:%M:%S}+05:30", "amount": amount, "ref": ref,
            "seconds_known": kind == "camera"}


def video(path: Path, rng: random.Random, grain: np.ndarray, x: np.ndarray, seconds: int, mbit: float) -> list[dict]:
    """A screen recording of a chat: a new message every 8 to 20 seconds, picture noise so the file has a phone video's size."""
    w, h, fps, shown = 1920, 1080, 24, []
    with av.open(str(path), "w") as c:
        v = c.add_stream("h264_videotoolbox", rate=fps)
        v.width, v.height, v.pix_fmt, v.bit_rate, v.gop_size = w, h, "yuv420p", int(mbit * 1e6), fps
        s = c.add_stream("aac", rate=16000)
        s.layout = "mono"
        noise = [(grain[i * 40:i * 40 + h, i * 60:i * 60 + w] // 2 + 8).clip(0, 16).astype(np.uint8) for i in range(12)]
        lines, until, luma, chroma = [], 0, None, None
        for i in range(seconds * fps):
            if i >= until:
                lines = (lines + [f"Msg {len(shown) + 1}: send Rs {rng.randint(100, 99999):,} to pay{rng.randint(100, 999)}@demoupi"])[-7:]
                shown.append({"t": round(i / fps, 2), "text": lines[-1]})
                until = i + rng.randint(8, 20) * fps
                yuv = av.VideoFrame.from_image(screen(w, h, "SYNTHETIC chat with Refund Desk", lines, 38)).reformat(format="yuv420p").to_ndarray()
                luma, chroma = yuv[:h].clip(16, 220), yuv[h:]
            f = av.VideoFrame.from_ndarray(np.concatenate([luma + noise[i % 12], chroma]), "yuv420p")
            f.pts = i
            c.mux(v.encode(f))
            if i % fps == 0:
                k = i // fps * 16000
                for j in range(k, min(k + 16000, len(x)), 1000):  # sound next to its picture
                    a = av.AudioFrame.from_ndarray(x[None, j:j + 1000], "fltp", "mono")
                    a.rate, a.pts = 16000, j
                    c.mux(s.encode(a))
        c.mux(v.encode(None))
        c.mux(s.encode(None))
    return shown


def pdfs(folder: Path, rng: random.Random, pages: int) -> dict:
    from fpdf import FPDF

    truth = {"dated_lines": 0, "pages": 0}
    for name, scan in (("bank_statement.pdf", False), ("scanned_complaint.pdf", True)):
        pdf = FPDF()
        pdf.set_creation_date(datetime.fromisoformat("2026-04-02T11:00:00+05:30"))
        pdf.set_font("Helvetica", size=9)
        for p in range(1, (max(4, pages // 20) if scan else pages) + 1):
            pdf.add_page()
            truth["pages"] += 1
            if scan:
                t = DAY0 + timedelta(minutes=rng.randrange(120 * 1440))
                pdf.image(screen(1240, 1754, f"SYNTHETIC scanned page {p}", [f"Complaint no {rng.randrange(10**7, 10**8)}", f"Received {t:%d-%m-%Y %H:%M}", "Amount lost Rs 50,000"], 40), w=180)
                truth["dated_lines"] += 1
                continue
            pdf.cell(text=f"SYNTHETIC BANK STATEMENT, page {p}", new_x="LMARGIN", new_y="NEXT")
            for _ in range(40):
                t = DAY0 + timedelta(seconds=rng.randrange(120 * 86400))
                pdf.cell(text=f"{t:%d-%m-%Y %H:%M:%S}  UPI/DR/{rng.randrange(10**11, 10**12)}/shop{rng.randrange(999)}@demoupi  Rs {rng.randint(10, 9999):,}.00", new_x="LMARGIN", new_y="NEXT")
                truth["dated_lines"] += 1
        pdf.output(str(folder / name))
    return truth


def text_files(folder: Path, rng: random.Random, messages: int) -> dict:
    """A long everyday chat and SMS export with no conflicts in it, and planted conflicts on days of their own."""
    truth = {"planted": [], "chat_messages": 0, "sms": 0, "calls": 0}
    odd = 30  # this many days at the end hold one planted item each; everyday payments stop before them
    everyday, day_s = 120 - odd, 86400
    chats: list[tuple[datetime, str, str]] = []
    sms: list[tuple[datetime, str, str]] = []
    for i in range(odd):
        t = DAY0 + timedelta(days=everyday + i, hours=13, minutes=rng.randrange(60))
        kind = ("amount", "location", "upi_id", "repeated_sms", "none", "none")[i % 6]
        a, b = rng.choice([(5000, 50000), (2000, 20000), (15000, 1500)])
        ref = f"{rng.randrange(10**11, 10**12)}"
        if kind == "amount":
            chats.append((t, HOLDER, f"sir {a:,} bhej diye"))
            sms.append((t - timedelta(minutes=2), "AX-DEMOBK", f"Rs {b:,}.00 debited from A/c XX7710 to VPA p{i}@demoupi on {t:%d-%m-%y}. Ref {ref} -DEMO BANK"))
        elif kind == "location":
            chats.append((t, HOLDER, "main abhi Mumbai mein hoon"))
            sms.append((t + timedelta(minutes=9), "AX-DEMOBK", f"Rs {a:,}.00 spent on card XX7710 at BIG STORE JAIPUR on {t:%d-%m-%y}. Ref {ref} -DEMO BANK"))
        elif kind == "upi_id":
            chats.append((t, CALLER, f"is UPI pe bhejo help{i}@demoupi"))
            sms.append((t + timedelta(minutes=12), "AX-DEMOBK", f"Rs {a:,}.00 debited from A/c XX7710 to VPA other{i}@demoupi on {t:%d-%m-%y}. Ref {ref} -DEMO BANK"))
        elif kind == "repeated_sms":
            body = f"Rs {a:,}.00 credited to A/c XX7710 on {t:%d-%m-%y}. Ref {ref} -DEMO BANK"
            sms += [(t, "AX-DEMOBK", body), (t + timedelta(seconds=20), "AX-DEMOBK", body)]
        else:  # a trap: the statement and the payment agree
            chats.append((t, HOLDER, f"{a:,} bhej diye"))
            sms.append((t - timedelta(minutes=1), "AX-DEMOBK", f"Rs {a:,}.00 debited from A/c XX7710 to VPA ok{i}@demoupi on {t:%d-%m-%y}. Ref {ref} -DEMO BANK"))
            continue
        truth["planted"].append({"subtype": kind, "time": t.isoformat()})
    n_sms = max(200, messages // 40)
    for i in range(n_sms):
        t = DAY0 + timedelta(seconds=(i + rng.random()) * everyday * day_s / n_sms)
        sms.append((t, "AX-DEMOBK", f"Rs {rng.randint(10, 9999):,}.00 debited from A/c XX7710 to VPA shop{i}@demoupi on {t:%d-%m-%y}. Ref {rng.randrange(10**11, 10**12)} -DEMO BANK"))
    sms.sort()
    with open(folder / "bank_sms.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["datetime", "sender", "body"])
        w.writerows([f"{t:%d-%m-%Y %H:%M:%S}", s, b] for t, s, b in sms)
        w.writerows([["", "AX-DEMOBK", "Your DEMO BANK statement is ready"]] * 3)
    truth["planted"] += [{"subtype": "missing_timestamp", "time": None}] * 3
    chats.sort()
    with open(folder / "chat_kavya.txt", "w", encoding="utf-8") as f:
        planted = iter([*chats, None])
        nxt = next(planted)
        for i in range(messages):
            t = DAY0 + timedelta(seconds=i * 120 * day_s / messages)
            while nxt and nxt[0] <= t:
                f.write(f"{nxt[0]:%d/%m/%Y, %H:%M} - {nxt[1]}: {nxt[2]}\n")
                nxt = next(planted)
            f.write(f"{t:%d/%m/%Y, %H:%M} - {HOLDER if i % 2 else FRIEND}: {rng.choice(CHATTER)}\n")
    with open(folder / "call_log.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["datetime", "direction", "number", "duration_s"])
        for i in range(3000):
            w.writerow([f"{DAY0 + timedelta(minutes=i * 40):%d-%m-%Y %H:%M:%S}", rng.choice(["incoming", "outgoing"]), f"+9190000{rng.randrange(10000, 99999)}", rng.randrange(600)])
    return truth | {"chat_messages": messages + len(chats), "sms": len(sms) + 3, "calls": 3000}


def make(out: Path, gb: float, hours: float, messages: int, seed: int = 7) -> dict:
    rng = random.Random(seed)
    folder, work = out / "evidence", out / "voices"
    for d in (folder / "photos", folder / "calls", folder / "videos", work):
        d.mkdir(parents=True, exist_ok=True)
    grain = np.random.default_rng(seed).normal(0, 9, (3000, 3000)).astype(np.int16)
    truth: dict = {"synthetic": True, "speech": {}, "screen": {}, "photos": {}, "text": text_files(folder, rng, messages)}
    truth["pdf"] = pdfs(folder, rng, max(20, int(60 * gb)))
    said = voices(work, rng, 330)
    n_photos = int(70 * gb)
    for n in range(n_photos):
        taken = DAY0 + timedelta(seconds=rng.randrange(120 * 86400))
        name = f"photos/IMG-{n:04d}.jpg"
        truth["photos"][name] = photo(folder / name, rng, grain, n, taken)
    (folder / "photos" / "copies").mkdir(exist_ok=True)
    for n in range(0, n_photos, 40):
        (folder / "photos" / "copies" / f"again-{n:04d}.jpg").write_bytes((folder / f"photos/IMG-{n:04d}.jpg").read_bytes())
    truth["duplicates"] = len(range(0, n_photos, 40))
    sources = {"chat_kavya.txt": {"kind": "chat", "timezone": "Asia/Kolkata"}, "bank_sms.csv": {"kind": "sms", "timezone": "Asia/Kolkata"},
               "call_log.csv": {"kind": "call_log", "timezone": "Asia/Kolkata"}}
    left = hours * 3600
    minutes_video = max(1, round(gb * 1e9 * .5 / (17e6 / 8) / 60 / 3))
    for n in range(3):
        x, said_here = call(rng, said, minutes_video * 60)
        name = f"videos/screen_{n + 1}.mp4"
        truth["screen"][name] = video(folder / name, rng, grain, x, minutes_video * 60, 17)
        truth["speech"][name] = {"seconds": len(x) / 16000, "started": None, "said": said_here}
        left -= len(x) / 16000
    big = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    wav_s = max(0, min(left * .8, (gb * 1e9 - big) / 192000))  # 48 kHz stereo WAV: 192 kB a second
    for kind, total in (("wav", wav_s), ("m4a", max(0, left - wav_s))):
        parts = max(1, round(total / 1800)) if total > 5 else 0
        for n in range(parts):
            x, said_here = call(rng, said, total / parts)
            name, start = f"call_{kind}_{n + 1}.{kind}", DAY0 + timedelta(days=95 + n, hours=9 if kind == "wav" else 15)
            started = None
            if kind == "wav":
                save_wav(folder / "calls" / name, x, 3)
                if n % 2 == 0:
                    sources[name], started = {"kind": "audio", "timezone": "Asia/Kolkata", "recording_start": f"{start:%d-%m-%Y %H:%M:%S}"}, start.isoformat() + "+05:30"
            else:
                save_m4a(folder / "calls" / name, x, "")
            truth["speech"][f"calls/{name}"] = {"seconds": len(x) / 16000, "started": started, "said": said_here}
    (folder / "case_notes.json").write_text(json.dumps({
        "case_id": "LARGE-SYNTHETIC", "synthetic": True, "account_holder": HOLDER, "account_last4": "7710", "home_city": "Pune",
        "known_bank_sender_headers": ["AX-DEMOBK"], "contacts": {CALLER: "+919000011122"}, "sources": sources}, indent=1, ensure_ascii=False), encoding="utf-8")
    truth["bytes"] = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    truth["files"] = sum(p.is_file() for p in folder.rglob("*")) - 1
    (out / "truth.json").write_text(json.dumps(truth, ensure_ascii=False), encoding="utf-8")
    return truth


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path)
    ap.add_argument("--gb", type=float, default=5.2)
    ap.add_argument("--speech-hours", type=float, default=4.0)
    ap.add_argument("--messages", type=int, default=1_000_000)
    a = ap.parse_args()
    t = make(a.out, a.gb, a.speech_hours, a.messages)
    print(f"{t['bytes'] / 1e9:.2f} GB in {t['files']} files, {sum(s['seconds'] for s in t['speech'].values()) / 3600:.1f} h of recordings")
