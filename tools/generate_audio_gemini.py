#!/usr/bin/env python3
"""MythologyMuse - standalone Gemini TTS audio generator (NOT part of run_chapter).

Reads a chapter's `script_<chapter>.json` (list of {text (Hindi), text_en
(English)} segments) and synthesizes one WAV per segment per language, for
later video assembly. Trigger it explicitly; nothing in the text pipeline
calls this module.

Model (cost-efficient default):
    gemini-3.8-flash-lite-tts - Google's documented fast, cost-efficient
    single-speaker workhorse ("everyday single-speaker speech across major
    languages", incl. Hindi + English). Override with GEMINI_TTS_MODEL
    (e.g. gemini-3.8-flash-tts for max fidelity at ~1.5x audio price).

API: POST {GEMINI_BASE_URL}/interactions (REST, stdlib urllib only -
no new dependencies), key via GEMINI_API_KEY (or GEMINI_TTS_API_KEY).

Gate: refuses (rc=2, no network, no writes) when any transcript still
carries a spoken structural label (प्रश्न:/Question: etc. - the same
literals podcast_stage bans): TTS reads every word, so synthesizing that
text would bake the distraction into the audio. Fix the script first.

Outputs (under <mythology>/outputs/<chapter>/):
    audio_en/chunk_001.wav ...   one WAV per script segment (English)
    audio_hi/chunk_001.wav ...   one WAV per script segment (Hindi)
    audio_manifest_<chapter>.json  chunk -> file map + durations + run config

Usage:
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang en
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang both
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --chunks 9,15 --redo

Exit codes (match the stage contract):
    0  success (every requested chunk has a WAV)
    1  partial (best-effort files written, some chunks failed)
    2  bad invocation
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import io
import json
import math
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_client import (  # noqa: E402
    assert_inside,
    resolve_mythology_root,
)
# Canonical spoken-label ban (same literals the podcast validator rejects).
from podcast_stage import (  # noqa: E402
    _FORBIDDEN_EN_LABELS,
    _FORBIDDEN_HI_LABELS,
)

# Defaults (also re-read after load_dotenv() inside generate() so .env overrides work).
DEFAULT_MODEL = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
BASE_URL = os.getenv("GEMINI_BASE_URL",
                     "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
DEFAULT_VOICE = os.getenv("GEMINI_TTS_VOICE", "Leda")
DEFAULT_STYLE = os.getenv(
    "GEMINI_TTS_STYLE", "calm, steady mythological storytelling narration")
TIMEOUT_S = int(os.getenv("GEMINI_TTS_TIMEOUT", "300"))
MAX_RETRIES = 3
# Tier 1 pacing/budget. Confirmed Tier 1 quota for gemini-3.8-flash-lite-tts
# (AI Studio rate-limit page): 10 RPM / 10k TPM / 100 RPD, per model.
# One 25-chunk chapter at --lang both = 50 requests, i.e. half the daily
# quota. Default pacing keeps >=7s between request starts -> at most ~8.5 RPM
# even if synthesis returns instantly (10 RPM allows one call per 6s; the extra
# second is margin for rolling-window accounting).
DEFAULT_DELAY_S = float(os.getenv("GEMINI_TTS_DELAY_S", "7.0"))
DEFAULT_DAILY_BUDGET = int(os.getenv("GEMINI_TTS_DAILY_BUDGET", "100"))
DEFAULT_MIN_TRAIL_SILENCE_S = float(
    os.getenv("GEMINI_TTS_MIN_TRAIL_SILENCE_S", "0.35"))

# 3.8 TTS treats input as a VERBATIM transcript, so pipeline emotion tags
# (<narrative>, <formal>, ...) must be stripped or they get spoken aloud.
_TAG_RE = re.compile(r"\s*<[A-Za-z][A-Za-z0-9_+-]*>\s*")
_TRAILING_TAG_RE = re.compile(r"<([A-Za-z][A-Za-z0-9_+-]*)>\s*$")

# Subtle delivery modifiers mapped from podcast_stage.EMOTION_TAGS into
# speech_metadata.style so upstream emotion curation shapes voice prosody
# while keeping one consistent narrator identity across the chapter.
EMOTION_STYLES: dict[str, str] = {
    "narrative": "",
    "neutral": "",
    "clear": "crisp, clear, and attentive",
    "formal": "measured, contemplative, and reflective",
    "enthusiastic": "warm, animated, with quiet wonder",
    "happy": "warm and gently joyful",
    "sad": "somber, gentle, and compassionate",
}

# Silence threshold for boundary & breath-pad inspection (~ -45 dBFS in int16).
_SILENCE_THRESH = 184
_DAILY_QUOTA_PATTERNS = (
    "perday",
    "per_day",
    "requestsperday",
    "daily",
    "rpd",
)


class QuotaExhaustedError(RuntimeError):
    """Raised when the API reports daily (RPD) quota exhaustion."""


def extract_emotion_tag(text: str) -> str | None:
    """Return the trailing pipeline emotion tag (lowercase) if present."""
    m = _TRAILING_TAG_RE.search((text or "").strip())
    return m.group(1).lower() if m else None


def resolve_style(base_style: str, emotion: str | None,
                  use_emotions: bool = True) -> str:
    """Combine base narration style with an optional per-chunk emotion cue."""
    base = (base_style or "").strip()
    if not use_emotions or not emotion:
        return base
    mod = EMOTION_STYLES.get(emotion.lower(), "")
    if not mod:
        return base
    return f"{base}, {mod}" if base else mod


def clean_transcript(text: str) -> str:
    """Strip emotion/stage tags and normalize whitespace for verbatim TTS."""
    cleaned = _TAG_RE.sub(" ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def slot_hash(model: str, voice: str, style: str, transcript: str) -> str:
    """Deterministic fingerprint for cache/resume invalidation per chunk."""
    raw = f"{model}\0{voice}\0{style}\0{transcript}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def parse_chunks_spec(spec: str, total: int) -> set[int]:
    """Parse 1-based chunk selector like '3,7-9,14' into a set of indices."""
    out: set[int] = set()
    for part in (spec or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            lo_s, _, hi_s = tok.partition("-")
            try:
                lo, hi = int(lo_s.strip()), int(hi_s.strip())
            except ValueError as e:
                raise ValueError(f"bad chunk range {tok!r}") from e
            if lo < 1 or hi < lo or hi > total:
                raise ValueError(
                    f"chunk range {tok!r} out of bounds (1..{total})")
            out.update(range(lo, hi + 1))
        else:
            try:
                idx = int(tok)
            except ValueError as e:
                raise ValueError(f"bad chunk index {tok!r}") from e
            if idx < 1 or idx > total:
                raise ValueError(
                    f"chunk index {idx} out of bounds (1..{total})")
            out.add(idx)
    if not out:
        raise ValueError("empty --chunks selector")
    return out


def find_spoken_labels(segments: list) -> list[str]:
    """Chunks whose transcript would speak a structural label aloud.

    Same literals podcast_stage bans from reflections: labels are content
    to the TTS voice, so generating audio for them bakes in the
    distraction. Returns human-readable hits (empty = clear).
    """
    hits: list[str] = []
    for i, seg in enumerate(segments, 1):
        if not isinstance(seg, dict):
            continue
        for lang, key, labs in (("hi", "text", _FORBIDDEN_HI_LABELS),
                                ("en", "text_en", _FORBIDDEN_EN_LABELS)):
            heard = clean_transcript(str(seg.get(key, "")))
            for lab in labs:
                if lab in heard:
                    hits.append(
                        f"chunk {i} [{lang}]: spoken label {lab!r} "
                        f"in transcript (fix the script first)")
                    break
    return hits


def load_dotenv(env_path: Path | None = None) -> None:
    """Load project-root .env so GEMINI_* vars need not be exported."""
    path = env_path or (Path(__file__).resolve().parent.parent / ".env")
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, _, val = line.partition("=")
        k = key.strip()
        v = val.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            os.environ.setdefault(k, v)


def synth_request_body(model: str, voice: str, style: str,
                       transcript: str) -> dict:
    return {
        "model": model,
        "input": [{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": transcript,
                "annotations": [{
                    "type": "speech_metadata",
                    "style": style,
                }],
            }],
        }],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }


def extract_audio(payload: dict) -> bytes:
    """Pull the last audio block (base64 .data) out of an interactions reply."""
    found: bytes | None = None
    for step in payload.get("steps", []) or []:
        for item in step.get("content", []) or []:
            if isinstance(item, dict) and item.get("type") == "audio" \
                    and item.get("data"):
                found = base64.b64decode(item["data"])
    if found is None:
        raise ValueError(f"no audio block in response: {str(payload)[:300]}")
    return found


def ensure_wav(raw: bytes) -> bytes:
    """Validate WAV or wrap bare PCM (24kHz/16-bit/mono); reject empty/corrupt."""
    if not raw:
        raise ValueError("empty audio payload")
    if raw[:4] == b"RIFF":
        wav_bytes = raw
    else:
        if len(raw) < 2:
            raise ValueError(f"bare PCM payload too short ({len(raw)} bytes)")
        if len(raw) % 2:
            raw = raw[:-1]
        buf = io.BytesIO()
        buf.write(b"RIFF" + struct.pack("<I", 36 + len(raw)) + b"WAVEfmt "
                  + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16)
                  + b"data" + struct.pack("<I", len(raw)) + raw)
        wav_bytes = buf.getvalue()
    # Validate readability and non-zero duration in memory before touching disk.
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            if w.getnframes() <= 0 or w.getframerate() <= 0:
                raise ValueError("zero-duration WAV audio")
    except wave.Error as e:
        raise ValueError(f"invalid WAV audio: {e}") from e
    return wav_bytes


def inspect_wav(wav_bytes: bytes, chars: int = 0) -> dict:
    """Measure PCM stats and flag clipping, abrupt endings, or abnormal rate."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        rate = w.getframerate() or 24000
        channels = w.getnchannels()
        width = w.getsampwidth()
        nframes = w.getnframes()
        raw = w.readframes(nframes)
    dur = nframes / float(rate)
    info: dict = {
        "duration_s": dur,
        "rate": rate,
        "channels": channels,
        "sampwidth": width,
        "warnings": [],
    }
    if width != 2 or channels != 1 or nframes <= 0:
        return info
    samples = struct.unpack(f"<{nframes}h", raw)
    clipped = sum(1 for x in samples if x >= 32767 or x <= -32768)
    peak = max((abs(x) for x in samples), default=0) / 32768.0
    rms = math.sqrt(sum(x * x for x in samples) / float(nframes))
    rms_dbfs = 20.0 * math.log10(max(rms / 32768.0, 1e-9))
    lead_n = next((i for i, x in enumerate(samples)
                   if abs(x) > _SILENCE_THRESH), nframes)
    trail_n = next((i for i, x in enumerate(reversed(samples))
                    if abs(x) > _SILENCE_THRESH), nframes)
    lead_s = lead_n / float(rate)
    trail_s = trail_n / float(rate)
    info.update(
        peak=round(peak, 3),
        clipped=clipped,
        rms_dbfs=round(rms_dbfs, 1),
        lead_silence_s=round(lead_s, 3),
        trail_silence_s=round(trail_s, 3),
    )
    warns: list[str] = []
    if clipped > 0:
        warns.append(f"clipped:{clipped}")
    if trail_s < 0.05 and lead_n < nframes:
        warns.append(f"short_trail_silence:{trail_s:.3f}s")
    if chars >= 40 and dur > 0:
        cps = chars / dur
        if cps < 6.0 or cps > 24.0:
            warns.append(f"unusual_rate:{cps:.1f}cps")
    info["warnings"] = warns
    return info


