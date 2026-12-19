#!/usr/bin/env python3
"""MythologyMuse - standalone Gemini TTS audio generator (NOT part of run_chapter).

Reads a chapter's `script_<chapter>.json` (list of {text (Hindi), text_en
(English)} segments) and synthesizes one WAV per segment per language, for
later video assembly. Trigger it explicitly; nothing in the text pipeline
calls this module.

Model (default):
    gemini-3.8-flash-tts - Google's flagship creative TTS model (used for both
    story narration and 2-host Q&A reflection chunks). Override with
    GEMINI_TTS_MODEL (and optionally GEMINI_TTS_DISCUSSION_MODEL).

Transport (default: 50%-off Gemini Batch API):
    By default, live runs submit all needed chunks asynchronously to
    `POST {GEMINI_BASE_URL}/models/{model}:batchGenerateContent` via a Files API
    JSONL upload (stdlib urllib only - no new dependencies), track jobs in
    `audio_batches_<chapter>.json`, poll until completion, and decode/pad every
    WAV into `audio_<lang>/`. Pass `--no-wait` to submit and exit immediately,
    `--collect [batch_name]` to resume/collect pending batch jobs, or
    `--realtime` to opt out of Batch API and run sequential synchronous
    `POST {GEMINI_BASE_URL}/interactions` calls. Key via GEMINI_TTS_API_KEY
    (or GEMINI_API_KEY).

Gate: refuses (rc=2, no network, no writes) when any transcript still
carries a spoken structural label (प्रश्न:/Question: etc. - the same
literals podcast_stage bans): TTS reads every word, so synthesizing that
text would bake the distraction into the audio. Fix the script first.

Outputs (under <mythology>/outputs/<chapter>/):
    audio_en/chunk_001.wav ...   one WAV per script segment (English)
    audio_hi/chunk_001.wav ...   one WAV per script segment (Hindi)
    audio_manifest_<chapter>.json  chunk -> file map + durations + run config
    audio_batches_<chapter>.json   Gemini Batch API job ledger (batch mode)

Usage:
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang en
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang both
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --no-wait
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --collect
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --chunks 9,15 --redo
    python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --realtime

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
DEFAULT_MODEL = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
BASE_URL = os.getenv("GEMINI_BASE_URL",
                     "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
DEFAULT_VOICE = os.getenv("GEMINI_TTS_VOICE", "Leda")
DEFAULT_STYLE = os.getenv(
    "GEMINI_TTS_STYLE", "calm, steady mythological storytelling narration")
DEFAULT_DISCUSSION_MODEL = os.getenv(
    "GEMINI_TTS_DISCUSSION_MODEL", "gemini-3.8-flash-tts")
DEFAULT_DISCUSSION_VOICE = os.getenv("GEMINI_TTS_DISCUSSION_VOICE", "")
DEFAULT_COHOST_VOICE = os.getenv("GEMINI_TTS_COHOST_VOICE", "Puck")
DEFAULT_DISCUSSION_MODE = os.getenv("GEMINI_TTS_DISCUSSION_MODE", "banter")
DEFAULT_QUESTION_STYLE = os.getenv(
    "GEMINI_TTS_QUESTION_STYLE",
    "curious, engaged podcast co-host asking a thoughtful question",
)
DEFAULT_COHOST_STYLE = os.getenv(
    "GEMINI_TTS_COHOST_STYLE",
    "thoughtful, conversational podcast co-host connecting the insight to modern life",
)
DEFAULT_ANSWER_STYLE = os.getenv(
    "GEMINI_TTS_ANSWER_STYLE",
    "warm, reflective mythological insight and commentary",
)
TIMEOUT_S = int(os.getenv("GEMINI_TTS_TIMEOUT", "300"))
MAX_RETRIES = 3
# Tier 1 pacing/budget (used by --realtime synchronous fallback).
# Confirmed Tier 1 quota for Gemini 3.8 TTS: 10 RPM / 10k TPM / 100 RPD per model.
# Default pacing keeps >=7s between request starts -> at most ~8.5 RPM even if
# synthesis returns instantly (10 RPM allows one call per 6s; +1s rolling margin).
DEFAULT_DELAY_S = float(os.getenv("GEMINI_TTS_DELAY_S", "7.0"))
DEFAULT_DAILY_BUDGET = int(os.getenv("GEMINI_TTS_DAILY_BUDGET", "100"))
DEFAULT_MIN_TRAIL_SILENCE_S = float(
    os.getenv("GEMINI_TTS_MIN_TRAIL_SILENCE_S", "0.35"))
DEFAULT_POLL_S = int(os.getenv("GEMINI_TTS_POLL_S", "15"))

BATCH_SUCCEEDED_STATES = {
    "JOB_STATE_SUCCEEDED",
    "BATCH_STATE_SUCCEEDED",
    "JOB_STATE_PARTIALLY_SUCCEEDED",
    "BATCH_STATE_PARTIALLY_SUCCEEDED",
}
BATCH_FAILED_STATES = {
    "JOB_STATE_FAILED",
    "BATCH_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "BATCH_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
    "BATCH_STATE_EXPIRED",
}
BATCH_TERMINAL_STATES = BATCH_SUCCEEDED_STATES | BATCH_FAILED_STATES

# Official Gemini Batch API (50% off) USD rates per 1M tokens: (text_in, audio_out).
# Introductory rates apply through 2026-12-31; standard rates apply from 2027-01-01.
_BATCH_TTS_RATES_2026 = {
    "gemini-3.8-flash-tts": (0.25, 4.50),
    "gemini-3.8-flash-lite-tts": (0.25, 3.00),
}
_BATCH_TTS_RATES_2027 = {
    "gemini-3.8-flash-tts": (0.50, 9.00),
    "gemini-3.8-flash-lite-tts": (0.50, 6.00),
}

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


def split_discussion_qa(transcript: str) -> tuple[str, str] | None:
    """Split a label-free discussion chunk into (question, answer) turns.

    MythologyMuse discussion chunks open with a question ending in '?'
    followed immediately by the reflective answer. Returns None if no clean
    two-turn split exists (caller falls back to single-speaker synthesis).
    """
    text = (transcript or "").strip()
    q_idx = text.find("?")
    if q_idx == -1:
        return None
    question = text[: q_idx + 1].strip()
    answer = text[q_idx + 1:].strip()
    if len(question) < 6 or len(answer) < 12:
        return None
    return question, answer


_TAKEAWAY_HINTS = (
    "this week",
    "try this",
    "today,",
    "ask yourself",
    "next time",
    "pick one",
    "write down",
    "once a day",
    "before you",
    "इस सप्ताह",
    "करके देखें",
    "आज ",
    "अगली बार",
    "खुद से पूछें",
    "अपने आप से पूछें",
    "ध्यान दें",
)


def split_discussion_turns(
    transcript: str,
    *,
    mode: str = "banter",
    max_monologue_words: int = 55,
) -> list[tuple[str, str]] | None:
    """Split a label-free discussion chunk into alternating `(role, text)` turns.

    Roles are ``"question"`` (co-host question), ``"cohost"`` (co-host modern
    bridge/counterpoint), and ``"answer"`` (Kavya reflection & takeaway).
    Preserves every word verbatim (zero invented text, zero spoken labels).

    - ``mode="qa"``: strict 2-turn ``(question, answer)`` split at first ``?``.
    - ``mode="banter"``: splits multi-question chunks on every ``?`` sentence,
      and breaks long 60-80s monologues (> ``max_monologue_words`` words, >=3
      sentences after the opening ``?``) into a 4-turn back-and-forth exchange
      where Kavya always lands the closing takeaway.
    """
    qa = split_discussion_qa(transcript)
    if qa is None:
        return None
    q_text, a_text = qa
    eff_mode = (mode or "banter").strip().lower()
    if eff_mode == "qa":
        return [("question", q_text), ("answer", a_text)]

    sents = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", a_text) if s.strip()]
    if len(sents) < 2:
        return [("question", q_text), ("answer", a_text)]

    # Path A: explicit follow-up questions inside the body -> alternate Q/A turns.
    has_followup_q = any(s.endswith("?") for s in sents[:-1])
    if has_followup_q:
        turns: list[tuple[str, str]] = [("question", q_text)]
        buf: list[str] = []
        for s in sents:
            if s.endswith("?") and buf:
                turns.append(("answer", " ".join(buf)))
                buf = []
                turns.append(("question", s))
            elif s.endswith("?") and turns[-1][0] == "question":
                turns[-1] = ("question", f"{turns[-1][1]} {s}")
            else:
                buf.append(s)
        if buf:
            turns.append(("answer", " ".join(buf)))
        if len(turns) >= 2:
            return turns

    # Path B: long single-question monologue -> 4-turn Q -> Kavya -> Co-host bridge -> Kavya takeaway.
    if len(sents) < 3 or len(a_text.split()) <= max_monologue_words:
        return [("question", q_text), ("answer", a_text)]

    n = len(sents)
    takeaway_idx: int | None = None
    for idx in range(max(2, n - 2), n):
        low = sents[idx].lower()
        if any(h in low for h in _TAKEAWAY_HINTS):
            takeaway_idx = idx
            break

    if takeaway_idx is not None and takeaway_idx >= 2:
        bridge_start = max(1, takeaway_idx - (2 if takeaway_idx >= 4 else 1))
        kavya_1 = " ".join(sents[:bridge_start]).strip()
        cohost_mid = " ".join(sents[bridge_start:takeaway_idx]).strip()
        kavya_2 = " ".join(sents[takeaway_idx:]).strip()
    else:
        cut1 = max(1, int(round(n * 0.42)))
        cut2 = max(cut1 + 1, min(n - 1, int(round(n * 0.72))))
        kavya_1 = " ".join(sents[:cut1]).strip()
        cohost_mid = " ".join(sents[cut1:cut2]).strip()
        kavya_2 = " ".join(sents[cut2:]).strip()

    if kavya_1 and cohost_mid and kavya_2:
        return [
            ("question", q_text),
            ("answer", kavya_1),
            ("cohost", cohost_mid),
            ("answer", kavya_2),
        ]
    return [("question", q_text), ("answer", a_text)]


def detect_narration_count(chapter_dir: Path, chapter: str,
                           total_segments: int) -> int | None:
    """Return index where discussion chunks begin, using sibling stage files."""
    narr_path = chapter_dir / f"narration_{chapter}.json"
    if narr_path.is_file():
        try:
            narr = json.loads(narr_path.read_text(encoding="utf-8"))
            if isinstance(narr, list) and 0 <= len(narr) <= total_segments:
                return len(narr)
        except (json.JSONDecodeError, OSError):
            pass
    disc_path = chapter_dir / f"discussion_{chapter}.json"
    if disc_path.is_file():
        try:
            disc = json.loads(disc_path.read_text(encoding="utf-8"))
            if isinstance(disc, list) and 0 <= len(disc) <= total_segments:
                return total_segments - len(disc)
        except (json.JSONDecodeError, OSError):
            pass
    return None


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


def synth_multispeaker_request_body(
    model: str,
    turns: list[tuple[str, str, str]],
    speakers: list[tuple[str, str]],
) -> dict:
    """Build an Interactions API multi-speaker TTS payload.

    Each turn is ``(speaker_name, style, text)``; ``speakers`` maps each
    ``(speaker_name, prebuilt_voice)``. Speaker names stay strictly in
    ``speech_metadata`` annotations so no spoken label ever enters ``text``.
    """
    return {
        "model": model,
        "input": [{
            "type": "user_input",
            "content": [
                {
                    "type": "text",
                    "text": text,
                    "annotations": [{
                        "type": "speech_metadata",
                        "speaker": speaker,
                        "style": style,
                    }],
                }
                for speaker, style, text in turns
            ],
        }],
        "response_format": {"type": "audio"},
        "generation_config": {
            "speech_config": [
                {"speaker": speaker, "voice": voice}
                for speaker, voice in speakers
            ],
        },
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


def batch_single_request_body(voice: str, style: str,
                              transcript: str) -> dict:
    """Build a v1beta GenerateContentRequest body for single-speaker TTS."""
    part: dict = {"text": transcript}
    if (style or "").strip():
        part["speechMetadata"] = {"style": style.strip()}
    return {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice},
                },
            },
        },
    }


def batch_multispeaker_request_body(
    turns: list[tuple[str, str, str]],
    speakers: list[tuple[str, str]],
) -> dict:
    """Build a v1beta GenerateContentRequest body for multi-speaker TTS."""
    parts: list[dict] = []
    for speaker, style, text in turns:
        meta: dict = {"speaker": speaker}
        if (style or "").strip():
            meta["style"] = style.strip()
        parts.append({"text": text, "speechMetadata": meta})
    return {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "multiSpeakerVoiceConfig": {
                    "speakerVoiceConfigs": [
                        {
                            "speaker": speaker,
                            "voiceConfig": {
                                "prebuiltVoiceConfig": {"voiceName": voice},
                            },
                        }
                        for speaker, voice in speakers
                    ],
                },
            },
        },
    }


def extract_generate_content_audio(payload: dict) -> bytes:
    """Pull the last audio inlineData block out of a generateContent response."""
    found: bytes | None = None
    fallback: bytes | None = None
    for cand in payload.get("candidates", []) or []:
        content = cand.get("content") if isinstance(cand, dict) else None
        for part in (content.get("parts") if isinstance(content, dict) else None) or []:
            if not isinstance(part, dict):
                continue
            inl = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inl, dict) or not inl.get("data"):
                continue
            raw = base64.b64decode(inl["data"])
            mime = str(inl.get("mimeType") or inl.get("mime_type") or "").lower()
            if not mime or mime.startswith("audio/"):
                found = raw
            else:
                fallback = raw
    audio_bytes = found if found is not None else fallback
    if audio_bytes is None:
        pf = payload.get("promptFeedback") or {}
        block = pf.get("blockReason")
        reasons = [
            c.get("finishReason")
            for c in (payload.get("candidates") or [])
            if isinstance(c, dict) and c.get("finishReason")
        ]
        detail = []
        if block:
            detail.append(f"blockReason={block}")
        if reasons:
            detail.append(f"finishReason={','.join(str(r) for r in reasons)}")
        suffix = f" ({'; '.join(detail)})" if detail else ""
        raise ValueError(
            f"no audio block in generateContent response{suffix}: "
            f"{str(payload)[:260]}"
        )
    return audio_bytes


def build_batch_jsonl(items: list[dict]) -> str:
    """Serialize planned TTS batch items to Gemini Batch API JSONL text."""
    lines = [
        json.dumps(
            {"key": it["key"], "request": it["request"]},
            ensure_ascii=False,
        )
        for it in items
    ]
    return "\n".join(lines) + ("\n" if lines else "")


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


def synthesize_payload(api_key: str, payload: dict,
                       base_url: str | None = None,
                       timeout_s: int | None = None) -> bytes:
    """POST a TTS /interactions payload -> validated WAV bytes with retries."""
    url = (base_url or os.getenv("GEMINI_BASE_URL", BASE_URL)).rstrip("/")
    req_timeout = timeout_s if timeout_s is not None else int(
        os.getenv("GEMINI_TTS_TIMEOUT", str(TIMEOUT_S)))
    body = json.dumps(payload).encode("utf-8")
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


def synthesize(api_key: str, model: str, voice: str, style: str,
               transcript: str, base_url: str | None = None,
               timeout_s: int | None = None) -> bytes:
    """One transcript -> validated WAV bytes, with retries on 429/5xx."""
    return synthesize_payload(
        api_key,
        synth_request_body(model, voice, style, transcript),
        base_url=base_url,
        timeout_s=timeout_s,
    )


def synthesize_multispeaker(
    api_key: str,
    model: str,
    turns: list[tuple[str, str, str]],
    speakers: list[tuple[str, str]],
    base_url: str | None = None,
    timeout_s: int | None = None,
) -> bytes:
    """Multi-speaker dialogue turns -> validated WAV bytes, with retries."""
    return synthesize_payload(
        api_key,
        synth_multispeaker_request_body(model, turns, speakers),
        base_url=base_url,
        timeout_s=timeout_s,
    )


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


# --- Gemini Batch API (50%-off async :batchGenerateContent) -------------------
def _api_origin(base_url: str) -> str:
    """Strip `/v1beta` or `/v1` suffix to get Files API upload/download origin."""
    b = base_url.rstrip("/")
    for suffix in ("/v1beta", "/v1"):
        if b.endswith(suffix):
            return b[:-len(suffix)]
    return b


def _batch_base_url(base_url: str | None = None) -> str:
    return (base_url or os.getenv("GEMINI_BASE_URL", BASE_URL)).rstrip("/")


def upload_batch_jsonl(
    jsonl_bytes: bytes,
    display_name: str,
    api_key: str,
    base_url: str | None = None,
    timeout_s: int | None = None,
) -> dict:
    """Upload batch JSONL bytes to Gemini Files API (2-step resumable)."""
    origin = _api_origin(_batch_base_url(base_url))
    req_timeout = timeout_s if timeout_s is not None else int(
        os.getenv("GEMINI_TTS_TIMEOUT", str(TIMEOUT_S)))
    start_url = f"{origin}/upload/v1beta/files"
    meta_bytes = json.dumps(
        {"file": {"display_name": display_name}}
    ).encode("utf-8")
    req_start = urllib.request.Request(
        start_url,
        data=meta_bytes,
        headers={
            "x-goog-api-key": api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(len(jsonl_bytes)),
            "X-Goog-Upload-Header-Content-Type": "application/jsonl",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req_start, timeout=req_timeout) as resp:
            upload_url = (
                resp.headers.get("x-goog-upload-url")
                or resp.headers.get("X-Goog-Upload-URL")
            )
    except urllib.error.HTTPError as e:
        detail, _, _ = http_error_detail(e)
        raise RuntimeError(f"Files API start failed: {detail}") from e
    if not upload_url:
        raise RuntimeError("Files API start returned no x-goog-upload-url header")

    req_up = urllib.request.Request(
        upload_url,
        data=jsonl_bytes,
        headers={
            "Content-Length": str(len(jsonl_bytes)),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req_up, timeout=req_timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail, _, _ = http_error_detail(e)
        raise RuntimeError(f"Files API upload failed: {detail}") from e
    fobj = body.get("file") if isinstance(body, dict) and "file" in body else body
    if not isinstance(fobj, dict) or not fobj.get("name"):
        raise RuntimeError(
            f"Files API upload returned unexpected body: {str(body)[:240]}"
        )
    return fobj


def create_batch_job(
    *,
    model: str,
    input_file_name: str,
    display_name: str,
    api_key: str,
    base_url: str | None = None,
    timeout_s: int | None = None,
) -> dict:
    """POST `{base_url}/models/{model}:batchGenerateContent` with JSONL file."""
    url = f"{_batch_base_url(base_url)}/models/{model}:batchGenerateContent"
    req_timeout = timeout_s if timeout_s is not None else min(
        180, int(os.getenv("GEMINI_TTS_TIMEOUT", str(TIMEOUT_S))))
    payload = {
        "batch": {
            "display_name": display_name,
            "input_config": {"file_name": input_file_name},
        }
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail, _, _ = http_error_detail(e)
        raise RuntimeError(f"Batch create failed: {detail}") from e


def get_batch_job(
    batch_name: str,
    api_key: str,
    base_url: str | None = None,
    timeout_s: int = 60,
) -> dict:
    """GET `{base_url}/{batch_name}` batch job status."""
    url = f"{_batch_base_url(base_url)}/{batch_name.lstrip('/')}"
    req = urllib.request.Request(
        url,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail, _, _ = http_error_detail(e)
        raise RuntimeError(f"Batch status failed: {detail}") from e


def download_batch_results(
    file_name: str,
    api_key: str,
    base_url: str | None = None,
    timeout_s: int | None = None,
) -> str:
    """Download JSONL batch results via Files API `:download?alt=media`."""
    origin = _api_origin(_batch_base_url(base_url))
    req_timeout = timeout_s if timeout_s is not None else max(
        300, int(os.getenv("GEMINI_TTS_TIMEOUT", str(TIMEOUT_S))))
    url = f"{origin}/download/v1beta/{file_name.lstrip('/')}:download?alt=media"
    req = urllib.request.Request(url, headers={"x-goog-api-key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        detail, _, _ = http_error_detail(e)
        raise RuntimeError(f"Batch download failed: {detail}") from e


def batch_state(job: dict) -> str:
    """Extract normalized `BATCH_STATE_*` / `JOB_STATE_*` from a batch job."""
    if not isinstance(job, dict):
        return "UNKNOWN"
    meta = job.get("metadata") or {}
    return str(meta.get("state") or job.get("state") or "UNKNOWN")


def batch_responses_file(job: dict) -> str | None:
    """Extract output JSONL file name from a completed batch job."""
    if not isinstance(job, dict):
        return None
    resp = job.get("response") or {}
    dest = job.get("dest") or {}
    return (
        resp.get("responsesFile")
        or resp.get("responses_file")
        or dest.get("fileName")
        or dest.get("file_name")
    )


def batch_inlined_responses(job: dict) -> list[dict] | None:
    """Extract inlinedResponses list if the batch returned inline responses."""
    if not isinstance(job, dict):
        return None
    resp = job.get("response") or {}
    inlined = resp.get("inlinedResponses")
    if isinstance(inlined, dict):
        inlined = inlined.get("inlinedResponses")
    if isinstance(inlined, list):
        return inlined
    return None


def summarize_batch_usage(rows: list[dict], model: str) -> dict:
    """Aggregate token usage and estimated 50%-off Batch API USD cost."""
    prompt_toks = 0
    audio_toks = 0
    counted = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        resp = row.get("response") if isinstance(row.get("response"), dict) else row
        um = resp.get("usageMetadata") if isinstance(resp, dict) else None
        if not isinstance(um, dict):
            continue
        counted += 1
        prompt_toks += int(um.get("promptTokenCount") or 0)
        cand_details = um.get("candidatesTokensDetails") or []
        row_audio = sum(
            int(d.get("tokenCount") or 0)
            for d in cand_details
            if isinstance(d, dict) and str(d.get("modality", "")).upper() == "AUDIO"
        )
        if row_audio == 0:
            row_audio = int(um.get("candidatesTokenCount") or 0)
        audio_toks += row_audio
    rates_tbl = (
        _BATCH_TTS_RATES_2026
        if time.gmtime().tm_year <= 2026
        else _BATCH_TTS_RATES_2027
    )
    in_rate, out_rate = rates_tbl.get(model, (0.25, 4.50))
    est_usd = (prompt_toks * in_rate + audio_toks * out_rate) / 1_000_000.0
    return {
        "responses_with_usage": counted,
        "prompt_tokens": prompt_toks,
        "audio_output_tokens": audio_toks,
        "est_usd": round(est_usd, 6),
    }


def batch_ledger_path(ch_dir: Path, chapter: str) -> Path:
    return ch_dir / f"audio_batches_{chapter}.json"


def read_batch_ledger(ch_dir: Path, chapter: str) -> list[dict]:
    p = batch_ledger_path(ch_dir, chapter)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def write_batch_ledger(ch_dir: Path, chapter: str, entries: list[dict]) -> None:
    ch_dir.mkdir(parents=True, exist_ok=True)
    p = batch_ledger_path(ch_dir, chapter)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, p)


def apply_batch_results(
    ch_dir: Path,
    entry: dict,
    chunks_map: dict[int, dict],
    *,
    jsonl_text: str | None = None,
    inlined_responses: list[dict] | None = None,
    default_style: str = "",
    min_trail_silence: float = DEFAULT_MIN_TRAIL_SILENCE_S,
) -> dict:
    """Decode TTS batch output, write/pad WAVs atomically, update chunks_map."""
    items = entry.get("items") or []
    items_by_key = {it["key"]: it for it in items}
    rows: list[dict] = []
    if jsonl_text is not None:
        for ln in jsonl_text.splitlines():
            ln = ln.strip()
            if ln:
                rows.append(json.loads(ln))
    elif inlined_responses is not None:
        for item in inlined_responses:
            if isinstance(item, dict):
                rows.append(item)

    saved: list[dict] = []
    errors: list[dict] = []
    seen_keys: set[str] = set()
    batch_name = str(entry.get("batch_name") or "")

    for idx, row in enumerate(rows):
        key = row.get("key")
        if not key and idx < len(items):
            key = items[idx]["key"]
        meta = items_by_key.get(key)
        if not meta:
            errors.append({"key": key, "error": "unknown batch key"})
            continue
        seen_keys.add(key)
        chunk_idx = int(meta["index"])
        lang = str(meta["lang"])
        rel_file = str(meta["file"])
        wav_path = ch_dir / rel_file
        chunk_entry = chunks_map.setdefault(chunk_idx, {"index": chunk_idx})

        slot: dict = {
            "chars": int(meta.get("chars") or 0),
            "file": rel_file,
        }
        if meta.get("emotion"):
            slot["emotion"] = meta["emotion"]
        if meta.get("mode") == "multi-speaker":
            slot["mode"] = "multi-speaker"
            slot["model"] = meta.get("model") or entry.get("model")
            if meta.get("voices"):
                slot["voices"] = dict(meta["voices"])
            if meta.get("turn_count"):
                slot["turn_count"] = int(meta["turn_count"])
            if meta.get("discussion_mode"):
                slot["discussion_mode"] = str(meta["discussion_mode"])
        chunk_entry[lang] = slot

        if row.get("error"):
            err_msg = str(row["error"])[:300]
            slot.update(status=f"error: {err_msg}", live=False)
            errors.append({"key": key, "index": chunk_idx, "lang": lang, "error": err_msg})
            continue

        try:
            resp = row.get("response") if isinstance(row.get("response"), dict) else row
            raw_audio = extract_generate_content_audio(resp)
            raw_wav = ensure_wav(raw_audio)
            stats = inspect_wav(raw_wav, chars=int(meta.get("chars") or 0))
            final_wav = pad_trailing_silence(raw_wav, min_trail_silence)
            wav_path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic_bytes(wav_path, final_wav)
            dur_s = round(wav_duration_s(wav_path), 2)
            slot.update(
                status="ok",
                source="batch",
                live=True,
                hash=meta["digest"],
                bytes=wav_path.stat().st_size,
                duration_s=dur_s,
                batch_name=batch_name,
            )
            eff_style = meta.get("style", "")
            if eff_style and eff_style != default_style:
                slot["style"] = eff_style
            if stats["warnings"]:
                slot["warnings"] = stats["warnings"]
            saved.append({
                "key": key,
                "index": chunk_idx,
                "lang": lang,
                "file": rel_file,
                "duration_s": dur_s,
                "warnings": stats["warnings"],
            })
            warn_note = (f" WARN={','.join(stats['warnings'])}"
                         if stats["warnings"] else "")
            emo_note = f", {meta['emotion']}" if meta.get("emotion") else ""
            ms_note = ", 2-host" if meta.get("mode") == "multi-speaker" else ""
            print(f"  [batch] {key} {dur_s:.2f}s (batch{emo_note}{ms_note})"
                  f"{warn_note}", flush=True)
        except Exception as e:
            slot.update(status=f"error: {e}", live=False)
            errors.append({"key": key, "index": chunk_idx, "lang": lang, "error": str(e)})
            print(f"chunk {chunk_idx} [{lang}] failed in batch: {e}",
                  file=sys.stderr, flush=True)

    # Mark any requested item missing from batch output as failed.
    for meta in items:
        key = meta["key"]
        if key in seen_keys:
            continue
        chunk_idx = int(meta["index"])
        lang = str(meta["lang"])
        chunk_entry = chunks_map.setdefault(chunk_idx, {"index": chunk_idx})
        slot = {
            "chars": int(meta.get("chars") or 0),
            "file": str(meta["file"]),
            "status": "error: missing from batch output",
            "live": False,
        }
        chunk_entry[lang] = slot
        errors.append({
            "key": key,
            "index": chunk_idx,
            "lang": lang,
            "error": "missing from batch output",
        })

    usage = summarize_batch_usage(rows, str(entry.get("model") or ""))
    return {"saved": saved, "errors": errors, "usage_summary": usage}


def submit_audio_batch(
    ch_dir: Path,
    chapter: str,
    model: str,
    items: list[dict],
    *,
    api_key: str,
    meta: dict,
    base_url: str | None = None,
) -> tuple[dict, list[dict]]:
    """Upload TTS JSONL, submit `:batchGenerateContent` job, append ledger."""
    jsonl_text = build_batch_jsonl(items)
    tag = f"{chapter}_tts_{model.replace('/', '_')}_{int(time.time())}"
    fobj = upload_batch_jsonl(
        jsonl_text.encode("utf-8"),
        f"{tag}.jsonl",
        api_key=api_key,
        base_url=base_url,
    )
    job = create_batch_job(
        model=model,
        input_file_name=fobj["name"],
        display_name=f"mythologymuse-{tag}",
        api_key=api_key,
        base_url=base_url,
    )
    batch_name = str(job.get("name") or "")
    if not batch_name:
        raise RuntimeError(f"Batch API returned no job name: {str(job)[:300]}")

    ledger = read_batch_ledger(ch_dir, chapter)
    ledger_items = [
        {k: v for k, v in it.items() if k != "request"}
        for it in items
    ]
    entry: dict = {
        "batch_name": batch_name,
        "chapter": chapter,
        "model": model,
        "input_file": fobj["name"],
        "state": batch_state(job),
        "submitted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "collected": False,
        "items": ledger_items,
        **meta,
    }
    ledger.append(entry)
    write_batch_ledger(ch_dir, chapter, ledger)
    return entry, ledger


def collect_audio_batch_entry(
    ch_dir: Path,
    chapter: str,
    ledger: list[dict],
    entry: dict,
    chunks_map: dict[int, dict],
    *,
    api_key: str,
    wait: bool = True,
    poll_s: int = DEFAULT_POLL_S,
    default_style: str = "",
    min_trail_silence: float = DEFAULT_MIN_TRAIL_SILENCE_S,
    base_url: str | None = None,
) -> tuple[int, dict]:
    """Poll (if `wait`), download, decode, and save WAVs for one batch entry.

    Returns `(rc, report)` where rc=0 on full success, rc=1 on pending/failed.
    """
    while True:
        job = get_batch_job(entry["batch_name"], api_key, base_url=base_url)
        st = batch_state(job)
        entry["state"] = st
        write_batch_ledger(ch_dir, chapter, ledger)
        if st in BATCH_TERMINAL_STATES:
            break
        if not wait:
            return 1, {
                "batch_name": entry["batch_name"],
                "state": st,
                "collected": False,
                "pending": True,
            }
        print(f"[batch] {entry['batch_name']} state={st}; waiting {poll_s}s...",
              file=sys.stderr, flush=True)
        pace(max(1, poll_s))

    if entry["state"] not in BATCH_SUCCEEDED_STATES:
        err = job.get("error") or entry["state"]
        for meta in entry.get("items") or []:
            chunk_idx = int(meta["index"])
            lang = str(meta["lang"])
            chunk_entry = chunks_map.setdefault(chunk_idx, {"index": chunk_idx})
            chunk_entry[lang] = {
                "chars": int(meta.get("chars") or 0),
                "file": str(meta["file"]),
                "status": f"error: batch {entry['state']}: {err}",
                "live": False,
            }
        entry["collected"] = True
        entry["collected_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        entry["error"] = err
        write_batch_ledger(ch_dir, chapter, ledger)
        return 1, {
            "batch_name": entry["batch_name"],
            "state": entry["state"],
            "error": err,
            "saved": [],
            "errors": [{"error": str(err)}],
        }

    resp_file = batch_responses_file(job)
    if resp_file:
        jsonl_text = download_batch_results(
            resp_file, api_key, base_url=base_url)
        res = apply_batch_results(
            ch_dir,
            entry,
            chunks_map,
            jsonl_text=jsonl_text,
            default_style=default_style,
            min_trail_silence=min_trail_silence,
        )
    else:
        inlined = batch_inlined_responses(job) or []
        res = apply_batch_results(
            ch_dir,
            entry,
            chunks_map,
            inlined_responses=inlined,
            default_style=default_style,
            min_trail_silence=min_trail_silence,
        )

    entry["collected"] = True
    entry["collected_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entry["failed_keys"] = [e["key"] for e in res["errors"] if e.get("key")]
    if res["usage_summary"]["responses_with_usage"]:
        entry["usage_summary"] = res["usage_summary"]
    write_batch_ledger(ch_dir, chapter, ledger)
    return (0 if not res["errors"] else 1), {
        "batch_name": entry["batch_name"],
        "state": entry["state"],
        "collected": True,
        "saved": res["saved"],
        "errors": res["errors"],
        "usage_summary": res["usage_summary"],
    }


def generate(argv: list[str] | None = None) -> int:
    # Load .env BEFORE reading env defaults so GEMINI_TTS_* overrides work.
    load_dotenv()

    env_model = os.getenv("GEMINI_TTS_MODEL", DEFAULT_MODEL)
    env_voice = os.getenv("GEMINI_TTS_VOICE", DEFAULT_VOICE)
    env_style = os.getenv("GEMINI_TTS_STYLE", DEFAULT_STYLE)
    env_disc_model = os.getenv(
        "GEMINI_TTS_DISCUSSION_MODEL", DEFAULT_DISCUSSION_MODEL)
    env_disc_voice = os.getenv(
        "GEMINI_TTS_DISCUSSION_VOICE", DEFAULT_DISCUSSION_VOICE)
    env_disc_mode = os.getenv(
        "GEMINI_TTS_DISCUSSION_MODE", DEFAULT_DISCUSSION_MODE)
    env_q_style = os.getenv(
        "GEMINI_TTS_QUESTION_STYLE", DEFAULT_QUESTION_STYLE)
    env_cohost_style = os.getenv(
        "GEMINI_TTS_COHOST_STYLE", DEFAULT_COHOST_STYLE)
    env_a_style = os.getenv(
        "GEMINI_TTS_ANSWER_STYLE", DEFAULT_ANSWER_STYLE)
    env_delay = float(os.getenv("GEMINI_TTS_DELAY_S", str(DEFAULT_DELAY_S)))
    env_budget = int(
        os.getenv("GEMINI_TTS_DAILY_BUDGET", str(DEFAULT_DAILY_BUDGET)))
    env_trail = float(os.getenv(
        "GEMINI_TTS_MIN_TRAIL_SILENCE_S", str(DEFAULT_MIN_TRAIL_SILENCE_S)))
    env_poll = int(os.getenv("GEMINI_TTS_POLL_S", str(DEFAULT_POLL_S)))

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
    ap.add_argument("--discussion-voice", default=env_disc_voice,
                    help="optional 2nd prebuilt voice for co-host banter "
                         "in discussion Q&A chunks (enables multi-speaker "
                         "dialogue; empty = single-speaker across chapter)")
    ap.add_argument("--two-host", action="store_true",
                    help=f"enable two-host discussion banter using {DEFAULT_COHOST_VOICE} "
                         f"as co-host voice (ignored if --discussion-voice is set)")
    ap.add_argument("--discussion-mode", choices=("banter", "qa"),
                    default=env_disc_mode if env_disc_mode in ("banter", "qa") else "banter",
                    help="two-host discussion turn pacing: 'banter' (default, breaks "
                         "long 65-80s reflections into 4-turn exchanges) or 'qa' (2-turn Q&A only)")
    ap.add_argument("--discussion-model", default=env_disc_model,
                    help="TTS model for multi-speaker discussion chunks "
                         f"(default {DEFAULT_DISCUSSION_MODEL})")
    ap.add_argument("--question-style", default=env_q_style,
                    help="speech_metadata style for Questioner turn in "
                         "multi-speaker discussion chunks")
    ap.add_argument("--cohost-style", default=env_cohost_style,
                    help="speech_metadata style for mid-passage co-host banter turns "
                         "in multi-speaker discussion chunks")
    ap.add_argument("--answer-style", default=env_a_style,
                    help="speech_metadata style for Kavya answer turn in "
                         "multi-speaker discussion chunks")
    ap.add_argument("--no-emotion-styles", action="store_true",
                    help="use flat --style instead of mapping script emotion "
                         "tags (<sad>, <happy>, <formal>, ...) into style")
    ap.add_argument("--model", default=env_model,
                    help=f"TTS model for narration (default {DEFAULT_MODEL})")
    ap.add_argument("--chunks", default="",
                    help="1-based chunk indices/ranges to process, e.g. '9,15' "
                         "or '1-10' (other chunks stay untouched in manifest)")
    ap.add_argument("--redo", action="store_true",
                    help="re-synthesize selected chunks even if WAV exists")
    ap.add_argument("--realtime", action="store_true",
                    help="opt out of 50%%-off Gemini Batch API and run "
                         "sequential real-time /interactions calls")
    ap.add_argument("--no-wait", action="store_true",
                    help="batch mode: submit async job(s) and exit immediately "
                         "(or check --collect status once without blocking)")
    ap.add_argument("--collect", nargs="?", const="pending", default="",
                    metavar="BATCH_NAME",
                    help="collect pending batch job(s) (or a specific batch_name) "
                         "recorded in audio_batches_<ch>.json")
    ap.add_argument("--poll-s", type=int, default=env_poll,
                    help="seconds between Gemini Batch API status polls "
                         f"(default {DEFAULT_POLL_S})")
    ap.add_argument("--delay-s", type=float, default=env_delay,
                    help="min seconds between live call starts (--realtime Tier 1 pacing)")
    ap.add_argument("--daily-budget", type=int, default=env_budget,
                    help="max NEW live syntheses per --realtime run; aborts above it "
                         "(Tier 1 is 100 RPD per TTS model)")
    ap.add_argument("--min-trail-silence", type=float, default=env_trail,
                    help="min trailing silence seconds on newly synthesized "
                         "WAVs so chunk joins have a clean breath (0=off)")
    ap.add_argument("--ignore-budget", action="store_true",
                    help="run --realtime even if planned syntheses exceed --daily-budget")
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

    if not args.collect:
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

    disc_voice = (args.discussion_voice or "").strip()
    if not disc_voice and args.two_host:
        disc_voice = os.getenv("GEMINI_TTS_COHOST_VOICE", DEFAULT_COHOST_VOICE).strip() or "Puck"
    disc_mode = (args.discussion_mode or "banter").strip().lower()

    def build_manifest(
        *,
        transport: str = "batchGenerateContent",
        model_override: str | None = None,
        voice_override: str | None = None,
        style_override: str | None = None,
        emotions_override: bool | None = None,
        disc_voice_override: str | None = None,
        disc_model_override: str | None = None,
    ) -> dict:
        ordered = [chunks_map[i] for i in range(1, len(segments) + 1)]
        present_langs = [
            l for l in ("en", "hi")
            if l in langs or any(l in c for c in ordered)
        ]
        has_live = any(
            isinstance(c.get(l), dict) and c[l].get("live") is True
            for c in ordered for l in present_langs
        )
        m_model = model_override or args.model
        m_voice = voice_override or args.voice
        m_style = style_override if style_override is not None else args.style
        m_emo = use_emotions if emotions_override is None else emotions_override
        m_dv = disc_voice if disc_voice_override is None else disc_voice_override
        m_dm = disc_model_override or args.discussion_model
        out_manifest: dict = {
            "chapter": args.chapter,
            "model": m_model,
            "voice": m_voice,
            "style": m_style,
            "emotion_styles": m_emo,
            "transport": transport,
            "langs": present_langs,
            "dry_run": args.dry_run and not has_live,
            "delay_s": args.delay_s,
            "daily_budget": args.daily_budget,
            "chunks": ordered,
        }
        if m_dv:
            out_manifest["discussion_voice"] = m_dv
            out_manifest["discussion_model"] = m_dm
            out_manifest["discussion_mode"] = disc_mode
        return out_manifest

    def _run_verify_audio() -> bool:
        if not args.verify_audio:
            return False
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
                return False
            s = rep["summary"]
            print(
                f"audio_qa ({rep['model']}): pass={s['passed']} review={s['review']} "
                f"flag={s['flagged']} errors={s['errors']} "
                f"(${s['est_usd']:.5f}) -> {rep['report_file']}",
                flush=True,
            )
            for lg, cmd in (rep.get("redo_commands") or {}).items():
                print(f"  redo [{lg}]: {cmd}", flush=True)
            return bool(s["flagged"] or s["review"] or s["missing_wavs"] or s["errors"])
        except Exception as e:
            print(f"audio_qa failed: {e}", file=sys.stderr, flush=True)
            return True

    def _collect_cmd_hint(batch_name: str = "") -> str:
        base = (f"python3 tools/generate_audio_gemini.py "
                f"--mythology {args.mythology} --chapter {args.chapter} --collect")
        return f"{base} {batch_name}" if batch_name else base

    # --- Collect existing async batch job(s) ---------------------------------
    if args.collect:
        ledger = read_batch_ledger(ch_dir, args.chapter)
        if not ledger:
            print(f"no audio batch ledger found: {batch_ledger_path(ch_dir, args.chapter)}",
                  file=sys.stderr)
            return 2
        if args.collect == "pending":
            targets = [e for e in ledger if not e.get("collected")]
            if not targets:
                print(f"all {len(ledger)} audio batch job(s) for {args.chapter} "
                      f"are already collected", flush=True)
                return 0
        else:
            targets = [e for e in ledger if e.get("batch_name") == args.collect]
            if not targets:
                print(f"batch job not found in ledger: {args.collect}",
                      file=sys.stderr)
                return 2

        failures = 0
        still_pending = False
        try:
            for entry in targets:
                rc_b, rep_b = collect_audio_batch_entry(
                    ch_dir,
                    args.chapter,
                    ledger,
                    entry,
                    chunks_map,
                    api_key=api_key,
                    wait=not args.no_wait,
                    poll_s=args.poll_s,
                    default_style=str(entry.get("style") or args.style),
                    min_trail_silence=float(
                        entry.get("min_trail_silence", args.min_trail_silence)),
                )
                if rep_b.get("pending"):
                    still_pending = True
                    print(f"[batch] {entry['batch_name']} state={rep_b['state']} "
                          f"(still running; resume with: "
                          f"{_collect_cmd_hint(entry['batch_name'])})",
                          flush=True)
                else:
                    if rc_b != 0:
                        failures += 1
                    usage = rep_b.get("usage_summary") or {}
                    u_str = (
                        f", {usage['prompt_tokens']}in/{usage['audio_output_tokens']}audio "
                        f"(~${usage['est_usd']:.4f} batch)"
                        if usage.get("responses_with_usage") else ""
                    )
                    print(f"[batch] {entry['batch_name']} state={rep_b['state']} "
                          f"saved={len(rep_b.get('saved') or [])} "
                          f"errors={len(rep_b.get('errors') or [])}{u_str}",
                          flush=True)
        except KeyboardInterrupt:
            print(f"\ninterrupted while polling - batch job(s) continue running "
                  f"server-side; resume with:\n  {_collect_cmd_hint()}",
                  file=sys.stderr, flush=True)
            return 1

        last_e = targets[-1]
        manifest = build_manifest(
            transport="batchGenerateContent",
            model_override=prev.get("model") or last_e.get("model"),
            voice_override=prev.get("voice") or last_e.get("voice"),
            style_override=prev.get("style") if "style" in prev else last_e.get("style"),
            emotions_override=prev.get("emotion_styles") if "emotion_styles" in prev else last_e.get("emotion_styles"),
            disc_voice_override=prev.get("discussion_voice") if "discussion_voice" in prev else last_e.get("discussion_voice"),
            disc_model_override=prev.get("discussion_model") or last_e.get("discussion_model"),
        )
        _write_atomic_json(manifest_path, manifest)
        if still_pending:
            return 1
        qa_failed = _run_verify_audio()
        return 1 if (failures or qa_failed) else 0

    out_dirs = {lang: assert_inside(
        myth_root, Path("outputs") / args.chapter / f"audio_{lang}")
        for lang in langs}
    width = max(3, len(str(len(segments))))
    narr_count = detect_narration_count(ch_dir, args.chapter, len(segments))

    def effective_for(i: int, seg: dict, lang: str) -> dict:
        raw = str(seg.get("text_en" if lang == "en" else "text", ""))
        emotion = extract_emotion_tag(raw)
        transcript = clean_transcript(raw)
        is_disc = (narr_count is not None and (i - 1) >= narr_count)
        role_turns = (
            split_discussion_turns(transcript, mode=disc_mode)
            if (disc_voice and is_disc)
            else None
        )
        if role_turns is not None:
            q_style = args.question_style.strip()
            ch_style = args.cohost_style.strip()
            a_style = resolve_style(args.answer_style, emotion, use_emotions)
            eff_model = args.discussion_model or args.model
            mapped_turns: list[tuple[str, str, str]] = []
            for role, text_part in role_turns:
                if role == "question":
                    mapped_turns.append(("Questioner", q_style, text_part))
                elif role == "cohost":
                    mapped_turns.append(("Questioner", ch_style, text_part))
                else:
                    mapped_turns.append(("Kavya", a_style, text_part))
            voice_key = f"{disc_voice}+{args.voice}"
            style_key = (
                f"{q_style}|{a_style}"
                if len(mapped_turns) <= 2
                else f"{disc_mode}:{len(mapped_turns)}t|{q_style}|{ch_style}|{a_style}"
            )
            digest = slot_hash(eff_model, voice_key, style_key, transcript)
            return {
                "transcript": transcript,
                "emotion": emotion,
                "style": style_key,
                "digest": digest,
                "mode": "multi-speaker",
                "discussion_mode": disc_mode,
                "turn_count": len(mapped_turns),
                "model": eff_model,
                "turns": mapped_turns,
                "speakers": [
                    ("Questioner", disc_voice),
                    ("Kavya", args.voice),
                ],
            }
        eff_style = resolve_style(args.style, emotion, use_emotions)
        digest = slot_hash(args.model, args.voice, eff_style, transcript)
        return {
            "transcript": transcript,
            "emotion": emotion,
            "style": eff_style,
            "digest": digest,
            "mode": "single-speaker",
            "model": args.model,
            "turns": None,
            "speakers": None,
        }

    def reusable(i: int, lang: str, wav_path: Path,
                 transcript: str, digest: str, mode: str) -> bool:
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
        if mode != "single-speaker":
            return False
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
            plan = effective_for(i, seg, lang)
            transcript = plan["transcript"]
            if not transcript:
                continue
            wav_path = out_dirs[lang] / f"chunk_{i:0{width}d}.wav"
            if reusable(i, lang, wav_path, transcript, plan["digest"], plan["mode"]):
                reused_planned += 1
            else:
                needs_call += 1

    use_batch = (not args.realtime) and (not args.dry_run)
    transport_name = "batchGenerateContent" if not args.realtime else "interactions"

    if not args.dry_run:
        scope = f", chunks={args.chunks}" if args.chunks else ""
        if use_batch:
            print(f"audio_{args.lang}: plan {needs_call} new syntheses "
                  f"(reusing {reused_planned}{scope}, model={args.model}, "
                  f"transport=batch 50% off)", flush=True)
        else:
            print(f"audio_{args.lang}: plan {needs_call} new syntheses "
                  f"(reusing {reused_planned}{scope}, model={args.model}, "
                  f"transport=realtime, pacing {args.delay_s}s, "
                  f"daily budget {args.daily_budget})", flush=True)
            if needs_call > args.daily_budget and not args.ignore_budget:
                print(f"refusing: {needs_call} planned syntheses exceed daily "
                      f"budget {args.daily_budget} (Tier 1 is 100 RPD per "
                      f"TTS model) - re-run with --ignore-budget, a smaller "
                      f"--lang / --chunks, default batch mode, or after midnight Pacific",
                      file=sys.stderr)
                return 2

    # --- Default live path: 50%-off Gemini Batch API -------------------------
    if use_batch:
        dirty = False
        batch_groups: dict[str, list[dict]] = {}
        for i, seg in enumerate(segments, 1):
            if i not in selected_chunks:
                continue
            entry = chunks_map[i]
            for lang in langs:
                plan = effective_for(i, seg, lang)
                transcript = plan["transcript"]
                emotion = plan["emotion"]
                eff_style = plan["style"]
                digest = plan["digest"]
                mode = plan["mode"]
                wav_path = out_dirs[lang] / f"chunk_{i:0{width}d}.wav"
                rel_file = wav_path.relative_to(ch_dir).as_posix()
                old_slot = prev_by_index.get(i, {}).get(lang)
                if not transcript:
                    entry[lang] = {
                        "chars": 0,
                        "file": rel_file,
                        "status": "skipped-empty",
                        "duration_s": 0.0,
                    }
                    dirty = True
                    continue
                if reusable(i, lang, wav_path, transcript, digest, mode):
                    kept_hash = (old_slot.get("hash")
                                 if isinstance(old_slot, dict) and old_slot.get("hash")
                                 else digest)
                    slot: dict = {
                        "chars": len(transcript),
                        "file": rel_file,
                        "status": "ok",
                        "source": "reused",
                        "live": True,
                        "hash": kept_hash,
                        "bytes": wav_path.stat().st_size,
                        "duration_s": round(wav_duration_s(wav_path), 2),
                    }
                    if emotion:
                        slot["emotion"] = emotion
                    if mode == "multi-speaker":
                        slot["mode"] = "multi-speaker"
                        slot["model"] = plan["model"]
                        slot["voices"] = {spk: v for spk, v in plan["speakers"]}
                        if plan.get("turn_count"):
                            slot["turn_count"] = int(plan["turn_count"])
                        if plan.get("discussion_mode"):
                            slot["discussion_mode"] = str(plan["discussion_mode"])
                    if isinstance(old_slot, dict) and old_slot.get("warnings"):
                        slot["warnings"] = list(old_slot["warnings"])
                    entry[lang] = slot
                    dirty = True
                    continue

                if mode == "multi-speaker":
                    req_body = batch_multispeaker_request_body(
                        plan["turns"], plan["speakers"])
                else:
                    req_body = batch_single_request_body(
                        args.voice, eff_style, transcript)
                item = {
                    "key": f"chunk_{i:0{width}d}_{lang}",
                    "index": i,
                    "lang": lang,
                    "file": rel_file,
                    "chars": len(transcript),
                    "emotion": emotion,
                    "style": eff_style,
                    "digest": digest,
                    "mode": mode,
                    "discussion_mode": plan.get("discussion_mode"),
                    "turn_count": plan.get("turn_count"),
                    "model": plan["model"],
                    "voices": ({spk: v for spk, v in plan["speakers"]}
                               if mode == "multi-speaker" else None),
                    "request": req_body,
                }
                batch_groups.setdefault(plan["model"], []).append(item)

        if not batch_groups:
            manifest = build_manifest(transport=transport_name)
            _write_atomic_json(manifest_path, manifest)
            total = len(selected_chunks) * len(langs)
            ok = sum(
                1 for i in selected_chunks for lang in langs
                if isinstance(chunks_map[i].get(lang), dict)
                and chunks_map[i][lang].get("status") == "ok"
            )
            print(f"audio_{args.lang}: {ok}/{total} chunks ok (0 new batch calls) -> "
                  f"{manifest_path.relative_to(myth_root)}", flush=True)
            qa_failed = _run_verify_audio()
            return 1 if qa_failed else 0

        for out_dir in out_dirs.values():
            out_dir.mkdir(parents=True, exist_ok=True)

        submitted_entries: list[dict] = []
        ledger: list[dict] = []
        batch_meta = {
            "voice": args.voice,
            "style": args.style,
            "emotion_styles": use_emotions,
            "langs": list(langs),
            "min_trail_silence": args.min_trail_silence,
            "discussion_voice": disc_voice,
            "discussion_model": args.discussion_model,
        }
        try:
            for b_model, b_items in batch_groups.items():
                b_entry, ledger = submit_audio_batch(
                    ch_dir,
                    args.chapter,
                    b_model,
                    b_items,
                    api_key=api_key,
                    meta=batch_meta,
                )
                submitted_entries.append(b_entry)
                print(f"[batch] submitted {b_entry['batch_name']} "
                      f"({len(b_items)} chunks, model={b_model}, "
                      f"state={b_entry['state']}, 50% off Batch API)",
                      flush=True)
        except Exception as e:
            print(f"batch submit failed: {e}", file=sys.stderr, flush=True)
            if dirty:
                _write_atomic_json(
                    manifest_path, build_manifest(transport=transport_name))
            return 1

        if args.no_wait:
            if dirty:
                _write_atomic_json(
                    manifest_path, build_manifest(transport=transport_name))
            print(f"[batch] --no-wait set; collect when ready:\n"
                  f"  {_collect_cmd_hint()}", flush=True)
            if args.verify_audio:
                print("[batch] note: --verify-audio skipped until --collect completes",
                      flush=True)
            return 0

        failures = 0
        try:
            for b_entry in submitted_entries:
                rc_b, rep_b = collect_audio_batch_entry(
                    ch_dir,
                    args.chapter,
                    ledger,
                    b_entry,
                    chunks_map,
                    api_key=api_key,
                    wait=True,
                    poll_s=args.poll_s,
                    default_style=args.style,
                    min_trail_silence=args.min_trail_silence,
                )
                if rc_b != 0:
                    failures += 1
                usage = rep_b.get("usage_summary") or {}
                u_str = (
                    f", {usage['prompt_tokens']}in/{usage['audio_output_tokens']}audio "
                    f"(~${usage['est_usd']:.4f} batch)"
                    if usage.get("responses_with_usage") else ""
                )
                print(f"[batch] {b_entry['batch_name']} state={rep_b['state']} "
                      f"saved={len(rep_b.get('saved') or [])} "
                      f"errors={len(rep_b.get('errors') or [])}{u_str}",
                      flush=True)
        except KeyboardInterrupt:
            print(f"\ninterrupted while waiting - batch job(s) continue running "
                  f"server-side; collect later without re-paying:\n"
                  f"  {_collect_cmd_hint()}",
                  file=sys.stderr, flush=True)
            if dirty:
                _write_atomic_json(
                    manifest_path, build_manifest(transport=transport_name))
            return 1

        manifest = build_manifest(transport=transport_name)
        _write_atomic_json(manifest_path, manifest)
        total = len(selected_chunks) * len(langs)
        ok = sum(
            1 for i in selected_chunks for lang in langs
            if isinstance(chunks_map[i].get(lang), dict)
            and chunks_map[i][lang].get("status") == "ok"
        )
        print(f"audio_{args.lang}: {ok}/{total} chunks ok -> "
              f"{manifest_path.relative_to(myth_root)}", flush=True)
        qa_failed = _run_verify_audio()
        return 1 if (failures or qa_failed) else 0

    # --- Dry-run or --realtime sequential /interactions path -----------------
    # Create output directories only after all validation & budget gates pass.
    for out_dir in out_dirs.values():
        out_dir.mkdir(parents=True, exist_ok=True)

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
                plan = effective_for(i, seg, lang)
                transcript = plan["transcript"]
                emotion = plan["emotion"]
                eff_style = plan["style"]
                digest = plan["digest"]
                mode = plan["mode"]
                wav_path = out_dirs[lang] / f"chunk_{i:0{width}d}.wav"
                old_slot = prev_by_index.get(i, {}).get(lang)
                slot: dict = {
                    "chars": len(transcript),
                    "file": wav_path.relative_to(ch_dir).as_posix(),
                }
                if emotion:
                    slot["emotion"] = emotion
                if mode == "multi-speaker":
                    slot["mode"] = "multi-speaker"
                    slot["model"] = plan["model"]
                    slot["voices"] = {spk: v for spk, v in plan["speakers"]}
                    if plan.get("turn_count"):
                        slot["turn_count"] = int(plan["turn_count"])
                    if plan.get("discussion_mode"):
                        slot["discussion_mode"] = str(plan["discussion_mode"])
                entry[lang] = slot
                if not transcript:
                    slot.update(status="skipped-empty", duration_s=0.0)
                    dirty = True
                    continue
                try:
                    if reusable(i, lang, wav_path, transcript, digest, mode):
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

                    if mode == "multi-speaker":
                        raw_wav = synthesize_multispeaker(
                            api_key, plan["model"], plan["turns"], plan["speakers"])
                    else:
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
                    _write_atomic_json(
                        manifest_path, build_manifest(transport=transport_name))

                    warn_note = (f" WARN={','.join(stats['warnings'])}"
                                 if stats["warnings"] else "")
                    emo_note = f", {emotion}" if emotion else ""
                    ms_note = ", 2-host" if mode == "multi-speaker" else ""
                    print(f"  [{calls_made}/{needs_call}] chunk_{i:0{width}d} "
                          f"[{lang}] {dur_s:.2f}s (synthesized{emo_note}{ms_note})"
                          f"{warn_note}", flush=True)
                except QuotaExhaustedError as e:
                    failures += 1
                    quota_exhausted = True
                    slot.update(status=f"error: {e}", live=False)
                    dirty = True
                    _write_atomic_json(
                        manifest_path, build_manifest(transport=transport_name))
                    print(f"chunk {i} [{lang}] failed (daily quota exhausted): "
                          f"{e}\nstopping early - re-run after quota reset to "
                          f"resume remaining chunks",
                          file=sys.stderr, flush=True)
                    break
                except Exception as e:  # best-effort per chunk; keep going
                    failures += 1
                    slot.update(status=f"error: {e}", live=False)
                    dirty = True
                    _write_atomic_json(
                        manifest_path, build_manifest(transport=transport_name))
                    print(f"chunk {i} [{lang}] failed: {e}",
                          file=sys.stderr, flush=True)
            if quota_exhausted:
                break
    except KeyboardInterrupt:
        print("\ninterrupted - saving manifest progress",
              file=sys.stderr, flush=True)
        if dirty:
            _write_atomic_json(
                manifest_path, build_manifest(transport=transport_name))
        return 1

    manifest = build_manifest(transport=transport_name)
    _write_atomic_json(manifest_path, manifest)
    total = len(selected_chunks) * len(langs)
    ok = sum(
        1 for i in selected_chunks for lang in langs
        if isinstance(chunks_map[i].get(lang), dict)
        and chunks_map[i][lang].get("status") == "ok"
    )
    print(f"audio_{args.lang}: {ok}/{total} chunks ok -> "
          f"{manifest_path.relative_to(myth_root)}", flush=True)

    qa_failed = _run_verify_audio()
    return 1 if (failures or qa_failed) else 0


if __name__ == "__main__":
    raise SystemExit(generate())
