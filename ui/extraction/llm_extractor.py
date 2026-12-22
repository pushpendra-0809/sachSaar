"""Optional LLM claim extractor (any OpenAI-compatible endpoint: Ollama, OmniRoute, a hosted API).

The LLM only fills claim fields; it never raises flags. Its output is checked three ways
before anything is kept:
  1. it must be valid JSON matching the Claim schema,
  2. the event_id must be one we sent,
  3. the quote must appear word for word in that event's text.
Anything else is dropped and logged. Answers are cached by (model, prompt, batch) so the
demo can run offline and cached answers are labelled as cached.

Only synthetic data may be sent to an external endpoint. See docs/data_flow.md.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path

from pydantic import ValidationError

from ui.config import Settings
from ui.contracts.schemas import Claim, Event
from ui.extraction.places import canonical, find_places

PROMPT_VERSION = "2026-12-17.1"
SYSTEM_PROMPT = """You extract claims from Indian chat messages and call transcripts for a digital-evidence reviewer.
Text may be English, Hindi in Devanagari, or Hinglish (Hindi in Roman script), often mixed in one sentence,
with typos, slang and missing punctuation ("bhai", "yaar", "kr diya", "nhi", "pese").

Return ONLY JSON: {"claims": [ ... ]}. Each claim has:
  "event_id": copied exactly from the input
  "kind":     one of "location", "amount_sent", "upi_id", "otp_shared", "asleep_or_away", "call_time"
  "value":    normalised value
                location: English city name ("Dilli"/"दिल्ली" -> "Delhi", "Bambai" -> "Mumbai")
                amount_sent: rupees as digits ("5k" -> "5000", "pachaas hazaar" -> "50000", "dedh lakh" -> "150000")
                upi_id: lower case;  otp_shared: digits only, spaces removed
                asleep_or_away: "asleep/away";  call_time: the hour said ("3 baje" -> "3")
  "quote":    the EXACT words copied from the text that support the claim. Do not translate, correct
              spelling or add words. If you cannot quote it exactly, do not output the claim.
  "explicit": true if the speaker states it directly ("main Delhi mein hoon"); false if it is only implied.

Rules:
- Only claims the speaker makes about themselves, or a payment they made. Skip forwarded messages,
  adverts, questions and things other people did.
- location: where the speaker says they ARE or WERE. A city that is only mentioned is not a claim.
- Negation matters: "Mumbai mein nahi hoon, Pune mein hoon" is a location claim for Pune only.
- amount_sent: the speaker says they sent or paid money. "bhej do" (please send) is a request, not a claim.
- Keep uncertain words as they are. Never guess a city, amount or number that is not in the text.
- If a message has no claims, output nothing for it.

Example input:
[{"event_id": "c-L4", "sender": "A", "text": "bhai main dilli me hu abhi, 5k bhej diye tujhe"},
 {"event_id": "c-L5", "sender": "A", "text": "Mumbai mein nahi hoon yaar, Pune mein hoon"}]