def pad_trailing_silence(wav_bytes: bytes, min_trail_s: float) -> bytes:
    """Append digital silence so chunk joins never slam back-to-back."""
    if min_trail_s <= 0:
        return wav_bytes
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        params = w.getparams()
        raw = w.readframes(params.nframes)
    if params.sampwidth != 2 or params.nchannels != 1 or params.nframes <= 0:
        return wav_bytes
    rate = params.framerate or 24000
    samples = struct.unpack(f"<{params.nframes}h", raw)
    trail_n = next((i for i, x in enumerate(reversed(samples))
                    if abs(x) > _SILENCE_THRESH), params.nframes)
    trail_s = trail_n / float(rate)
    need_s = min_trail_s - trail_s
    if need_s <= 0.005:
        return wav_bytes
    pad_frames = int(round(need_s * rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams(params)
        out.writeframes(raw + b"\x00" * (pad_frames * 2))
    return buf.getvalue()


def wav_duration_s(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate() or 24000)


def pace(seconds: float) -> None:
    """Inter-request delay (own function so tests can observe it)."""
    time.sleep(seconds)


def clock() -> float:
    """Monotonic clock (own function so tests can drive wall-clock pacing)."""
    return time.monotonic()


def _parse_duration_s(val: object) -> float | None:
    """Parse Google RetryInfo.retryDelay ('24s', '24.5s', or numeric)."""
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        s = val.strip().rstrip("sS")
        try:
            return float(s)
        except ValueError:
            return None
    return None


def http_error_detail(exc: urllib.error.HTTPError
                      ) -> tuple[str, float | None, bool]:
    """Read Google API error body -> (summary, retry_delay_s, is_daily_quota)."""
    raw_body = ""
    try:
        data = exc.read()
        raw_body = data.decode("utf-8", errors="replace").strip() if data else ""
    except Exception:
        raw_body = ""
    msg = f"HTTP {exc.code}: {exc.reason}"
    body_delay: float | None = None
    is_daily = False
    if raw_body:
        low = raw_body.lower()
        if exc.code == 429 and any(p in low for p in _DAILY_QUOTA_PATTERNS):
            is_daily = True
        try:
            parsed = json.loads(raw_body)
            err = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(err, dict):
                if err.get("message"):
                    msg = f"HTTP {exc.code}: {err['message']}"
                for det in err.get("details") or []:
                    if not isinstance(det, dict):
                        continue
                    if "retryDelay" in det:
                        d = _parse_duration_s(det.get("retryDelay"))
                        if d is not None:
                            body_delay = d
                    for v in det.get("violations") or []:
                        if isinstance(v, dict):
                            joined = " ".join(
                                str(v.get(k, "")) for k in
                                ("quotaMetric", "quotaId", "description")
                            ).lower()
                            if exc.code == 429 and any(
                                    p in joined for p in _DAILY_QUOTA_PATTERNS):
                                is_daily = True
            else:
                msg = f"{msg} - {raw_body[:300]}"
        except json.JSONDecodeError:
            msg = f"{msg} - {raw_body[:300]}"
    return msg[:400], body_delay, is_daily


def retry_after_s(exc: Exception, default: float,
                  body_delay: float | None = None) -> float:
    """Honor server Retry-After header or JSON RetryInfo delay (capped at 120s)."""
    headers = getattr(exc, "headers", None) or {}
    raw_hdr = headers.get("Retry-After")
    if raw_hdr is not None:
        try:
            return min(120.0, max(0.0, float(raw_hdr)))
        except (TypeError, ValueError):
            pass
    if body_delay is not None:
        return min(120.0, max(0.0, float(body_delay)))
    return min(120.0, max(0.0, float(default)))


def synthesize(api_key: str, model: str, voice: str, style: str,
               transcript: str, base_url: str | None = None,
               timeout_s: int | None = None) -> bytes:
    """One transcript -> validated WAV bytes, with retries on 429/5xx."""
    url = (base_url or os.getenv("GEMINI_BASE_URL", BASE_URL)).rstrip("/")
    req_timeout = timeout_s if timeout_s is not None else int(
        os.getenv("GEMINI_TTS_TIMEOUT", str(TIMEOUT_S)))
    body = json.dumps(
        synth_request_body(model, voice, style, transcript)).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            f"{url}/interactions", data=body,
            headers={"Content-Type": "application/json",
                     "x-goog-api-key": api_key})
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                return ensure_wav(extract_audio(json.loads(resp.read())))
        except urllib.error.HTTPError as e:
            detail, body_delay, is_daily = http_error_detail(e)
            if is_daily:
                raise QuotaExhaustedError(detail) from e
            last_err = RuntimeError(detail)
            if e.code not in (429, 500, 502, 503, 504) \
                    or attempt == MAX_RETRIES:
                raise last_err from e
            fallback = 15.0 * attempt if e.code == 429 else float(2 ** attempt)
            wait_s = retry_after_s(e, fallback, body_delay=body_delay) \
                if e.code == 429 else fallback
            print(f"  retry {attempt}/{MAX_RETRIES} after {wait_s:.1f}s "
                  f"({detail})", file=sys.stderr, flush=True)
            pace(wait_s)
        except (urllib.error.URLError, TimeoutError, ValueError,
                http.client.HTTPException, OSError) as e:
            last_err = e
            if attempt == MAX_RETRIES:
                raise
            wait_s = float(2 ** attempt)
            print(f"  retry {attempt}/{MAX_RETRIES} after {wait_s:.1f}s "
                  f"({e})", file=sys.stderr, flush=True)
            pace(wait_s)
    raise RuntimeError(f"TTS failed after retries: {last_err}")


def silent_wav(seconds: float = 1.0) -> bytes:
    """Minimal valid WAV for --dry-run placeholders (no key, no network)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00" * int(24000 * seconds) * 2)
    return buf.getvalue()


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _write_atomic_json(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _slot_is_live(prev: dict, slot: dict) -> bool:
    """True if a previously recorded chunk slot represents real live audio."""
    if not isinstance(slot, dict) or slot.get("status") != "ok":
        return False
    if "live" in slot:
        return slot["live"] is True
    # Backward compat for manifests written before per-slot `live` existed.
    return prev.get("dry_run") is False and slot.get("source") != "dry-run"


def generate(argv: list[str] | None = None) -> int:
    # Load .env BEFORE reading env defaults so GEMINI_TTS_* overrides work.
    load_dotenv()

    env_model = os.getenv("GEMINI_TTS_MODEL", DEFAULT_MODEL)
    env_voice = os.getenv("GEMINI_TTS_VOICE", DEFAULT_VOICE)
    env_style = os.getenv("GEMINI_TTS_STYLE", DEFAULT_STYLE)
    env_delay = float(os.getenv("GEMINI_TTS_DELAY_S", str(DEFAULT_DELAY_S)))
    env_budget = int(
        os.getenv("GEMINI_TTS_DAILY_BUDGET", str(DEFAULT_DAILY_BUDGET)))
    env_trail = float(os.getenv(
        "GEMINI_TTS_MIN_TRAIL_SILENCE_S", str(DEFAULT_MIN_TRAIL_SILENCE_S)))

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", default="")
    ap.add_argument("--lang", choices=("en", "hi", "both"), default="both",
                    help="English uses text_en, Hindi uses text, per chunk")
    ap.add_argument("--voice", default=env_voice,
                    help="prebuilt voice (same voice both langs keeps "
                         "the video narrator consistent)")
    ap.add_argument("--style", default=env_style,
                    help="base speech_metadata style annotation")
    ap.add_argument("--no-emotion-styles", action="store_true",
                    help="use flat --style instead of mapping script emotion "
                         "tags (<sad>, <happy>, <formal>, ...) into style")
    ap.add_argument("--model", default=env_model)
    ap.add_argument("--chunks", default="",
                    help="1-based chunk indices/ranges to process, e.g. '9,15' "
                         "or '1-10' (other chunks stay untouched in manifest)")
    ap.add_argument("--redo", action="store_true",
                    help="re-synthesize selected chunks even if WAV exists")
    ap.add_argument("--delay-s", type=float, default=env_delay,
                    help="min seconds between live call starts (Tier 1 pacing)")
    ap.add_argument("--daily-budget", type=int, default=env_budget,
                    help="max NEW live syntheses per run; aborts above it "
                         "(Tier 1 is 100 RPD per TTS model)")
    ap.add_argument("--min-trail-silence", type=float, default=env_trail,
                    help="min trailing silence seconds on newly synthesized "
                         "WAVs so chunk joins have a clean breath (0=off)")
    ap.add_argument("--ignore-budget", action="store_true",
                    help="run even if planned syntheses exceed --daily-budget")
    ap.add_argument("--verify-audio", action="store_true",
                    help="after synthesis, audit WAVs against transcripts with "
                         "Gemini Decision (gemini-decision-2) into audio_qa_<ch>.json")
    ap.add_argument("--verify-only", action="store_true",
                    help="skip TTS synthesis and only run Gemini Decision audio QA "
                         "on existing WAVs (combine with --dry-run for $0 plan)")
    ap.add_argument("--decision-model", default="",
                    help="override Gemini Decision model for --verify-audio/--verify-only")
    ap.add_argument("--dry-run", action="store_true",
                    help="no key, no network: silent WAVs + manifest only")
    args = ap.parse_args(argv)

    if not args.chapter:
        print("nothing to do: give --chapter", file=sys.stderr)
        return 2
    langs = ("en", "hi") if args.lang == "both" else (args.lang,)
    use_emotions = not args.no_emotion_styles

    myth_root = resolve_mythology_root(args.mythology)

    if args.verify_only:
        import gemini_decision as gd
        try:
            rep = gd.verify_chapter_audio(
                myth_root,
                args.chapter,
                lang=args.lang,
                chunks_spec=args.chunks,
                dry_run=args.dry_run,
                model=args.decision_model or None,
            )
        except (ValueError, FileNotFoundError, gd.DecisionKeyMissing) as e:
            print(f"audio QA error: {e}", file=sys.stderr)
            return 2
        except gd.DecisionAPIError as e:
            print(f"audio QA API error: {e}", file=sys.stderr)
            return 1
        compact = {k: v for k, v in rep.items() if k != "chunks"}
        print(json.dumps(compact, ensure_ascii=False, indent=2), flush=True)
        if args.dry_run:
            return 0
        s = rep["summary"]
        return 1 if (s["flagged"] or s["review"] or s["missing_wavs"] or s["errors"]) else 0
    ch_dir = assert_inside(myth_root, Path("outputs") / args.chapter)
    script_path = assert_inside(
        myth_root, Path("outputs") / args.chapter / f"script_{args.chapter}.json")
    if not script_path.exists():
        print(f"no script file: {script_path} (run podcast stage first)",
              file=sys.stderr)
        return 2
    segments = json.loads(script_path.read_text(encoding="utf-8"))
    if not isinstance(segments, list) or not segments:
        print(f"script file is empty or not a list: {script_path}",
              file=sys.stderr)
        return 2

    if args.chunks:
        try:
            selected_chunks = parse_chunks_spec(args.chunks, len(segments))
        except ValueError as e:
            print(f"bad --chunks: {e}", file=sys.stderr)
            return 2
    else:
        selected_chunks = set(range(1, len(segments) + 1))

    label_hits = find_spoken_labels(segments)
    if label_hits:
        print("refusing: spoken labels in script "
              "(TTS would read them aloud):", file=sys.stderr)
        for hit in label_hits:
            print(f"  {hit}", file=sys.stderr)
        print("remove the labels from the text, then re-run", file=sys.stderr)
        return 2

    api_key = (
        os.getenv("GEMINI_TTS_API_KEY", "").strip()
        or os.getenv("GEMINI_API_KEY", "").strip()
    )
    if api_key.startswith("your_"):
        api_key = ""
    if not api_key and not args.dry_run:
        print("missing GEMINI_TTS_API_KEY (or GEMINI_API_KEY): add it to .env "
              "(never commit .env) or export it; --dry-run needs no key",
              file=sys.stderr)
        return 2

    manifest_path = assert_inside(
        myth_root, Path("outputs") / args.chapter
        / f"audio_manifest_{args.chapter}.json")
    prev: dict = {}
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev = loaded
        except (json.JSONDecodeError, OSError):
            prev = {}

    # Preserve existing chunk slots across languages and partial --chunks runs.
    prev_by_index: dict[int, dict] = {}
    for c in prev.get("chunks", []) or []:
        if isinstance(c, dict) and isinstance(c.get("index"), int):
            prev_by_index[c["index"]] = dict(c)

    out_dirs = {lang: assert_inside(
        myth_root, Path("outputs") / args.chapter / f"audio_{lang}")
        for lang in langs}
    width = max(3, len(str(len(segments))))

    def effective_for(seg: dict, lang: str) -> tuple[str, str | None, str, str]:
        raw = str(seg.get("text_en" if lang == "en" else "text", ""))
        emotion = extract_emotion_tag(raw)
        transcript = clean_transcript(raw)
        eff_style = resolve_style(args.style, emotion, use_emotions)
        digest = slot_hash(args.model, args.voice, eff_style, transcript)
        return transcript, emotion, eff_style, digest

    def reusable(i: int, lang: str, wav_path: Path,
                 transcript: str, digest: str) -> bool:
        if not wav_path.exists():
            return False
        if args.dry_run:
            return True  # measure only, never clobber existing audio
        if args.redo:
            return False
        old_slot = prev_by_index.get(i, {}).get(lang)
        if not _slot_is_live(prev, old_slot):
            return False
        if "hash" in old_slot:
            return old_slot["hash"] == digest
        # Legacy manifest without per-slot hash: honor same model/voice/base style/len.
        return (prev.get("model") == args.model
                and prev.get("voice") == args.voice
                and prev.get("style") == args.style
                and old_slot.get("chars") == len(transcript))

    # Plan pass (no writes, no network): count which slots need a live call.
    needs_call = 0
    reused_planned = 0
    for i, seg in enumerate(segments, 1):
        if i not in selected_chunks:
            continue
        for lang in langs:
            transcript, _, _, digest = effective_for(seg, lang)
            if not transcript:
                continue
            wav_path = out_dirs[lang] / f"chunk_{i:0{width}d}.wav"
            if reusable(i, lang, wav_path, transcript, digest):
                reused_planned += 1
            else:
                needs_call += 1

    if not args.dry_run:
        scope = f", chunks={args.chunks}" if args.chunks else ""
        print(f"audio_{args.lang}: plan {needs_call} new syntheses "
              f"(reusing {reused_planned}{scope}, pacing {args.delay_s}s, "
              f"daily budget {args.daily_budget})", flush=True)
        if needs_call > args.daily_budget and not args.ignore_budget:
            print(f"refusing: {needs_call} planned syntheses exceed daily "
                  f"budget {args.daily_budget} (Tier 1 is 100 RPD per "
                  f"TTS model) - re-run with --ignore-budget, a smaller "
                  f"--lang / --chunks, or after midnight Pacific",
                  file=sys.stderr)
            return 2

    # Create output directories only after all validation & budget gates pass.
    for out_dir in out_dirs.values():
        out_dir.mkdir(parents=True, exist_ok=True)

    # Seed working chunk map from prev (keeping untouched langs & chunks intact).
    chunks_map: dict[int, dict] = {}
    for i in range(1, len(segments) + 1):
        base_entry: dict = {"index": i}
        old_entry = prev_by_index.get(i, {})
        for other_lang in ("en", "hi"):
            if other_lang in old_entry and isinstance(old_entry[other_lang], dict):
                copied = dict(old_entry[other_lang])
                if "live" not in copied and copied.get("status") == "ok":
                    copied["live"] = _slot_is_live(prev, copied)
                base_entry[other_lang] = copied
        chunks_map[i] = base_entry

    def build_manifest() -> dict:
        ordered = [chunks_map[i] for i in range(1, len(segments) + 1)]
        present_langs = [
            l for l in ("en", "hi")
            if l in langs or any(l in c for c in ordered)
        ]
        has_live = any(
            isinstance(c.get(l), dict) and c[l].get("live") is True
            for c in ordered for l in present_langs
        )
        return {
            "chapter": args.chapter,
            "model": args.model,
            "voice": args.voice,
            "style": args.style,
            "emotion_styles": use_emotions,
            "langs": present_langs,
            "dry_run": args.dry_run and not has_live,
            "delay_s": args.delay_s,
            "daily_budget": args.daily_budget,
            "chunks": ordered,
        }

    failures = 0
    calls_made = 0
    last_call_started: float | None = None
    quota_exhausted = False
    dirty = False

    try:
        for i, seg in enumerate(segments, 1):
            if i not in selected_chunks:
                continue
            entry = chunks_map[i]
            for lang in langs:
                if quota_exhausted:
                    break
                transcript, emotion, eff_style, digest = effective_for(seg, lang)
                wav_path = out_dirs[lang] / f"chunk_{i:0{width}d}.wav"
                old_slot = prev_by_index.get(i, {}).get(lang)
                slot: dict = {
                    "chars": len(transcript),
                    "file": wav_path.relative_to(ch_dir).as_posix(),
                }
                if emotion:
                    slot["emotion"] = emotion
                entry[lang] = slot
                if not transcript:
                    slot.update(status="skipped-empty", duration_s=0.0)
                    dirty = True
                    continue
                try:
                    if reusable(i, lang, wav_path, transcript, digest):
                        source = "reused"
                        is_live = _slot_is_live(prev, old_slot) if args.dry_run else True
                        kept_hash = (old_slot.get("hash")
                                     if isinstance(old_slot, dict) and old_slot.get("hash")
                                     else (digest if is_live else None))
                        slot.update(
                            status="ok",
                            source=source,
                            live=is_live,
                            bytes=wav_path.stat().st_size,
                            duration_s=round(wav_duration_s(wav_path), 2),
                        )
                        if kept_hash:
                            slot["hash"] = kept_hash
                        if isinstance(old_slot, dict) and old_slot.get("warnings"):
                            slot["warnings"] = list(old_slot["warnings"])
                        dirty = True
                        continue

                    if args.dry_run:
                        wav_bytes = silent_wav()
                        _write_atomic_bytes(wav_path, wav_bytes)
                        slot.update(
                            status="ok",
                            source="dry-run",
                            live=False,
                            bytes=wav_path.stat().st_size,
                            duration_s=round(wav_duration_s(wav_path), 2),
                        )
                        dirty = True
                        continue

                    # Live synthesis with wall-clock pacing between call starts.
                    if last_call_started is not None and args.delay_s > 0:
                        wait_s = args.delay_s - (clock() - last_call_started)
                        if wait_s > 0:
                            pace(wait_s)
                    last_call_started = clock()
                    calls_made += 1

                    raw_wav = synthesize(
                        api_key, args.model, args.voice, eff_style, transcript)
                    stats = inspect_wav(raw_wav, chars=len(transcript))
                    final_wav = pad_trailing_silence(
                        raw_wav, args.min_trail_silence)
                    _write_atomic_bytes(wav_path, final_wav)
                    dur_s = round(wav_duration_s(wav_path), 2)

                    slot.update(
                        status="ok",
                        source="synthesized",
                        live=True,
                        hash=digest,
                        bytes=wav_path.stat().st_size,
                        duration_s=dur_s,
                    )
                    if eff_style != args.style:
                        slot["style"] = eff_style
                    if stats["warnings"]:
                        slot["warnings"] = stats["warnings"]
                    dirty = True
                    _write_atomic_json(manifest_path, build_manifest())

                    warn_note = (f" WARN={','.join(stats['warnings'])}"
                                 if stats["warnings"] else "")
                    emo_note = f", {emotion}" if emotion else ""
                    print(f"  [{calls_made}/{needs_call}] chunk_{i:0{width}d} "
                          f"[{lang}] {dur_s:.2f}s (synthesized{emo_note})"
                          f"{warn_note}", flush=True)
                except QuotaExhaustedError as e:
                    failures += 1
                    quota_exhausted = True
                    slot.update(status=f"error: {e}", live=False)
                    dirty = True
                    _write_atomic_json(manifest_path, build_manifest())
                    print(f"chunk {i} [{lang}] failed (daily quota exhausted): "
                          f"{e}\nstopping early - re-run after quota reset to "
                          f"resume remaining chunks",
                          file=sys.stderr, flush=True)
                    break
                except Exception as e:  # best-effort per chunk; keep going
                    failures += 1
                    slot.update(status=f"error: {e}", live=False)
                    dirty = True
                    _write_atomic_json(manifest_path, build_manifest())
                    print(f"chunk {i} [{lang}] failed: {e}",
                          file=sys.stderr, flush=True)
            if quota_exhausted:
                break
    except KeyboardInterrupt:
        print("\ninterrupted - saving manifest progress",
              file=sys.stderr, flush=True)
        if dirty:
            _write_atomic_json(manifest_path, build_manifest())
        return 1

    manifest = build_manifest()
    _write_atomic_json(manifest_path, manifest)
    total = len(selected_chunks) * len(langs)
    ok = sum(
        1 for i in selected_chunks for lang in langs
        if isinstance(chunks_map[i].get(lang), dict)
        and chunks_map[i][lang].get("status") == "ok"
    )
    print(f"audio_{args.lang}: {ok}/{total} chunks ok -> "
          f"{manifest_path.relative_to(myth_root)}", flush=True)

    qa_failed = False
    if args.verify_audio:
        import gemini_decision as gd
        try:
            rep = gd.verify_chapter_audio(
                myth_root,
                args.chapter,
                lang=args.lang,
                chunks_spec=args.chunks,
                dry_run=args.dry_run,
                model=args.decision_model or None,
            )
            if args.dry_run:
                print(
                    f"audio_qa (dry-run): {rep['chunks_planned']} chunks planned, "
                    f"est ~{rep['est_input_tokens']} tokens (${rep['est_usd']:.5f})",
                    flush=True,
                )
            else:
                s = rep["summary"]
                print(
                    f"audio_qa ({rep['model']}): pass={s['passed']} review={s['review']} "
                    f"flag={s['flagged']} errors={s['errors']} "
                    f"(${s['est_usd']:.5f}) -> {rep['report_file']}",
                    flush=True,
                )
                for lg, cmd in (rep.get("redo_commands") or {}).items():
                    print(f"  redo [{lg}]: {cmd}", flush=True)
                if s["flagged"] or s["review"] or s["missing_wavs"] or s["errors"]:
                    qa_failed = True
        except Exception as e:
            print(f"audio_qa failed: {e}", file=sys.stderr, flush=True)
            qa_failed = True

    return 1 if (failures or qa_failed) else 0


if __name__ == "__main__":
    raise SystemExit(generate())