Example output:
{"claims": [
 {"event_id": "c-L4", "kind": "location", "value": "Delhi", "quote": "dilli me hu", "explicit": true},
 {"event_id": "c-L4", "kind": "amount_sent", "value": "5000", "quote": "5k bhej diye", "explicit": true},
 {"event_id": "c-L5", "kind": "location", "value": "Pune", "quote": "Pune mein hoon", "explicit": true}
]}"""


class LlmUnavailable(RuntimeError):
    pass


def _call(settings: Settings, batch: list[dict], retries: int = 2) -> dict:
    if not settings.llm_configured:
        raise LlmUnavailable("SACHSAAR_LLM_BASE_URL and SACHSAAR_LLM_MODEL are not set")
    try:
        from openai import OpenAI
    except ImportError as err:
        raise LlmUnavailable("the openai package is not installed") from err
    client = OpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key or "none",
                    timeout=settings.llm_timeout_s)
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = client.chat.completions.create(
                model=settings.llm_model, temperature=0, response_format={"type": "json_object"},
                messages=[{"role": "system", "content": SYSTEM_PROMPT},
                          {"role": "user", "content": json.dumps(batch, ensure_ascii=False)}])
            return json.loads(resp.choices[0].message.content or "{}")
        except json.JSONDecodeError as err:
            last = err
        except Exception as err:  # network, auth, rate limit: retry, then give up cleanly
            last = err
        time.sleep(1.5 * (attempt + 1))
    raise LlmUnavailable(f"LLM call failed after {retries + 1} attempts: {last.__class__.__name__}: {last}")


def validate_claims(raw: dict, by_id: dict[str, Event], cached: bool, log: list[str]) -> dict[str, list[Claim]]:
    out: dict[str, list[Claim]] = {}
    items = raw.get("claims") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            log.append(f"dropped (not an object): {item!r}")
            continue
        ev = by_id.get(str(item.get("event_id")))
        if ev is None:
            log.append(f"dropped (unknown event_id): {item}")
            continue
        quote = str(item.get("quote") or "")
        if not quote or quote.lower() not in ev.text.lower():
            log.append(f"dropped (quote not found in source text): {item}")
            continue
        try:
            claim = Claim(kind=item["kind"], value=str(item["value"]).strip(), quote=quote,
                          explicit=bool(item.get("explicit", True)), extractor="llm", cached=cached)
        except (ValidationError, KeyError, TypeError) as err:
            log.append(f"dropped (schema: {err.__class__.__name__}): {item}")
            continue
        if claim.kind == "location":
            canon = canonical(claim.value)
            if canon is None or not any(h.place == canon for h in find_places(quote)):
                log.append(f"dropped (place not supported by quote): {item}")
                continue
            claim.value = canon
        elif claim.kind == "amount_sent":
            try:
                fval = float(claim.value.replace(",", ""))
            except ValueError:
                log.append(f"dropped (amount is not a number): {item}")
                continue
            if not math.isfinite(fval) or fval <= 0:
                log.append(f"dropped (amount must be finite and positive): {item}")
                continue
            claim.value = str(int(round(fval)))
        elif claim.kind == "upi_id":
            vpa = claim.value.lower()
            if not re.fullmatch(r"[\w.\-]{2,}@[a-z]{2,}", vpa) or vpa not in ev.text.lower():
                log.append(f"dropped (upi_id not in source text): {item}")
                continue
            claim.value = vpa
        elif claim.kind == "otp_shared":
            digits = re.sub(r"\D", "", claim.value)
            if len(digits) < 4 or digits not in re.sub(r"\D", "", ev.text):
                log.append(f"dropped (otp_shared digits not in source text): {item}")
                continue
            claim.value = digits
        elif claim.kind == "call_time":
            hm = re.match(r"^\s*(\d{1,2})\b", claim.value)
            if not hm or not (0 <= int(hm.group(1)) <= 23):
                log.append(f"dropped (call_time is not a valid hour): {item}")
                continue
            claim.value = str(int(hm.group(1)))
        out.setdefault(ev.event_id, []).append(claim)
    return out


def llm_claims(events: list[Event], settings: Settings, log: list[str], batch_size: int = 20) -> dict[str, list[Claim]]:
    cache_dir = settings.cache_dir / "llm"
    cache_dir.mkdir(parents=True, exist_ok=True)
    by_id = {e.event_id: e for e in events}
    result: dict[str, list[Claim]] = {}
    items = [{"event_id": e.event_id, "sender": e.sender, "text": e.text} for e in events]
    for i in range(0, len(items), batch_size):
        batch = items[i:i + batch_size]
        key = hashlib.sha256(json.dumps([settings.llm_model, PROMPT_VERSION, SYSTEM_PROMPT, batch],
                                        ensure_ascii=False).encode()).hexdigest()[:24]
        cache_file = cache_dir / f"{key}.json"
        if cache_file.exists():
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            cached = True
            log.append(f"LLM batch {i // batch_size + 1}: cached answer {cache_file.name} (precomputed)")
        else:
            raw = _call(settings, batch)
            cache_file.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            cached = False
            log.append(f"LLM batch {i // batch_size + 1}: live call to {settings.llm_model}, cached")
        for eid, claims in validate_claims(raw, by_id, cached, log).items():
            result.setdefault(eid, []).extend(claims)
    return result
