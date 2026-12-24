#!/usr/bin/env python3
"""MythologyMuse - Audio-contextual variation director & timed cue sheet stage.

Reads a chapter's ``av_mapping_<chapter>.json``, ``script_<chapter>.json``,
``comic_render_plan_<chapter>.json`` (or storyboard + prompts fallback), and
probed EN/HI TTS WAVs (``audio_en/chunk_*.wav``, ``audio_hi/chunk_*.wav``) to
build a unified ``variation_plan_<chapter>.json`` + human-readable
``variation_plan_<chapter>.md``.

What ``variation_plan_<chapter>.json`` provides:
  1. Per-slide contextual 2x2 grid prompts (``grid_prompts``) and per-slot
     descriptions (``slots[1..4|8]``) anchored to each hero slide while
     matching the actual spoken beats in the audio chunks assigned to that
     slide (read automatically by ``tools/gemini_image_batch.py`` and
     ``tools/gemini_decision.py``).
  2. Per-chunk exact timed cue schedules (``en`` and ``hi`` start_s/end_s,
     snapped to real WAV silence pauses, reconciled to 0.000s cumulative drift)
     telling ``tools/build_video.py`` (FFmpeg) which hero or variation image to
     display from which second to which second.

Normal LLM planning runs at $0 API cost inside ``tools/agy_chapter_workflow.py``
(``stages="variation_plan"``). This module supplies:
  - WAV duration + acoustic silence-pause detection (numpy or pure-stdlib fallback)
  - Sentence/clause acoustic beat alignment
  - Connected-component chunk<->slide planning group builder
  - Deterministic fallback plan builder (``--dry-run``)
  - Strict deterministic validation, timing repair, pause-snapping, and
    cross-language (EN/HI) timeline reconciliation
  - ``--resync-audio`` to refresh cue timings after a TTS chunk redo at $0

Usage:
    python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
    python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter Book_1_Bala_Kanda_Chapter_1 --validate
    python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter Book_1_Bala_Kanda_Chapter_1 --resync-audio

Exit codes:
    0  success
    1  validation failed
    2  bad invocation / missing required inputs
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import re
import sys
import uuid
import wave
from collections import defaultdict
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from bridge_stage import strip_emotion_tags  # noqa: E402
from muse_client import assert_inside, resolve_mythology_root  # noqa: E402

PLAN_VERSION = "variation-plan-v1"
DEFAULT_MIN_SHOT_S = 2.5
DEFAULT_SINGLE_GRID_MAX_S = 22.0
DEFAULT_MAX_GRIDS = 2
DEFAULT_PAUSE_SNAP_WINDOW_S = 0.65
DEFAULT_BEAT_SNAP_WINDOW_S = 1.25
DEFAULT_MAX_FLASHBACKS_PER_CHUNK = 2
DEFAULT_FLASHBACK_MIN_CHUNK_S = 25.0
DEFAULT_SRT_MAX_LINE_CHARS = 42
DEFAULT_SRT_MAX_LINES = 2
ALLOWED_CAMERA_MOVES = ("push_in", "pull_out", "pan_left", "pan_right", "hold")
QUADRANT_LABELS = ("TOP-LEFT", "TOP-RIGHT", "BOTTOM-LEFT", "BOTTOM-RIGHT")

_FLASHBACK_STOPWORDS = frozenset({
    "the", "and", "that", "with", "from", "this", "they", "them", "their", "there",
    "what", "when", "where", "which", "while", "whose", "whom", "into", "onto",
    "have", "has", "had", "does", "did", "done", "will", "would", "could", "should",
    "about", "after", "before", "through", "between", "under", "over", "above",
    "below", "because", "though", "although", "even", "just", "only", "very",
    "more", "most", "much", "many", "some", "every", "each", "both", "either",
    "neither", "other", "another", "same", "such", "than", "then", "here", "make",
    "makes", "made", "take", "takes", "took", "give", "gives", "gave", "come",
    "comes", "came", "goes", "went", "seen", "look", "looks", "tell", "tells",
    "told", "said", "says", "asked", "asks", "know", "knows", "knew", "think",
    "feel", "want", "wants", "need", "needs", "keep", "keeps", "kept", "hold",
    "holds", "held", "turn", "turns", "turned", "stand", "stands", "stood",
    "chapter", "story", "tale", "epic", "ramayana", "today", "week", "life",
    "modern", "world", "people", "person", "human", "power", "truth", "dharma",
    "kavya", "your", "ours", "yourself", "instead", "without", "within", "still",
    "never", "always", "really", "actually", "truly", "first", "second", "last",
    "home", "work", "quiet", "calm", "mind", "heart", "voice", "hand", "hands",
    "step", "steps", "path", "place", "time", "moment", "light", "dark", "deep",
    "great", "good", "true", "self", "real", "hard", "easy", "open", "close",
})
_COMMON_PROTAGONISTS = frozenset({"rama", "ram"})

_TAG_RE = re.compile(r"<(excited|enthusiastic|sad|reflective|warm|narrative|calm|solemn|dramatic)>", re.IGNORECASE)
_DETAIL_KEYWORDS = (
    "macro", "detail insert", "insert", "b-roll", "broll", "cutaway",
    "environmental", "prop", "motif", "hands", "oil lamp", "diya",
    "smoke", "embers", "foliage", "blossom", "ripple", "carved",
)

VARIATION_STYLE_AND_GRID_RULES = (
    "CRITICAL CONTINUITY & FORMAT RULES: Treat the attached image as the locked 3D scene master "
    "reference - preserve the exact character faces, apparent ages, beards, hair, crowns, tilaks "
    "(never add new tilaks or alter existing forehead marks), garments, jewelry (keep bare "
    "unadorned fingers unless the hero shows rings), props, architectural/natural setting details, "
    "lighting, and classical Indian mythological comic-book art style (bold clean ink outlines, "
    "rich saturated colors, painterly shading, no photorealism). Keep characters in the same "
    "physical locations and relative facing within the 3D scene (never teleport characters to "
    "unrelated places), while boldly relocating the virtual camera in 3D space (close-ups, "
    "90-degree lateral profile moves, high/low tilts, and reverse-angle views naturally shift or "
    "replace the visible background landmarks). NEVER clone the hero's wide frame with minor edits, "
    "erased characters, added smoke, or a foreground pillar/tree pasted over the hero composition. "
    "MODESTY & FRAMING: Keep all garments modestly draped and camera angles strictly respectful of "
    "sacred mythology; never zoom onto any female character's chest, cleavage, midriff, waist, "
    "hips, buttocks, or lap, and keep all framing free of nudity or groin focus. "
    "LAYOUT: Render a strict edge-to-edge 2x2 grid divided into four equal 16:9 panels by crisp, "
    "thin, solid black horizontal and vertical center divider lines (about 4-6px wide). Fill the "
    "entire canvas with zero outer border or margin. STRICTLY NO text, NO panel numbers, NO letters, "
    "NO labels, NO captions, NO speech bubbles, NO watermarks anywhere in the image."
)


def variation_plan_path(chapter_dir: Path, chapter: str) -> Path:
    return Path(chapter_dir) / f"variation_plan_{chapter}.json"


def variation_plan_md_path(chapter_dir: Path, chapter: str) -> Path:
    return Path(chapter_dir) / f"variation_plan_{chapter}.md"


def subtitles_path(chapter_dir: Path, chapter: str, lang: str) -> Path:
    return Path(chapter_dir) / f"subtitles_{chapter}_{lang}.srt"


def load_variation_plan(chapter_dir: Path, chapter: str) -> dict | None:
    """Read `variation_plan_<chapter>.json` if present and structurally valid."""
    p = variation_plan_path(chapter_dir, chapter)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("slides"), dict) and not isinstance(data.get("chunks"), list):
        return None
    return data


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp{path.suffix}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def extract_emotion(text: str) -> str:
    m = _TAG_RE.search(text or "")
    return m.group(1).lower() if m else "narrative"


def slide_image_for_slot(slide: int, slot: int) -> str:
    s = int(slide)
    k = int(slot)
    if k <= 0:
        return f"studio_images/slide_{s:02d}_final.jpg"
    return f"studio_images/slide_{s:02d}_var_{k:02d}.jpg"


# --- Audio duration & acoustic silence-pause detection ($0) -------------------

def detect_wav_pauses(
    wav_path: Path,
    *,
    frame_ms: int = 20,
    min_pause_ms: int = 180,
    thresh_ratio: float = 0.06,
    edge_margin_s: float = 0.4,
) -> tuple[float, list[dict]]:
    """Return `(duration_s, pauses)` for one PCM WAV file.

    Each pause dict carries `{start_s, end_s, mid_s, duration_s}`. Uses numpy
    when installed for speed, falling back cleanly to pure-stdlib `array`.
    """
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate() or 24000
        n_frames_total = w.getnframes()
        sw = w.getsampwidth()
        nch = w.getnchannels() or 1
        raw = w.readframes(n_frames_total)

    dur_s = round(n_frames_total / float(sr), 3)
    if n_frames_total <= 0 or dur_s <= 0.0:
        return 0.0, []

    hop = max(1, int(sr * frame_ms / 1000))
    rms_vals: list[float] = []

    try:
        import numpy as np  # type: ignore

        if sw == 2:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        elif sw == 1:
            arr = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0
        elif sw == 4:
            arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32)
        else:
            return dur_s, []
        if nch > 1:
            arr = arr.reshape(-1, nch).mean(axis=1)
        n_win = len(arr) // hop
        if n_win <= 0:
            return dur_s, []
        frames = arr[: n_win * hop].reshape(n_win, hop)
        rms_arr = np.sqrt(np.mean(frames * frames, axis=1))
        peak = float(np.percentile(rms_arr, 95))
        rms_vals = rms_arr.tolist()
    except ImportError:
        if sw != 2:
            return dur_s, []
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder == "big":
            samples.byteswap()
        if nch > 1:
            mono = [
                sum(samples[i + c] for c in range(nch)) / float(nch)
                for i in range(0, len(samples) - nch + 1, nch)
            ]
        else:
            mono = samples
        n_win = len(mono) // hop
        if n_win <= 0:
            return dur_s, []
        for idx in range(n_win):
            seg = mono[idx * hop : (idx + 1) * hop]
            sq = sum(v * v for v in seg) / float(hop)
            rms_vals.append(math.sqrt(sq))
        sorted_rms = sorted(rms_vals)
        p95_idx = min(len(sorted_rms) - 1, int(0.95 * (len(sorted_rms) - 1)))
        peak = float(sorted_rms[p95_idx]) if sorted_rms else 0.0

    if peak <= 1e-6:
        return dur_s, []

    threshold = peak * float(thresh_ratio)
    pauses: list[dict] = []
    start_idx: int | None = None
    for i, val in enumerate(rms_vals):
        is_sil = val < threshold
        if is_sil and start_idx is None:
            start_idx = i
        elif not is_sil and start_idx is not None:
            p_ms = (i - start_idx) * frame_ms
            if p_ms >= min_pause_ms:
                t0 = start_idx * frame_ms / 1000.0
                t1 = i * frame_ms / 1000.0
                if t0 >= edge_margin_s and t1 <= dur_s - edge_margin_s:
                    pauses.append({
                        "start_s": round(t0, 3),
                        "end_s": round(t1, 3),
                        "mid_s": round((t0 + t1) / 2.0, 3),
                        "duration_s": round(t1 - t0, 3),
                    })
            start_idx = None
    return dur_s, pauses


def probe_chunk_audio(
    chapter_dir: Path, n_chunks: int
) -> dict[str, list[dict | None]]:
    """Probe exact durations and acoustic pauses for `audio_en` and `audio_hi`."""
    width = max(3, len(str(max(1, n_chunks))))
    out: dict[str, list[dict | None]] = {"en": [], "hi": []}
    for lang in ("en", "hi"):
        items: list[dict | None] = []
        for idx in range(n_chunks):
            rel = f"audio_{lang}/chunk_{idx + 1:0{width}d}.wav"
            wav_p = chapter_dir / rel
            if not wav_p.is_file():
                items.append(None)
                continue
            try:
                dur_s, pauses = detect_wav_pauses(wav_p)
            except (wave.Error, EOFError, OSError):
                items.append(None)
                continue
            if dur_s <= 0.0:
                items.append(None)
                continue
            items.append({"file": rel, "duration_s": dur_s, "pauses": pauses})
        out[lang] = items
    return out


def _best_pause_near(
    target_s: float,
    pauses: list[dict],
    *,
    window_s: float = DEFAULT_PAUSE_SNAP_WINDOW_S,
    lo_s: float = 0.0,
    hi_s: float = 1e9,
) -> dict | None:
    """Pick the strongest speech pause near `target_s` inside `(lo_s, hi_s)`."""
    best: dict | None = None
    best_score = -1e9
    for p in pauses or []:
        mid = float(p.get("mid_s", 0.0))
        if mid <= lo_s or mid >= hi_s:
            continue
        dist = abs(mid - target_s)
        if dist > window_s:
            continue
        # Favor longer sentence pauses while penalizing distance from target.
        dur = float(p.get("duration_s", 0.2))
        score = dur * 1.4 - dist
        if score > best_score:
            best_score = score
            best = p
    return best


def _split_spoken_units(text: str, target_max_chars: int = 155) -> list[str]:
    """Split clean text into sentences, subdividing very long sentences on clauses."""
    clean = strip_emotion_tags(text or "").strip()
    if not clean:
        return []
    raw_sents = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", clean) if s.strip()]
    units: list[str] = []
    for sent in raw_sents:
        if len(sent) <= target_max_chars:
            units.append(sent)
            continue
        clauses = [c.strip() for c in re.split(r"(?<=[,;:\u2014])\s+", sent) if c.strip()]
        if len(clauses) <= 1:
            units.append(sent)
            continue
        buf = ""
        for cl in clauses:
            if not buf:
                buf = cl
            elif len(buf) + 1 + len(cl) <= target_max_chars:
                buf = f"{buf} {cl}"
            else:
                units.append(buf)
                buf = cl
        if buf:
            units.append(buf)
    return units or [clean]


def build_acoustic_beats(
    text: str,
    duration_s: float,
    pauses: list[dict] | None = None,
    *,
    snap_window_s: float = DEFAULT_BEAT_SNAP_WINDOW_S,
) -> list[dict]:
    """Align spoken sentences/clauses to exact timestamps using char weights + WAV pauses."""
    dur = round(max(0.0, float(duration_s)), 3)
    units = _split_spoken_units(text)
    if not units or dur <= 0.0:
        return []
    if len(units) == 1:
        return [{
            "index": 1,
            "start_s": 0.0,
            "end_s": dur,
            "duration_s": dur,
            "text": units[0],
            "snapped_pause_s": None,
        }]

    total_chars = sum(max(1, len(u)) for u in units)
    raw_bounds: list[float] = []
    acc = 0
    for u in units[:-1]:
        acc += max(1, len(u))
        raw_bounds.append(dur * acc / float(total_chars))

    snapped: list[tuple[float, float | None]] = []
    prev_t = 0.0
    for idx, est_t in enumerate(raw_bounds):
        remaining_after = len(raw_bounds) - idx
        lo = prev_t + 1.2
        hi = dur - remaining_after * 1.2
        if hi <= lo:
            t_pick = round(min(max(est_t, prev_t + 0.5), dur - 0.5), 3)
            snapped.append((t_pick, None))
            prev_t = t_pick
            continue
        p = _best_pause_near(est_t, pauses or [], window_s=snap_window_s, lo_s=lo, hi_s=hi)
        if p is not None:
            t_pick = round(float(p["mid_s"]), 3)
            snapped.append((t_pick, t_pick))
        else:
            t_pick = round(min(max(est_t, lo), hi), 3)
            snapped.append((t_pick, None))
        prev_t = t_pick

    beats: list[dict] = []
    cursor = 0.0
    for i, u in enumerate(units):
        if i < len(snapped):
            end_t, p_hit = snapped[i]
        else:
            end_t, p_hit = dur, None
        beats.append({
            "index": i + 1,
            "start_s": round(cursor, 3),
            "end_s": round(end_t, 3),
            "duration_s": round(end_t - cursor, 3),
            "text": u,
            "snapped_pause_s": p_hit,
        })
        cursor = end_t
    return beats


def estimate_duration_from_text(text_en: str, text_hi: str = "") -> float:
    """Fallback duration estimate (~145 wpm EN) only when WAVs are not yet generated."""
    words_en = len(strip_emotion_tags(text_en or "").split())
    words_hi = len(strip_emotion_tags(text_hi or "").split())
    words = words_en or words_hi or 60
    return round(max(8.0, words / 2.4), 3)


# --- Slide metadata & connected-component planning groups ---------------------

def load_slide_metadata(chapter_dir: Path, chapter: str) -> dict[int, dict]:
    """Load per-slide `{slide, title, type, location, characters, muse_prompt}`."""
    meta: dict[int, dict] = {}

    sb_path = chapter_dir / f"comic_storyboard_{chapter}.json"
    if sb_path.is_file():
        try:
            board = json.loads(sb_path.read_text(encoding="utf-8"))
            if isinstance(board, list):
                for s in board:
                    if not isinstance(s, dict) or s.get("slide") is None:
                        continue
                    sn = int(s["slide"])
                    meta[sn] = {
                        "slide": sn,
                        "title": str(s.get("title") or "").strip(),
                        "type": str(s.get("type") or "scene").strip(),
                        "location": str(s.get("location") or "").strip(),
                        "characters": [str(c).strip() for c in (s.get("characters") or []) if str(c).strip()],
                        "on_slide_text": str(s.get("on_slide_text") or "").strip(),
                        "muse_prompt": "",
                    }
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    rp_path = chapter_dir / f"comic_render_plan_{chapter}.json"
    if rp_path.is_file():
        try:
            rp = json.loads(rp_path.read_text(encoding="utf-8"))
            for s in (rp.get("slides") or []) if isinstance(rp, dict) else []:
                if not isinstance(s, dict) or s.get("slide") is None:
                    continue
                sn = int(s["slide"])
                cur = meta.setdefault(sn, {
                    "slide": sn,
                    "title": "",
                    "type": "scene",
                    "location": "",
                    "characters": [],
                    "on_slide_text": "",
                    "muse_prompt": "",
                })
                if s.get("title"):
                    cur["title"] = str(s["title"]).strip()
                if s.get("type"):
                    cur["type"] = str(s["type"]).strip()
                if s.get("location"):
                    cur["location"] = str(s["location"]).strip()
                if s.get("muse_prompt"):
                    cur["muse_prompt"] = str(s["muse_prompt"]).strip()
                chars = [
                    str(sub.get("name") or sub.get("ref") or "").strip()
                    for sub in (s.get("subjects") or [])
                    if isinstance(sub, dict)
                    and sub.get("kind") != "scene"
                    and (sub.get("name") or sub.get("ref"))
                ]
                if chars:
                    cur["characters"] = chars
                if not cur["location"]:
                    for sub in (s.get("subjects") or []):
                        if isinstance(sub, dict) and sub.get("kind") == "scene":
                            loc = str(sub.get("name") or sub.get("ref") or "").strip()
                            if loc:
                                cur["location"] = loc
                                break
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    mp_path = chapter_dir / f"comic_muse_prompts_{chapter}.json"
    if mp_path.is_file():
        try:
            recs = json.loads(mp_path.read_text(encoding="utf-8"))
            if isinstance(recs, list):
                for r in recs:
                    if not isinstance(r, dict) or r.get("slide") is None:
                        continue
                    sn = int(r["slide"])
                    cur = meta.setdefault(sn, {
                        "slide": sn,
                        "title": str(r.get("slide_label") or f"Slide {sn}").strip(),
                        "type": "scene",
                        "location": "",
                        "characters": [],
                        "on_slide_text": "",
                        "muse_prompt": "",
                    })
                    if r.get("muse_prompt") and not cur.get("muse_prompt"):
                        cur["muse_prompt"] = str(r["muse_prompt"]).strip()
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    for sn, rec in meta.items():
        if not rec["title"]:
            rec["title"] = f"Slide {sn}"
    return meta


def _tokenize_flashback_text(text: str) -> set[str]:
    toks = re.findall(r"[a-zA-Z]{3,}", (text or "").lower())
    return {t for t in toks if t not in _FLASHBACK_STOPWORDS}


def _available_slide_slots_on_disk(
    chapter_dir: Path, slide: int, *, fallback_max_slot: int = 8
) -> list[int]:
    """Return `[0, ...]` of usable hero + unflagged variation slots for `slide`."""
    idir = Path(chapter_dir) / "studio_images"
    flagged: set[str] = set()
    audit_p = idir / "variations_audit.json"
    if audit_p.is_file():
        try:
            raw = json.loads(audit_p.read_text(encoding="utf-8"))
            srec = (raw.get("slides") or {}).get(str(int(slide))) if isinstance(raw, dict) else None
            if isinstance(srec, dict):
                flagged = {str(fn) for fn in (srec.get("flagged") or []) if fn}
        except (json.JSONDecodeError, OSError, ValueError):
            flagged = set()

    found_slots: list[int] = []
    if idir.is_dir():
        pat = re.compile(rf"^slide_{int(slide):02d}_var_(\d+)\.(?:jpg|jpeg|png)$", re.I)
        for p in idir.iterdir():
            if not p.is_file() or p.stat().st_size <= 0 or p.name in flagged:
                continue
            m = pat.match(p.name)
            if m:
                found_slots.append(int(m.group(1)))
    found_slots.sort()
    if found_slots:
        return [0, *found_slots]
    return [0, *range(1, max(0, int(fallback_max_slot)) + 1)]


def build_flashback_catalog(
    av_data: dict,
    slide_meta_map: dict[int, dict],
    chapter_dir: Path,
    *,
    max_grids: int = DEFAULT_MAX_GRIDS,
) -> list[dict]:
    """Build a compact catalog of narration slides eligible for `$0` discussion callbacks."""
    narr_slides: list[int] = []
    seen: set[int] = set()
    for c in av_data.get("chunks") or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("kind") or "narration").strip().lower() != "narration":
            continue
        for sl in c.get("slides") or []:
            try:
                sn = int(sl)
            except (TypeError, ValueError):
                continue
            if sn not in seen:
                seen.add(sn)
                narr_slides.append(sn)
    narr_slides.sort()

    catalog: list[dict] = []
    fallback_max_slot = max(1, int(max_grids)) * 4
    for sn in narr_slides:
        sm = slide_meta_map.get(sn) or {}
        if str(sm.get("type") or "scene").strip().lower() == "insight":
            continue
        chars = [
            str(c).strip()
            for c in (sm.get("characters") or [])
            if str(c).strip() and str(c).strip().lower() != "kavya"
        ]
        summary_raw = str(sm.get("on_slide_text") or sm.get("muse_prompt") or sm.get("title") or "").strip()
        summary = summary_raw[:160].rsplit(" ", 1)[0] + "..." if len(summary_raw) > 160 else summary_raw
        avail = _available_slide_slots_on_disk(chapter_dir, sn, fallback_max_slot=fallback_max_slot)
        catalog.append({
            "slide": sn,
            "title": str(sm.get("title") or f"Slide {sn}").strip(),
            "location": str(sm.get("location") or "").strip(),
            "characters": chars,
            "summary": summary,
            "hero_image": slide_image_for_slot(sn, 0),
            "available_slots": avail,
            "max_slot": max(avail) if avail else 0,
        })
    return catalog


def _score_flashback_beat(
    beat_text: str,
    fb_slide: dict,
    *,
    already_used: bool = False,
) -> float:
    """Score lexical relevance between one spoken discussion beat and a narration slide."""
    beat_toks = _tokenize_flashback_text(beat_text)
    if not beat_toks:
        return 0.0
    score = 0.0

    # Named character matches carry highest signal (down-weighting ubiquitous protagonists).
    char_hits: set[str] = set()
    for ch_name in fb_slide.get("characters") or []:
        for tok in _tokenize_flashback_text(str(ch_name)):
            if tok in beat_toks and tok not in char_hits:
                char_hits.add(tok)
                score += 1.2 if tok in _COMMON_PROTAGONISTS else 3.5

    loc_toks = _tokenize_flashback_text(str(fb_slide.get("location") or ""))
    score += 2.0 * len(beat_toks & loc_toks)

    title_toks = _tokenize_flashback_text(str(fb_slide.get("title") or ""))
    score += 2.2 * len((beat_toks & title_toks) - char_hits)

    summ_toks = _tokenize_flashback_text(str(fb_slide.get("summary") or ""))
    extra_hits = (beat_toks & summ_toks) - char_hits - loc_toks - title_toks
    score += 1.0 * min(4, len(extra_hits))

    if already_used:
        score -= 1.5
    return round(score, 3)


def pick_discussion_flashbacks(
    chunk_meta: dict,
    flashback_catalog: list[dict],
    *,
    used_slides: set[int] | None = None,
    max_callbacks: int = DEFAULT_MAX_FLASHBACKS_PER_CHUNK,
    min_score: float = 2.5,
) -> list[dict]:
    """Choose 1-2 interior beats in a discussion chunk for `$0` narration-slide flashbacks.

    Returns list of `{beat_idx, beat_text, slide, slot, title, score, duration_s}`.
    """
    if str(chunk_meta.get("kind") or "").lower() != "discussion" or not flashback_catalog:
        return []
    en_dur = float(chunk_meta.get("duration_en_s") or 0.0)
    if en_dur < DEFAULT_FLASHBACK_MIN_CHUNK_S or max_callbacks <= 0:
        return []
    want = min(max_callbacks, 2 if en_dur >= 45.0 else 1)
    beats = list(chunk_meta.get("acoustic_beats_en") or [])
    if len(beats) < 3:
        return []
    # Never place a flashback on the opening question (0) or closing takeaway (-1).
    interior_indices = list(range(1, len(beats) - 1))
    if not interior_indices:
        return []

    used_global = used_slides if used_slides is not None else set()
    scored: list[tuple[float, int, dict]] = []
    for bi in interior_indices:
        btxt = str(beats[bi].get("text") or "")
        for fb in flashback_catalog:
            sn = int(fb["slide"])
            sc = _score_flashback_beat(btxt, fb, already_used=(sn in used_global))
            if sc >= min_score:
                scored.append((sc, bi, fb))
    scored.sort(key=lambda t: (-t[0], t[1], int(t[2]["slide"])))

    picked: list[dict] = []
    picked_beats: list[int] = []
    picked_slides: set[int] = set()
    for sc, bi, fb in scored:
        sn = int(fb["slide"])
        if sn in picked_slides:
            continue
        if any(abs(bi - prev_bi) <= 1 for prev_bi in picked_beats):
            continue
        avail = [int(x) for x in (fb.get("available_slots") or [0])]
        non_hero = [x for x in avail if x > 0]
        # First callback favors Hero (0) for instant recall; second favors a fresh angle (var_02/01).
        if len(picked) == 0:
            slot_id = 0
        elif 2 in non_hero:
            slot_id = 2
        elif non_hero:
            slot_id = non_hero[0]
        else:
            slot_id = 0
        beat_dur = float(beats[bi].get("duration_s") or 6.5)
        cb_dur = round(min(8.0, max(5.0, beat_dur)), 3)
        picked.append({
            "beat_idx": bi,
            "beat_text": str(beats[bi].get("text") or ""),
            "slide": sn,
            "slot": slot_id,
            "title": str(fb.get("title") or f"Slide {sn}"),
            "score": sc,
            "duration_s": cb_dur,
        })
        picked_beats.append(bi)
        picked_slides.add(sn)
        used_global.add(sn)
        if len(picked) >= want:
            break

    picked.sort(key=lambda x: x["beat_idx"])
    return picked


def build_planning_groups(
    av_data: dict,
    script_data: list[dict],
    slide_meta_map: dict[int, dict],
    chapter_dir: Path,
    *,
    adaptive_grids: bool = True,
    single_grid_max_s: float = DEFAULT_SINGLE_GRID_MAX_S,
    max_grids: int = DEFAULT_MAX_GRIDS,
    require_audio: bool = False,
) -> tuple[list[dict], dict]:
    """Partition `(chunks, slides)` into connected planning groups with real WAV beats.

    Returns `(groups, audio_info)`.
    """
    chunks = list(av_data.get("chunks") or [])
    if not chunks:
        raise ValueError("av_mapping has no chunks")
    chunks.sort(key=lambda c: c.get("script_index", c.get("chunk", 0)))

    probed = probe_chunk_audio(chapter_dir, len(chunks))
    en_present = sum(1 for x in probed["en"] if x is not None)
    hi_present = sum(1 for x in probed["hi"] if x is not None)
    if require_audio and en_present == 0 and hi_present == 0:
        raise ValueError(
            f"no TTS WAV files found under {chapter_dir}/audio_en or audio_hi "
            "(run tools/generate_audio_gemini.py before variation planning)"
        )

    slide_to_chunks: dict[int, list[int]] = defaultdict(list)
    chunk_by_num: dict[int, dict] = {}
    for c in chunks:
        cid = int(c.get("chunk") or (int(c.get("script_index", 0)) + 1))
        chunk_by_num[cid] = c
        for sl in c.get("slides") or []:
            slide_to_chunks[int(sl)].append(cid)

    # Connected components of chunks <-> slides so every slide and chunk sits in exactly 1 group.
    seen_c: set[int] = set()
    seen_s: set[int] = set()
    raw_components: list[tuple[list[int], list[int]]] = []
    for c in chunks:
        cid = int(c.get("chunk") or (int(c.get("script_index", 0)) + 1))
        if cid in seen_c:
            continue
        queue = [cid]
        gc: list[int] = []
        gs: list[int] = []
        while queue:
            cur = queue.pop(0)
            if cur in seen_c:
                continue
            seen_c.add(cur)
            gc.append(cur)
            for sl in (chunk_by_num[cur].get("slides") or []):
                sn = int(sl)
                if sn not in seen_s:
                    seen_s.add(sn)
                    gs.append(sn)
                    for nxt in slide_to_chunks[sn]:
                        if nxt not in seen_c:
                            queue.append(nxt)
        raw_components.append((sorted(gc), sorted(gs)))

    flashback_catalog = build_flashback_catalog(
        av_data, slide_meta_map, chapter_dir, max_grids=max_grids
    )

    groups: list[dict] = []
    for g_idx, (gc, gs) in enumerate(raw_components, 1):
        chunk_entries: list[dict] = []
        slide_est_durs: dict[int, float] = defaultdict(float)

        for cid in gc:
            c = chunk_by_num[cid]
            s_idx = int(c.get("script_index", cid - 1))
            seg = script_data[s_idx] if 0 <= s_idx < len(script_data) else {}
            raw_en = str(seg.get("text_en") or "").strip()
            raw_hi = str(seg.get("text") or "").strip()
            clean_en = strip_emotion_tags(raw_en).strip()
            clean_hi = strip_emotion_tags(raw_hi).strip()
            emotion = extract_emotion(raw_en or raw_hi)

            en_probe = probed["en"][s_idx] if 0 <= s_idx < len(probed["en"]) else None
            hi_probe = probed["hi"][s_idx] if 0 <= s_idx < len(probed["hi"]) else None

            # Fallback to av_mapping audio durations if WAV absent on disk (e.g. partial setup).
            en_dur = (
                float(en_probe["duration_s"])
                if en_probe
                else float(((c.get("audio") or {}).get("en") or {}).get("duration_s") or 0.0)
            )
            hi_dur = (
                float(hi_probe["duration_s"])
                if hi_probe
                else float(((c.get("audio") or {}).get("hi") or {}).get("duration_s") or 0.0)
            )
            if en_dur <= 0.0 and hi_dur > 0.0:
                en_dur = hi_dur
            elif en_dur <= 0.0:
                en_dur = estimate_duration_from_text(clean_en, clean_hi)
            if hi_dur <= 0.0:
                hi_dur = en_dur

            en_pauses = list(en_probe["pauses"]) if en_probe else []
            hi_pauses = list(hi_probe["pauses"]) if hi_probe else []
            beats_en = build_acoustic_beats(clean_en, en_dur, en_pauses)
            beats_hi = build_acoustic_beats(clean_hi, hi_dur, hi_pauses) if clean_hi else []

            c_slides = [int(x) for x in (c.get("slides") or [])]
            c_dur_max = max(en_dur, hi_dur)
            for sn in c_slides:
                slide_est_durs[sn] += c_dur_max / float(max(1, len(c_slides)))

            chunk_entries.append({
                "chunk": cid,
                "script_index": s_idx,
                "kind": str(c.get("kind") or "narration"),
                "character": str(seg.get("character") or "Narrator"),
                "emotion": emotion,
                "slides": c_slides,
                "duration_en_s": round(en_dur, 3),
                "duration_hi_s": round(hi_dur, 3),
                "audio_en_probed": bool(en_probe),
                "audio_hi_probed": bool(hi_probe),
                "audio_en_file": en_probe["file"] if en_probe else None,
                "audio_hi_file": hi_probe["file"] if hi_probe else None,
                "pauses_en": en_pauses,
                "pauses_hi": hi_pauses,
                "text_en": clean_en,
                "text_hi": clean_hi,
                "acoustic_beats_en": beats_en,
                "acoustic_beats_hi": beats_hi,
            })

        slide_entries: list[dict] = []
        for sn in gs:
            sm = dict(slide_meta_map.get(sn) or {
                "slide": sn,
                "title": f"Slide {sn}",
                "type": "scene",
                "location": "",
                "characters": [],
                "on_slide_text": "",
                "muse_prompt": "",
            })
            est_s = round(slide_est_durs.get(sn, 30.0), 2)
            if adaptive_grids and est_s <= float(single_grid_max_s):
                rec_grids = 1
            else:
                rec_grids = min(max(1, int(max_grids)), 2)
            sm["est_total_duration_s"] = est_s
            sm["recommended_grids"] = rec_grids
            sm["max_grids"] = max(1, int(max_grids))
            sm["hero_image"] = slide_image_for_slot(sn, 0)
            slide_entries.append(sm)

        has_discussion = any(str(c.get("kind") or "").lower() == "discussion" for c in chunk_entries)
        groups.append({
            "group_id": g_idx,
            "chunk_nums": gc,
            "slide_nums": gs,
            "slides": slide_entries,
            "chunks": chunk_entries,
            "flashback_catalog": flashback_catalog if has_discussion else [],
        })

    audio_info = {
        "total_chunks": len(chunks),
        "en_wavs_probed": en_present,
        "hi_wavs_probed": hi_present,
        "total_groups": len(groups),
        "flashback_slides_available": len(flashback_catalog),
    }
    return groups, audio_info


def group_agent_payload(batch_groups: list[dict]) -> dict:
    """Build a compact JSON payload for one LLM Variation Director batch call."""
    out_groups = []
    flashback_candidates: list[dict] = []
    for g in batch_groups:
        if not flashback_candidates and g.get("flashback_catalog"):
            flashback_candidates = [
                {
                    "slide": fb["slide"],
                    "title": fb["title"],
                    "location": fb["location"],
                    "characters": fb["characters"],
                    "summary": fb["summary"],
                    "available_slots": fb["available_slots"],
                }
                for fb in g["flashback_catalog"]
            ]
        slides_compact = []
        for s in g["slides"]:
            mp = str(s.get("muse_prompt") or "").strip()
            if len(mp) > 650:
                mp = mp[:647].rsplit(" ", 1)[0] + "..."
            slides_compact.append({
                "slide": s["slide"],
                "title": s.get("title") or f"Slide {s['slide']}",
                "type": s.get("type") or "scene",
                "location": s.get("location") or "",
                "characters": list(s.get("characters") or []),
                "est_total_duration_s": s.get("est_total_duration_s", 30.0),
                "recommended_grids": s.get("recommended_grids", 2),
                "max_grids": s.get("max_grids", 2),
                "muse_prompt": mp,
            })
        chunks_compact = []
        for c in g["chunks"]:
            chunks_compact.append({
                "chunk": c["chunk"],
                "kind": c["kind"],
                "emotion": c["emotion"],
                "slides": list(c["slides"]),
                "duration_en_s": c["duration_en_s"],
                "duration_hi_s": c["duration_hi_s"],
                "text_en": c["text_en"],
                "acoustic_beats_en": [
                    {
                        "index": b["index"],
                        "start_s": b["start_s"],
                        "end_s": b["end_s"],
                        "duration_s": b["duration_s"],
                        "text": b["text"],
                    }
                    for b in (c.get("acoustic_beats_en") or [])
                ],
            })
        out_groups.append({
            "group_id": g["group_id"],
            "slides": slides_compact,
            "chunks": chunks_compact,
        })
    payload: dict = {"groups": out_groups}
    if flashback_candidates:
        payload["flashback_candidates"] = flashback_candidates
    return payload


# --- Contextual Prompt Compilation (2x2 Grids + Single-Tile Redos) ------------

def is_detail_or_broll_slot(slot_dict: dict | None) -> bool:
    """Return True if a planned variation slot is a detail/prop/environmental cutaway."""
    if not isinstance(slot_dict, dict):
        return False
    if slot_dict.get("is_detail_or_broll") is True:
        return True
    blob = " ".join(
        str(slot_dict.get(k) or "").lower()
        for k in ("shot_scale", "subject_focus", "prompt")
    )
    return any(kw in blob for kw in _DETAIL_KEYWORDS)


def compose_grid_prompt(slide_meta: dict, grid_index: int, slots: list[dict]) -> str:
    """Compile 4 contextual slot dicts into a full 2x2 variation grid prompt."""
    title = str(slide_meta.get("title") or f"Slide {slide_meta.get('slide', '')}").strip()
    location = str(slide_meta.get("location") or "").strip()
    chars = [str(c).strip() for c in (slide_meta.get("characters") or []) if str(c).strip()]
    base_desc = str(slide_meta.get("muse_prompt") or "").strip()
    if len(base_desc) > 520:
        base_desc = base_desc[:517].rsplit(" ", 1)[0] + "..."

    cast_line = (
        f"Staged characters: {', '.join(chars)}."
        if chars
        else "No named close-up characters (architectural/environmental scene)."
    )
    loc_line = f" Location: {location}." if location else ""
    ctx = (
        f"Using the attached finalized hero illustration for '{title}'{loc_line} ({cast_line}) "
        f"as the locked 3D scene master reference"
        + (f" - scene summary: {base_desc}" if base_desc else "")
        + ", generate a 2x2 grid of four dramatically different, story-beat-driven camera angles "
        "within this exact same 3D scene:\n"
    )
    ordered = sorted(slots, key=lambda x: int(x.get("slot") or 0))
    lines: list[str] = []
    for idx, sl in enumerate(ordered[:4]):
        quad = QUADRANT_LABELS[idx]
        scale = str(sl.get("shot_scale") or "Distinct Camera Angle").strip()
        beat = str(sl.get("beat_anchor") or "").strip()
        focus = str(sl.get("subject_focus") or "").strip()
        prompt = str(sl.get("prompt") or "").strip()
        hdr = f"{quad} PANEL ({scale}" + (f" - {focus}" if focus else "") + ")"
        beat_note = f" [Audio beat: {beat}]" if beat else ""
        lines.append(f"- {hdr}:{beat_note} {prompt}")
    body = "\n".join(lines)
    return f"{ctx}{body}\n\n{VARIATION_STYLE_AND_GRID_RULES}"


def compose_tile_prompt_role(slot_dict: dict) -> str:
    """Format one planned slot for single-tile 1K redos and Decision QA context."""
    scale = str(slot_dict.get("shot_scale") or "Distinct Camera Angle").strip()
    focus = str(slot_dict.get("subject_focus") or "").strip()
    beat = str(slot_dict.get("beat_anchor") or "").strip()
    prompt = str(slot_dict.get("prompt") or "").strip()
    parts = [f"{scale}" + (f" on {focus}" if focus else "")]
    if beat:
        parts.append(f"(matching spoken beat: '{beat}')")
    if prompt:
        parts.append(f"- {prompt}")
    return " ".join(parts).strip()


# --- Default Fallback Slots + Deterministic Validation & Timing Repair --------

def _default_slot_spec(slide_meta: dict, slot_num: int, beat_hint: str = "") -> dict:
    """Deterministic geometrically diverse fallback slot anchored to the slide."""
    chars = [str(c).strip() for c in (slide_meta.get("characters") or []) if str(c).strip()]
    c1 = chars[0] if chars else "the main landmark"
    c2 = chars[1] if len(chars) >= 2 else c1
    quad = QUADRANT_LABELS[(slot_num - 1) % 4]
    beat_suffix = f" Reflecting the spoken moment: {beat_hint}." if beat_hint else ""

    if len(chars) >= 2:
        specs = {
            1: ("Tight Head-and-Shoulders Close-Up", c1, False,
                f"Camera pushed tightly in and angled 35-45 degrees off the hero axis onto {c1} on the left third; face, hair/crown, and shoulders fill >=55% of frame height.{beat_suffix}"),
            2: ("Over-the-Shoulder Medium Close-Up", c2, False,
                f"Camera tucked tightly behind one figure's draped shoulder (filling 35-40% of one edge), framing {c2} chest-up in sharp focus across the frame.{beat_suffix}"),
            3: ("Opposite-Side Counter-Angle Close-Up", c2, False,
                f"Camera rotated 55-70 degrees to the opposite side placing {c2} on the right third in a tight head-and-shoulders close-up filling >=55% of frame height.{beat_suffix}"),
            4: ("Tight Macro Detail Insert", "hands and focal scene prop", True,
                f"Tight macro detail insert where hands, ceremonial gesture, scroll, vessel, weapon grip, or sacred prop fills >=65% of the frame (strictly modest framing).{beat_suffix}"),
            5: ("Close Heroic Low-Angle Medium", c1, False,
                f"Close waist-up low-angle shot tilted 35-40 degrees upward at {c1} (filling >=55% of frame height) with arches, canopy, or sky rising overhead.{beat_suffix}"),
            6: ("Steep 50-Degree Overhead High-Corner", f"{c1} and {c2}", False,
                f"Steep 50-degree overhead corner down-tilt pushing the horizon completely off-frame so floor, courtyard, or ground geometry fills >=75% around the characters.{beat_suffix}"),
            7: ("90-Degree Lateral Medium Two-Shot", f"{c1} and {c2}", False,
                f"Camera relocated a full 90 degrees laterally so {c1} and {c2} face each other in waist-up side-profile across the frame against a rotated backdrop.{beat_suffix}"),
            8: ("Tight 85mm Environmental B-Roll Close-Up", "in-scene atmospheric detail", True,
                f"85mm close-up isolating one evocative in-scene setting motif (oil lamp, altar embers/smoke, carved arch, garlands, or sunlit foliage) filling >=65% of the frame.{beat_suffix}"),
        }
    elif len(chars) == 1:
        specs = {
            1: ("Tight Head-and-Shoulders Close-Up", c1, False,
                f"Tight close-up angled 35-45 degrees off the hero axis on {c1}; face, eyes, and shoulders fill >=55% of frame height.{beat_suffix}"),
            2: ("90-Degree Pure Side-Profile Close-Up", c1, False,
                f"Camera relocated 90 degrees laterally framing {c1} chest-up in crisp side profile (>=55% height) against lateral scene depth.{beat_suffix}"),
            3: ("Over-the-Shoulder Reverse Gaze View", c1, False,
                f"Camera tucked behind {c1}'s draped shoulder (35-40% of edge) looking outward along their gaze toward the courtyard, altar, or horizon.{beat_suffix}"),
            4: ("Tight Macro Detail Insert", f"{c1}'s hands or focal prop", True,
                f"Tight macro insert of {c1}'s hands, gesture, brass oil lamp, scroll, or focal scene prop filling >=65% of the frame (strictly modest framing).{beat_suffix}"),
            5: ("Close Heroic Low-Angle Medium", c1, False,
                f"Close waist-up low-angle shot tilted 35-40 degrees upward at {c1} (>=55% height) against arches, pillars, canopy, or sky.{beat_suffix}"),
            6: ("Steep 50-Degree Overhead High-Corner", c1, False,
                f"Steep overhead corner down-tilt with horizon off-frame so floor, veranda, path, or courtyard fills >=75% around {c1}.{beat_suffix}"),
            7: ("Opposite-Quarter Waist-Up Profile", c1, False,
                f"Camera moved 75-90 degrees to {c1}'s opposite side at tight waist-up medium distance (>=55% height) emphasizing expressive gesture and rim light.{beat_suffix}"),
            8: ("Tight 85mm Environmental B-Roll Close-Up", "in-scene atmospheric detail", True,
                f"85mm close-up isolating one atmospheric motif from the scene (flickering brass diya, drifting smoke, carved stone arch, or sunlit blossoms) filling >=65% of frame.{beat_suffix}"),
        }
    else:
        specs = {
            1: ("Ground-Level Steep Upward Tilt", "towering landmark", True,
                f"Ground-level camera tilted sharply 50 degrees upward at one towering spire, archway, cliff, or canopy filling >=60% of frame.{beat_suffix}"),
            2: ("100mm Telephoto Focal Close-Up", "central architectural or natural motif", True,
                f"Tight telephoto close-up isolating one central architectural or natural focal landmark filling >=70% of frame.{beat_suffix}"),
            3: ("Reverse-Axis Inside-Out Perspective", "inverted scene overlook", True,
                f"Camera relocated 150-180 degrees to the opposite side looking back across the setting so horizon and depth invert from the hero.{beat_suffix}"),
            4: ("Extreme Macro Atmospheric Detail", "foreground texture and light", True,
                f"Tight macro foreground insert of carved sandstone relief, glowing brass lamps, water ripples, garlands, or blossoms filling >=70% of frame.{beat_suffix}"),
            5: ("Diagonal Low-Angle Corridor Lead-In", "receding architecture or trail", True,
                f"Low camera tucked along one stone edge, pillar line, or forest path looking sharply diagonally in steep perspective.{beat_suffix}"),
            6: ("Steep 50-Degree Overhead Overlook", "courtyard or terrain pattern", True,
                f"Steep overhead high-angle view pushing horizon off the top edge so ground geometry, river, or rooftops fill >=80% of frame.{beat_suffix}"),
            7: ("Backlit Architectural or Canopy Silhouette", "rim-lit silhouette motif", True,
                f"Close camera near a parapet or boulder framing one bold backlit spire, gateway, or ancient tree filling >=55% against sunlit sky.{beat_suffix}"),
            8: ("85mm Environmental Mood Close-Up", "atmospheric light detail", True,
                f"Tight 85mm close-up isolating drifting smoke catching light shafts, glowing lamps on water, or wind-swept blossoms filling >=70% of frame.{beat_suffix}"),
        }

    scale, focus, is_det, prompt = specs[((slot_num - 1) % 8) + 1]
    return {
        "slot": slot_num,
        "quadrant": quad,
        "beat_anchor": beat_hint or f"Scene beat {slot_num}",
        "shot_scale": scale,
        "subject_focus": focus,
        "is_detail_or_broll": is_det,
        "prompt": prompt,
    }


def _reconcile_cue_timings(
    cues: list[dict],
    total_dur_s: float,
    *,
    pauses: list[dict] | None = None,
    min_shot_s: float = DEFAULT_MIN_SHOT_S,
    snap_pauses: bool = True,
    snap_window_s: float = DEFAULT_PAUSE_SNAP_WINDOW_S,
) -> list[dict]:
    """Normalize cues to cover `[0.0, total_dur_s]` contiguously with floor + pause snapping."""
    total = round(max(0.1, float(total_dur_s)), 3)
    if not cues:
        return []
    n = len(cues)
    # Extract raw positive weights (prefer explicit start/end spans, else share, else uniform).
    raw_durs: list[float] = []
    for c in cues:
        d = 0.0
        if c.get("end_s") is not None and c.get("start_s") is not None:
            try:
                d = float(c["end_s"]) - float(c["start_s"])
            except (TypeError, ValueError):
                d = 0.0
        if d <= 0.0 and c.get("duration_s") is not None:
            try:
                d = float(c["duration_s"])
            except (TypeError, ValueError):
                d = 0.0
        if d <= 0.0 and c.get("share") is not None:
            try:
                d = float(c["share"]) * total
            except (TypeError, ValueError):
                d = 0.0
        raw_durs.append(max(0.05, d) if d > 0.0 else total / float(n))

    sum_raw = sum(raw_durs) or 1.0
    durs = [total * (d / sum_raw) for d in raw_durs]

    # Drop/merge cues only if total cannot sustain min_shot_s for all cues;
    # otherwise enforce a soft floor by borrowing proportionally from longer cues.
    eff_min = min(float(min_shot_s), total / float(n))
    for _ in range(4):
        short_idxs = [i for i, d in enumerate(durs) if d < eff_min - 1e-6]
        if not short_idxs:
            break
        deficit = sum(eff_min - durs[i] for i in short_idxs)
        surplus_idxs = [i for i, d in enumerate(durs) if d > eff_min + 1e-6]
        surplus_total = sum(durs[i] - eff_min for i in surplus_idxs)
        if surplus_total <= 1e-6:
            durs = [total / float(n)] * n
            break
        for i in short_idxs:
            durs[i] = eff_min
        scale_down = max(0.0, (surplus_total - deficit) / surplus_total)
        for i in surplus_idxs:
            durs[i] = eff_min + (durs[i] - eff_min) * scale_down

    # Build internal cut timestamps and optionally snap each boundary to nearby WAV silence.
    cuts: list[float] = []
    acc = 0.0
    for d in durs[:-1]:
        acc += d
        cuts.append(acc)

    if snap_pauses and pauses and cuts:
        snapped_cuts: list[float] = []
        prev_t = 0.0
        for idx, cut_t in enumerate(cuts):
            rem = len(cuts) - idx
            lo = prev_t + eff_min
            hi = total - rem * eff_min
            if hi > lo:
                p = _best_pause_near(cut_t, pauses, window_s=snap_window_s, lo_s=lo, hi_s=hi)
                if p is not None:
                    cut_t = float(p["mid_s"])
                else:
                    cut_t = min(max(cut_t, lo), hi)
            else:
                cut_t = min(max(cut_t, prev_t + 0.1), total - 0.1)
            snapped_cuts.append(round(cut_t, 3))
            prev_t = snapped_cuts[-1]
        cuts = snapped_cuts
    else:
        cuts = [round(t, 3) for t in cuts]

    out: list[dict] = []
    cursor = 0.0
    for i in range(n):
        end_t = total if i == n - 1 else cuts[i]
        end_t = round(max(cursor + 0.05, min(total, end_t)), 3) if i < n - 1 else total
        seg_dur = round(end_t - cursor, 3)
        out.append({
            "start_s": round(cursor, 3),
            "end_s": end_t,
            "duration_s": seg_dur,
        })
        cursor = end_t
    return out


def build_fallback_group(
    group_meta: dict,
    *,
    min_shot_s: float = DEFAULT_MIN_SHOT_S,
    snap_pauses: bool = True,
    used_flashback_slides: set[int] | None = None,
    enable_flashbacks: bool = True,
) -> dict:
    """Deterministic audio-beat fallback plan (`--dry-run` or LLM failure repair)."""
    slides_out: dict[int, dict] = {}
    chunks_meta = group_meta["chunks"]
    fb_catalog = list(group_meta.get("flashback_catalog") or []) if enable_flashbacks else []
    used_fb = used_flashback_slides if used_flashback_slides is not None else set()

    # Collect spoken beats per slide to hint fallback slot descriptions.
    slide_beats: dict[int, list[str]] = defaultdict(list)
    for cm in chunks_meta:
        beats = [b["text"] for b in (cm.get("acoustic_beats_en") or []) if b.get("text")]
        if not beats and cm.get("text_en"):
            beats = [cm["text_en"]]
        c_slides = cm["slides"]
        n_sl = max(1, len(c_slides))
        for j, sn in enumerate(c_slides):
            lo = (j * len(beats)) // n_sl
            hi = max(lo + 1, ((j + 1) * len(beats)) // n_sl)
            slide_beats[sn].extend(beats[lo:hi])

    for sm in group_meta["slides"]:
        sn = int(sm["slide"])
        g_cnt = int(sm.get("recommended_grids") or 2)
        n_slots = g_cnt * 4
        b_list = slide_beats.get(sn) or []
        slots: list[dict] = []
        for k in range(1, n_slots + 1):
            hint = b_list[(k - 1) % len(b_list)][:90] if b_list else ""
            slots.append(_default_slot_spec(sm, k, beat_hint=hint))
        grid_prompts = {
            str(g): compose_grid_prompt(sm, g, slots[(g - 1) * 4 : g * 4])
            for g in range(1, g_cnt + 1)
        }
        slides_out[sn] = {
            "slide": sn,
            "title": sm.get("title") or f"Slide {sn}",
            "type": sm.get("type") or "scene",
            "location": sm.get("location") or "",
            "characters": list(sm.get("characters") or []),
            "hero_image": slide_image_for_slot(sn, 0),
            "grid_count": g_cnt,
            "slots": slots,
            "grid_prompts": grid_prompts,
        }

    # Track next variation slot per slide so multi-chunk slides progress cleanly without restarting.
    next_slot_cursor: dict[int, int] = {sn: 1 for sn in slides_out}
    slide_seen_hero: set[int] = set()
    move_cycle = ("push_in", "pan_right", "pan_left", "pull_out")
    chunks_out: list[dict] = []

    for cm in chunks_meta:
        c_slides = list(cm["slides"])
        en_dur = float(cm["duration_en_s"])
        hi_dur = float(cm["duration_hi_s"])
        beats_en = cm.get("acoustic_beats_en") or []

        raw_cues: list[dict] = []
        n_sl = len(c_slides)
        for s_pos, sn in enumerate(c_slides):
            sl_dur_est = en_dur / float(max(1, n_sl))
            max_slots = slides_out[sn]["grid_count"] * 4
            # Target ~5.5s per cue, capped to available slots + hero.
            want_cues = max(1, min(1 + max_slots, int(round(sl_dur_est / 5.5))))
            want_cues = min(want_cues, max(1, int(sl_dur_est // max(1.0, min_shot_s))))
            # Split chunk's acoustic beats proportionally for this slide.
            if beats_en:
                b_lo = (s_pos * len(beats_en)) // n_sl
                b_hi = max(b_lo + 1, ((s_pos + 1) * len(beats_en)) // n_sl)
                s_beats = beats_en[b_lo:b_hi]
            else:
                s_beats = []

            for k in range(want_cues):
                if k == 0 and sn not in slide_seen_hero:
                    slot_id = 0
                    slide_seen_hero.add(sn)
                else:
                    slot_id = next_slot_cursor[sn]
                    if slot_id > max_slots:
                        slot_id = ((slot_id - 1) % max_slots) + 1
                    next_slot_cursor[sn] = slot_id + 1

                if s_beats:
                    bi = min(len(s_beats) - 1, int(k * len(s_beats) / float(want_cues)))
                    beat_txt = s_beats[bi]["text"]
                else:
                    beat_txt = cm.get("text_en", "")[:120]

                slot_meta = (
                    slides_out[sn]["slots"][slot_id - 1]
                    if 1 <= slot_id <= len(slides_out[sn]["slots"])
                    else None
                )
                reason = (
                    f"Establish {slides_out[sn]['title']} scene"
                    if slot_id == 0
                    else f"{slot_meta['shot_scale']} ({slot_meta['subject_focus']})"
                )
                raw_cues.append({
                    "slide": sn,
                    "slot": slot_id,
                    "image": slide_image_for_slot(sn, slot_id),
                    "duration_s": sl_dur_est / float(want_cues),
                    "beat_text_en": beat_txt,
                    "reason": reason,
                    "camera_move": "hold" if cm["kind"] == "discussion" and k % 2 == 1 else move_cycle[(len(raw_cues)) % len(move_cycle)],
                })

        # Intercut 1-2 `$0` narration-slide flashbacks into long discussion chunks.
        if cm["kind"] == "discussion" and fb_catalog and len(raw_cues) >= 3:
            callbacks = pick_discussion_flashbacks(
                cm, fb_catalog, used_slides=used_fb
            )
            if callbacks:
                n_beats = max(1, len(beats_en))
                n_cues = len(raw_cues)
                replaced_positions: set[int] = set()
                for cb in callbacks:
                    # Map matched beat index onto an interior cue slot (never first or last).
                    pos = int(round(cb["beat_idx"] * (n_cues - 1) / float(max(1, n_beats - 1))))
                    pos = max(1, min(n_cues - 2, pos))
                    if any(abs(pos - rp) <= 1 for rp in replaced_positions):
                        cands = [
                            p for p in range(1, n_cues - 1)
                            if all(abs(p - rp) > 1 for rp in replaced_positions)
                        ]
                        if not cands:
                            continue
                        pos = min(cands, key=lambda p: abs(p - pos))
                    replaced_positions.add(pos)
                    raw_cues[pos] = {
                        "slide": cb["slide"],
                        "slot": cb["slot"],
                        "image": slide_image_for_slot(cb["slide"], cb["slot"]),
                        "duration_s": cb["duration_s"],
                        "beat_text_en": cb["beat_text"],
                        "reason": f"Flashback callback: {cb['title']}",
                        "camera_move": "push_in" if cb["slot"] == 0 else "pan_right",
                        "is_flashback": True,
                    }

        en_times = _reconcile_cue_timings(
            raw_cues, en_dur, pauses=cm.get("pauses_en"), min_shot_s=min_shot_s, snap_pauses=snap_pauses
        )
        shares = [round(t["duration_s"] / en_dur, 6) if en_dur > 0 else 1.0 / len(raw_cues) for t in en_times]
        hi_seed = [{"share": sh} for sh in shares]
        hi_times = _reconcile_cue_timings(
            hi_seed, hi_dur, pauses=cm.get("pauses_hi"), min_shot_s=min_shot_s, snap_pauses=snap_pauses
        )

        final_cues: list[dict] = []
        for cue, et, ht, sh in zip(raw_cues, en_times, hi_times, shares):
            cue_obj = {
                "slide": cue["slide"],
                "slot": cue["slot"],
                "image": cue["image"],
                "beat_text_en": cue["beat_text_en"],
                "reason": cue["reason"],
                "camera_move": cue["camera_move"],
                "share": round(sh, 5),
                "en": et,
                "hi": ht,
            }
            if cue.get("is_flashback"):
                cue_obj["is_flashback"] = True
            final_cues.append(cue_obj)

        chunks_out.append({
            "chunk": cm["chunk"],
            "script_index": cm["script_index"],
            "kind": cm["kind"],
            "emotion": cm["emotion"],
            "slides": c_slides,
            "duration_en_s": en_dur,
            "duration_hi_s": hi_dur,
            "audio_en_file": cm.get("audio_en_file"),
            "audio_hi_file": cm.get("audio_hi_file"),
            "cues": final_cues,
        })

    return {"group_id": group_meta["group_id"], "slides": slides_out, "chunks": chunks_out}


def validate_and_repair_group(
    raw_group: dict | None,
    group_meta: dict,
    *,
    min_shot_s: float = DEFAULT_MIN_SHOT_S,
    snap_pauses: bool = True,
) -> tuple[dict, list[str]]:
    """Deterministically validate & repair one LLM Variation Director group output."""
    fallback = build_fallback_group(group_meta, min_shot_s=min_shot_s, snap_pauses=snap_pauses)
    warnings: list[str] = []
    if not isinstance(raw_group, dict):
        warnings.append(f"group {group_meta['group_id']}: missing/non-dict LLM output; used fallback")
        return fallback, warnings

    slide_meta_by_num = {int(s["slide"]): s for s in group_meta["slides"]}
    raw_slides_by_num: dict[int, dict] = {}
    for rs in raw_group.get("slides") or []:
        if isinstance(rs, dict) and rs.get("slide") is not None:
            try:
                raw_slides_by_num[int(rs["slide"])] = rs
            except (TypeError, ValueError):
                pass

    repaired_slides: dict[int, dict] = {}
    for sn, sm in slide_meta_by_num.items():
        fb_slide = fallback["slides"][sn]
        rs = raw_slides_by_num.get(sn)
        if not isinstance(rs, dict):
            warnings.append(f"slide {sn}: missing from LLM output; used fallback slots")
            repaired_slides[sn] = fb_slide
            continue

        max_g = max(1, int(sm.get("max_grids") or DEFAULT_MAX_GRIDS))
        raw_slots = rs.get("slots") if isinstance(rs.get("slots"), list) else []
        try:
            g_cnt = int(rs.get("grid_count") or sm.get("recommended_grids") or 2)
        except (TypeError, ValueError):
            g_cnt = int(sm.get("recommended_grids") or 2)
        if len(raw_slots) > 4 and max_g >= 2:
            g_cnt = max(g_cnt, 2)
        g_cnt = max(1, min(max_g, g_cnt))
        n_slots = g_cnt * 4

        by_slot: dict[int, dict] = {}
        for idx, rsl in enumerate(raw_slots):
            if not isinstance(rsl, dict):
                continue
            try:
                k = int(rsl.get("slot") or (idx + 1))
            except (TypeError, ValueError):
                k = idx + 1
            if 1 <= k <= n_slots and k not in by_slot:
                by_slot[k] = rsl

        slots: list[dict] = []
        for k in range(1, n_slots + 1):
            rsl = by_slot.get(k)
            fb_slot = (
                fb_slide["slots"][k - 1]
                if k <= len(fb_slide["slots"])
                else _default_slot_spec(sm, k)
            )
            prompt_txt = str((rsl or {}).get("prompt") or "").strip()
            if len(prompt_txt) < 20:
                warnings.append(f"slide {sn} slot {k}: missing/short prompt; used fallback slot")
                slots.append(fb_slot)
                continue
            scale = str(rsl.get("shot_scale") or fb_slot["shot_scale"]).strip()
            focus = str(rsl.get("subject_focus") or fb_slot["subject_focus"]).strip()
            beat = str(rsl.get("beat_anchor") or fb_slot["beat_anchor"]).strip()
            raw_det = rsl.get("is_detail_or_broll")
            is_det = bool(raw_det) if isinstance(raw_det, bool) else is_detail_or_broll_slot({
                "shot_scale": scale, "subject_focus": focus, "prompt": prompt_txt
            })
            slots.append({
                "slot": k,
                "quadrant": QUADRANT_LABELS[(k - 1) % 4],
                "beat_anchor": beat,
                "shot_scale": scale,
                "subject_focus": focus,
                "is_detail_or_broll": is_det,
                "prompt": prompt_txt,
            })

        grid_prompts = {
            str(g): compose_grid_prompt(sm, g, slots[(g - 1) * 4 : g * 4])
            for g in range(1, g_cnt + 1)
        }
        repaired_slides[sn] = {
            "slide": sn,
            "title": sm.get("title") or f"Slide {sn}",
            "type": sm.get("type") or "scene",
            "location": sm.get("location") or "",
            "characters": list(sm.get("characters") or []),
            "hero_image": slide_image_for_slot(sn, 0),
            "grid_count": g_cnt,
            "slots": slots,
            "grid_prompts": grid_prompts,
        }

    # Validate & repair per-chunk timed cue schedules.
    raw_chunks_by_num: dict[int, dict] = {}
    for rc in raw_group.get("chunks") or []:
        if isinstance(rc, dict) and rc.get("chunk") is not None:
            try:
                raw_chunks_by_num[int(rc["chunk"])] = rc
            except (TypeError, ValueError):
                pass
    fb_chunks_by_num = {int(c["chunk"]): c for c in fallback["chunks"]}

    fb_catalog_map = {
        int(f["slide"]): f
        for f in (group_meta.get("flashback_catalog") or [])
        if isinstance(f, dict) and f.get("slide") is not None
    }

    repaired_chunks: list[dict] = []
    for cm in group_meta["chunks"]:
        cid = int(cm["chunk"])
        c_slides = list(cm["slides"])
        valid_slides = set(c_slides)
        is_disc = str(cm.get("kind") or "").lower() == "discussion"
        slide_rank = {sn: pos for pos, sn in enumerate(c_slides)}
        en_dur = float(cm["duration_en_s"])
        hi_dur = float(cm["duration_hi_s"])

        rc = raw_chunks_by_num.get(cid)
        raw_cues = (rc.get("cues") if isinstance(rc, dict) else None) or []
        cleaned: list[dict] = []
        fb_kept = 0
        for cue in raw_cues:
            if not isinstance(cue, dict):
                continue
            try:
                sn = int(cue.get("slide"))
            except (TypeError, ValueError):
                sn = c_slides[0]

            is_flashback = False
            if sn not in valid_slides:
                if is_disc and sn in fb_catalog_map:
                    if fb_kept >= 3:
                        warnings.append(f"chunk {cid}: capped extra flashback cue on slide {sn}")
                        continue
                    is_flashback = True
                    fb_kept += 1
                else:
                    warnings.append(f"chunk {cid}: dropped cue referencing unassigned slide {sn}")
                    continue

            try:
                slot_id = int(cue.get("slot", 0))
            except (TypeError, ValueError):
                slot_id = 0

            if is_flashback:
                fb_rec = fb_catalog_map[sn]
                avail_slots = [int(x) for x in (fb_rec.get("available_slots") or [0])]
                max_slot = int(fb_rec.get("max_slot", max(avail_slots) if avail_slots else 0))
                if slot_id < 0 or slot_id > max_slot or (avail_slots and slot_id not in avail_slots):
                    warnings.append(f"chunk {cid}: clamped flashback slide {sn} slot {slot_id} -> 0")
                    slot_id = 0
            else:
                max_slot = repaired_slides[sn]["grid_count"] * 4
                if slot_id < 0 or slot_id > max_slot:
                    warnings.append(f"chunk {cid}: clamped slide {sn} slot {slot_id} -> 0")
                    slot_id = 0
            move = str(cue.get("camera_move") or "push_in").strip().lower()
            if move not in ALLOWED_CAMERA_MOVES:
                move = "push_in"
            cleaned.append({
                "slide": sn,
                "slot": slot_id,
                "image": slide_image_for_slot(sn, slot_id),
                "start_s": cue.get("start_s"),
                "end_s": cue.get("end_s"),
                "duration_s": cue.get("duration_s"),
                "share": cue.get("share"),
                "beat_text_en": str(cue.get("beat_text_en") or "").strip(),
                "reason": str(cue.get("reason") or "").strip(),
                "camera_move": move,
                "is_flashback": is_flashback,
                "_orig_idx": len(cleaned),
            })

        if not cleaned:
            warnings.append(f"chunk {cid}: no usable cues from LLM; used fallback")
            repaired_chunks.append(fb_chunks_by_num[cid])
            continue

        # Ensure every slide assigned to the chunk appears at least once (av_mapping invariant).
        present_slides = {c["slide"] for c in cleaned}
        missing_slides = [sn for sn in c_slides if sn not in present_slides]
        if missing_slides:
            warnings.append(f"chunk {cid}: inserted missing assigned slide(s) {missing_slides}")
            for sn in missing_slides:
                cleaned.append({
                    "slide": sn,
                    "slot": 0,
                    "image": slide_image_for_slot(sn, 0),
                    "duration_s": max(min_shot_s, en_dur / float(max(1, len(c_slides) + len(cleaned)))),
                    "beat_text_en": "",
                    "reason": f"Ensure full coverage for {repaired_slides[sn]['title']}",
                    "camera_move": "push_in",
                    "is_flashback": False,
                    "_orig_idx": len(cleaned),
                })

        # Keep slide transitions in av_mapping order (narration chunks; flashbacks keep timestamp order).
        if len(c_slides) > 1 and not is_disc:
            cleaned.sort(key=lambda c: (slide_rank[c["slide"]], c["_orig_idx"]))

        # Enforce max cue count so average shot stays >= min_shot_s.
        max_cues = max(len(c_slides), int(en_dur // max(1.0, min_shot_s)))
        while len(cleaned) > max_cues:
            # Drop the shortest redundant cue on a slide that appears more than once (or excess flashback).
            slide_counts: dict[int, int] = defaultdict(int)
            for c in cleaned:
                slide_counts[c["slide"]] += 1
            droppable = [
                i for i, c in enumerate(cleaned)
                if slide_counts[c["slide"]] > 1 or c.get("is_flashback")
            ]
            if not droppable:
                break
            def _cue_span(item: dict) -> float:
                try:
                    if item.get("end_s") is not None and item.get("start_s") is not None:
                        return float(item["end_s"]) - float(item["start_s"])
                    return float(item.get("duration_s") or 0.0)
                except (TypeError, ValueError):
                    return 0.0
            drop_i = min(droppable, key=lambda i: (_cue_span(cleaned[i]), -i))
            cleaned.pop(drop_i)

        en_times = _reconcile_cue_timings(
            cleaned, en_dur, pauses=cm.get("pauses_en"), min_shot_s=min_shot_s, snap_pauses=snap_pauses
        )
        shares = [
            round(t["duration_s"] / en_dur, 6) if en_dur > 0 else 1.0 / len(cleaned)
            for t in en_times
        ]
        hi_times = _reconcile_cue_timings(
            [{"share": sh} for sh in shares],
            hi_dur,
            pauses=cm.get("pauses_hi"),
            min_shot_s=min_shot_s,
            snap_pauses=snap_pauses,
        )

        final_cues: list[dict] = []
        for cue, et, ht, sh in zip(cleaned, en_times, hi_times, shares):
            sn = cue["slide"]
            slot_id = cue["slot"]
            reason = cue["reason"]
            if not reason:
                if cue.get("is_flashback"):
                    fb_title = (fb_catalog_map.get(sn) or {}).get("title") or f"Slide {sn}"
                    reason = f"Flashback callback: {fb_title}"
                elif slot_id == 0:
                    reason = f"Establish {repaired_slides[sn]['title']}"
                else:
                    s_obj = repaired_slides[sn]["slots"][slot_id - 1]
                    reason = f"{s_obj['shot_scale']} ({s_obj['subject_focus']})"
            cue_obj = {
                "slide": sn,
                "slot": slot_id,
                "image": cue["image"],
                "beat_text_en": cue["beat_text_en"],
                "reason": reason,
                "camera_move": cue["camera_move"],
                "share": round(sh, 5),
                "en": et,
                "hi": ht,
            }
            if cue.get("is_flashback"):
                cue_obj["is_flashback"] = True
            final_cues.append(cue_obj)

        repaired_chunks.append({
            "chunk": cid,
            "script_index": cm["script_index"],
            "kind": cm["kind"],
            "emotion": cm["emotion"],
            "slides": c_slides,
            "duration_en_s": en_dur,
            "duration_hi_s": hi_dur,
            "audio_en_file": cm.get("audio_en_file"),
            "audio_hi_file": cm.get("audio_hi_file"),
            "cues": final_cues,
        })

    return {
        "group_id": group_meta["group_id"],
        "slides": repaired_slides,
        "chunks": repaired_chunks,
    }, warnings


def assemble_chapter_plan(
    chapter: str,
    strategy: str,
    group_results: list[dict],
    audio_info: dict,
    *,
    warnings: list[str] | None = None,
) -> dict:
    """Merge validated group results into the canonical chapter variation plan JSON."""
    slides_by_key: dict[str, dict] = {}
    all_chunks: list[dict] = []
    for gr in group_results:
        for sn, srec in (gr.get("slides") or {}).items():
            slides_by_key[str(int(sn))] = srec
        all_chunks.extend(gr.get("chunks") or [])

    sorted_slides = {
        k: slides_by_key[k] for k in sorted(slides_by_key.keys(), key=lambda x: int(x))
    }
    all_chunks.sort(key=lambda c: int(c.get("script_index", c.get("chunk", 0))))

    # Stamp chapter-absolute cumulative start/end timestamps for EN and HI.
    cursor = {"en": 0.0, "hi": 0.0}
    total_cues = 0
    flashback_cues = 0
    for c in all_chunks:
        c["chapter_en"] = {
            "start_s": round(cursor["en"], 3),
            "end_s": round(cursor["en"] + float(c.get("duration_en_s") or 0.0), 3),
        }
        c["chapter_hi"] = {
            "start_s": round(cursor["hi"], 3),
            "end_s": round(cursor["hi"] + float(c.get("duration_hi_s") or 0.0), 3),
        }
        for cue in c.get("cues") or []:
            total_cues += 1
            if cue.get("is_flashback"):
                flashback_cues += 1
            for lang in ("en", "hi"):
                lt = cue.get(lang)
                if isinstance(lt, dict):
                    lt["chapter_start_s"] = round(cursor[lang] + float(lt["start_s"]), 3)
                    lt["chapter_end_s"] = round(cursor[lang] + float(lt["end_s"]), 3)
        cursor["en"] = round(cursor["en"] + float(c.get("duration_en_s") or 0.0), 3)
        cursor["hi"] = round(cursor["hi"] + float(c.get("duration_hi_s") or 0.0), 3)

    total_grids = sum(int(s.get("grid_count") or 0) for s in sorted_slides.values())
    total_slots = sum(len(s.get("slots") or []) for s in sorted_slides.values())

    return {
        "version": PLAN_VERSION,
        "chapter": chapter,
        "strategy": strategy,
        "audio": {
            **audio_info,
            "chapter_total_en_s": cursor["en"],
            "chapter_total_hi_s": cursor["hi"],
        },
        "summary": {
            "slides_planned": len(sorted_slides),
            "total_grids": total_grids,
            "total_variation_slots": total_slots,
            "chunks_planned": len(all_chunks),
            "total_cues": total_cues,
            "flashback_cues": flashback_cues,
            "warnings_count": len(warnings or []),
        },
        "warnings": list(warnings or []),
        "slides": sorted_slides,
        "chunks": all_chunks,
    }


def _fmt_mmss(sec: float) -> str:
    s = max(0.0, float(sec))
    m = int(s // 60)
    rem = s - m * 60
    return f"{m:02d}:{rem:05.2f}"


def render_variation_plan_markdown(plan: dict) -> str:
    """Render a compact, readable chapter cue sheet + per-slide variation blueprint."""
    ch = plan.get("chapter", "")
    summ = plan.get("summary") or {}
    aud = plan.get("audio") or {}
    lines: list[str] = [
        f"# Variation Plan & Timed Cue Sheet: {ch}",
        "",
        f"- **Strategy:** `{plan.get('strategy', '')}`",
        f"- **Slides planned:** {summ.get('slides_planned', 0)} | "
        f"**2x2 Grids:** {summ.get('total_grids', 0)} ({summ.get('total_variation_slots', 0)} variation slots)",
        f"- **Chunks:** {summ.get('chunks_planned', 0)} | **Timed Cues:** {summ.get('total_cues', 0)}"
        + (
            f" | **Flashback Callbacks:** {summ.get('flashback_cues', 0)}"
            if summ.get("flashback_cues")
            else ""
        ),
        f"- **Audio Totals:** EN `{aud.get('chapter_total_en_s', 0):.2f}s` "
        f"({aud.get('en_wavs_probed', 0)} WAVs) | HI `{aud.get('chapter_total_hi_s', 0):.2f}s` "
        f"({aud.get('hi_wavs_probed', 0)} WAVs)",
        "",
        "## Part 1: Timed Chunk Cue Schedule (FFmpeg Timeline)",
        "",
    ]

    for c in plan.get("chunks") or []:
        lines.append(
            f"### Chunk {c['chunk']} ({c.get('kind', 'narration')}, `{c.get('emotion', 'narrative')}`) "
            f"- Slides {c.get('slides')} | EN {c.get('duration_en_s', 0):.2f}s / HI {c.get('duration_hi_s', 0):.2f}s"
        )
        lines.append("")
        lines.append("| EN Window | HI Window | Image | Slot | Move | Spoken Beat & Visual Intent |")
        lines.append("|---|---|---|---|---|---|")
        for cue in c.get("cues") or []:
            en_t = cue.get("en") or {}
            hi_t = cue.get("hi") or {}
            en_w = f"{en_t.get('start_s', 0):.2f}s-{en_t.get('end_s', 0):.2f}s ({_fmt_mmss(en_t.get('chapter_start_s', 0))})"
            hi_w = f"{hi_t.get('start_s', 0):.2f}s-{hi_t.get('end_s', 0):.2f}s"
            img_name = Path(str(cue.get("image") or "")).name
            slot_lbl = "HERO" if int(cue.get("slot") or 0) == 0 else f"var_{int(cue['slot']):02d}"
            if cue.get("is_flashback"):
                slot_lbl = f"FLASHBACK {slot_lbl}"
            beat = str(cue.get("beat_text_en") or "").replace("|", "/").replace("\n", " ")
            if len(beat) > 110:
                beat = beat[:107] + "..."
            reason = str(cue.get("reason") or "").replace("|", "/").replace("\n", " ")
            desc = f"**{reason}**" + (f" - *\"{beat}\"*" if beat else "")
            lines.append(f"| {en_w} | {hi_w} | `{img_name}` | {slot_lbl} | `{cue.get('camera_move', '')}` | {desc} |")
        lines.append("")

    lines.extend(["## Part 2: Per-Slide Contextual Variation Slots", ""])
    slides_map = plan.get("slides") or {}
    for skey in sorted(slides_map.keys(), key=lambda x: int(x)):
        s = slides_map[skey]
        lines.append(
            f"### Slide {int(skey):02d}: {s.get('title', '')} "
            f"({s.get('grid_count', 0)} grid(s), {len(s.get('slots') or [])} slots)"
        )
        if s.get("characters"):
            lines.append(f"- **Staged cast:** {', '.join(s['characters'])}")
        if s.get("location"):
            lines.append(f"- **Location:** {s['location']}")
        lines.append("")
        for sl in s.get("slots") or []:
            g_num = ((int(sl["slot"]) - 1) // 4) + 1
            det_tag = " `[detail/B-roll]`" if sl.get("is_detail_or_broll") else ""
            lines.append(
                f"- **var_{int(sl['slot']):02d}** (Grid {g_num} {sl.get('quadrant', '')} | "
                f"{sl.get('shot_scale', '')} | {sl.get('subject_focus', '')}{det_tag}): "
                f"*{sl.get('beat_anchor', '')}* - {sl.get('prompt', '')}"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_variation_plan(chapter_dir: Path, chapter: str, plan: dict) -> tuple[Path, Path]:
    """Atomically write `variation_plan_<chapter>.json` and `.md`."""
    jp = variation_plan_path(chapter_dir, chapter)
    mp = variation_plan_md_path(chapter_dir, chapter)
    _atomic_write(jp, json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    _atomic_write(mp, render_variation_plan_markdown(plan))
    return jp, mp


def resync_plan_audio(
    chapter_dir: Path,
    chapter: str,
    *,
    min_shot_s: float = DEFAULT_MIN_SHOT_S,
    snap_pauses: bool = True,
) -> tuple[dict, list[str]]:
    """Re-probe live WAV durations + pauses and re-snap an existing plan ($0)."""
    plan = load_variation_plan(chapter_dir, chapter)
    if plan is None:
        raise FileNotFoundError(f"missing {variation_plan_path(chapter_dir, chapter)}")
    chunks = list(plan.get("chunks") or [])
    if not chunks:
        raise ValueError("variation plan has no chunks")
    probed = probe_chunk_audio(chapter_dir, len(chunks))
    notes: list[str] = []

    cursor = {"en": 0.0, "hi": 0.0}
    for c in chunks:
        s_idx = int(c.get("script_index", int(c.get("chunk", 1)) - 1))
        for lang in ("en", "hi"):
            pr = probed[lang][s_idx] if 0 <= s_idx < len(probed[lang]) else None
            if pr is None:
                continue
            new_dur = float(pr["duration_s"])
            old_dur = float(c.get(f"duration_{lang}_s") or 0.0)
            if abs(new_dur - old_dur) >= 0.01:
                notes.append(f"chunk {c['chunk']} [{lang}]: {old_dur:.3f}s -> {new_dur:.3f}s")
            c[f"duration_{lang}_s"] = new_dur
            c[f"audio_{lang}_file"] = pr["file"]
            cues = c.get("cues") or []
            if cues:
                seed = [{"share": cue.get("share") or (1.0 / len(cues))} for cue in cues]
                times = _reconcile_cue_timings(
                    seed, new_dur, pauses=pr["pauses"], min_shot_s=min_shot_s, snap_pauses=snap_pauses
                )
                for cue, t in zip(cues, times):
                    t["chapter_start_s"] = round(cursor[lang] + t["start_s"], 3)
                    t["chapter_end_s"] = round(cursor[lang] + t["end_s"], 3)
                    cue[lang] = t
        c["chapter_en"] = {
            "start_s": round(cursor["en"], 3),
            "end_s": round(cursor["en"] + float(c.get("duration_en_s") or 0.0), 3),
        }
        c["chapter_hi"] = {
            "start_s": round(cursor["hi"], 3),
            "end_s": round(cursor["hi"] + float(c.get("duration_hi_s") or 0.0), 3),
        }
        cursor["en"] = c["chapter_en"]["end_s"]
        cursor["hi"] = c["chapter_hi"]["end_s"]

    aud = dict(plan.get("audio") or {})
    aud["en_wavs_probed"] = sum(1 for x in probed["en"] if x is not None)
    aud["hi_wavs_probed"] = sum(1 for x in probed["hi"] if x is not None)
    aud["chapter_total_en_s"] = cursor["en"]
    aud["chapter_total_hi_s"] = cursor["hi"]
    plan["audio"] = aud
    write_variation_plan(chapter_dir, chapter, plan)
    return plan, notes


def validate_existing_plan(chapter_dir: Path, chapter: str) -> tuple[bool, list[str]]:
    """Verify an existing `variation_plan_<chapter>.json` against AV-map & audio WAVs."""
    errs: list[str] = []
    plan = load_variation_plan(chapter_dir, chapter)
    if plan is None:
        return False, [f"missing or unreadable variation_plan_{chapter}.json"]
    slides_map = plan.get("slides") or {}
    chunks = plan.get("chunks") or []
    if not slides_map:
        errs.append("plan has no slides")
    if not chunks:
        errs.append("plan has no chunks")

    for skey, srec in slides_map.items():
        gc = int(srec.get("grid_count") or 0)
        slots = srec.get("slots") or []
        gp = srec.get("grid_prompts") or {}
        if gc not in (1, 2, 3, 4):
            errs.append(f"slide {skey}: invalid grid_count={gc}")
        if len(slots) != gc * 4:
            errs.append(f"slide {skey}: expected {gc * 4} slots, got {len(slots)}")
        for g in range(1, gc + 1):
            if not str(gp.get(str(g)) or "").strip():
                errs.append(f"slide {skey}: missing grid_prompts[{g}]")

    for c in chunks:
        cid = c.get("chunk")
        cues = c.get("cues") or []
        if not cues:
            errs.append(f"chunk {cid}: empty cues")
            continue
        for lang in ("en", "hi"):
            tot = float(c.get(f"duration_{lang}_s") or 0.0)
            if tot <= 0.0:
                continue
            prev_end = 0.0
            for idx, cue in enumerate(cues):
                lt = cue.get(lang)
                if not isinstance(lt, dict):
                    errs.append(f"chunk {cid} cue {idx}: missing {lang} timing")
                    break
                st = float(lt.get("start_s", -1))
                en = float(lt.get("end_s", -1))
                if abs(st - prev_end) > 0.02:
                    errs.append(f"chunk {cid} cue {idx} [{lang}]: gap/overlap start={st} vs prev_end={prev_end}")
                if en <= st:
                    errs.append(f"chunk {cid} cue {idx} [{lang}]: non-positive duration {st}..{en}")
                prev_end = en
            if abs(prev_end - tot) > 0.05:
                errs.append(f"chunk {cid} [{lang}]: cues end at {prev_end:.3f}s vs chunk duration {tot:.3f}s")

    return (len(errs) == 0), errs


def export_variations_json_map(plan: dict) -> dict[str, dict[str, str]]:
    """Export `{slide_num: {grid_index: grid_prompt}}` compatible with `--variations-json`."""
    out: dict[str, dict[str, str]] = {}
    for skey, srec in (plan.get("slides") or {}).items():
        gp = srec.get("grid_prompts") or {}
        if gp:
            out[str(skey)] = {str(gk): str(gv) for gk, gv in gp.items() if str(gv).strip()}
    return out


def inject_flashbacks_into_plan(
    chapter_dir: Path,
    chapter: str,
    *,
    max_callbacks: int = DEFAULT_MAX_FLASHBACKS_PER_CHUNK,
    min_shot_s: float = DEFAULT_MIN_SHOT_S,
    snap_pauses: bool = True,
) -> tuple[dict, int]:
    """Intercut 1-2 `$0` narration-slide flashbacks into discussion chunks of an existing plan.

    Only touches discussion chunks that currently have 0 flashback cues and are >= 25s.
    Re-reconciles EN and HI cue timings against live WAV pauses and writes JSON + MD.
    """
    plan = load_variation_plan(chapter_dir, chapter)
    if plan is None:
        raise FileNotFoundError(f"missing {variation_plan_path(chapter_dir, chapter)}")
    av_p = chapter_dir / f"av_mapping_{chapter}.json"
    sc_p = chapter_dir / f"script_{chapter}.json"
    if not av_p.is_file() or not sc_p.is_file():
        raise FileNotFoundError(f"requires {av_p.name} and {sc_p.name}")

    av_data = json.loads(av_p.read_text(encoding="utf-8"))
    script_data = json.loads(sc_p.read_text(encoding="utf-8"))
    slide_meta = load_slide_metadata(chapter_dir, chapter)
    fb_catalog = build_flashback_catalog(av_data, slide_meta, chapter_dir)
    if not fb_catalog:
        return plan, 0

    chunks = list(plan.get("chunks") or [])
    probed = probe_chunk_audio(chapter_dir, len(chunks))
    used_fb: set[int] = set()
    for c in chunks:
        for cue in c.get("cues") or []:
            if cue.get("is_flashback") and cue.get("slide") is not None:
                used_fb.add(int(cue["slide"]))

    added = 0
    cursor = {"en": 0.0, "hi": 0.0}
    for c in chunks:
        s_idx = int(c.get("script_index", int(c.get("chunk", 1)) - 1))
        en_dur = float(c.get("duration_en_s") or 0.0)
        hi_dur = float(c.get("duration_hi_s") or en_dur)
        cues = list(c.get("cues") or [])
        already_has_fb = any(bool(q.get("is_flashback")) for q in cues)

        if (
            str(c.get("kind") or "").lower() == "discussion"
            and not already_has_fb
            and en_dur >= DEFAULT_FLASHBACK_MIN_CHUNK_S
            and len(cues) >= 3
        ):
            seg = script_data[s_idx] if 0 <= s_idx < len(script_data) else {}
            clean_en = strip_emotion_tags(str(seg.get("text_en") or "")).strip()
            en_pr = probed["en"][s_idx] if 0 <= s_idx < len(probed["en"]) else None
            hi_pr = probed["hi"][s_idx] if 0 <= s_idx < len(probed["hi"]) else None
            en_pauses = list(en_pr["pauses"]) if en_pr else []
            hi_pauses = list(hi_pr["pauses"]) if hi_pr else []
            beats_en = build_acoustic_beats(clean_en, en_dur, en_pauses)
            cm = {
                "kind": "discussion",
                "duration_en_s": en_dur,
                "acoustic_beats_en": beats_en,
            }
            callbacks = pick_discussion_flashbacks(
                cm, fb_catalog, used_slides=used_fb, max_callbacks=max_callbacks
            )
            if callbacks:
                n_beats = max(1, len(beats_en))
                n_cues = len(cues)
                replaced: set[int] = set()
                raw_cues = [
                    {
                        "slide": q["slide"],
                        "slot": q["slot"],
                        "image": q["image"],
                        "duration_s": float((q.get("en") or {}).get("duration_s") or (en_dur / n_cues)),
                        "beat_text_en": q.get("beat_text_en", ""),
                        "reason": q.get("reason", ""),
                        "camera_move": q.get("camera_move", "hold"),
                        "is_flashback": bool(q.get("is_flashback")),
                    }
                    for q in cues
                ]
                for cb in callbacks:
                    pos = int(round(cb["beat_idx"] * (n_cues - 1) / float(max(1, n_beats - 1))))
                    pos = max(1, min(n_cues - 2, pos))
                    if any(abs(pos - rp) <= 1 for rp in replaced):
                        cands = [
                            p for p in range(1, n_cues - 1)
                            if all(abs(p - rp) > 1 for rp in replaced)
                        ]
                        if not cands:
                            continue
                        pos = min(cands, key=lambda p: abs(p - pos))
                    replaced.add(pos)
                    raw_cues[pos] = {
                        "slide": cb["slide"],
                        "slot": cb["slot"],
                        "image": slide_image_for_slot(cb["slide"], cb["slot"]),
                        "duration_s": cb["duration_s"],
                        "beat_text_en": cb["beat_text"],
                        "reason": f"Flashback callback: {cb['title']}",
                        "camera_move": "push_in" if cb["slot"] == 0 else "pan_right",
                        "is_flashback": True,
                    }
                    added += 1

                en_times = _reconcile_cue_timings(
                    raw_cues, en_dur, pauses=en_pauses, min_shot_s=min_shot_s, snap_pauses=snap_pauses
                )
                shares = [
                    round(t["duration_s"] / en_dur, 6) if en_dur > 0 else 1.0 / len(raw_cues)
                    for t in en_times
                ]
                hi_times = _reconcile_cue_timings(
                    [{"share": sh} for sh in shares],
                    hi_dur,
                    pauses=hi_pauses,
                    min_shot_s=min_shot_s,
                    snap_pauses=snap_pauses,
                )
                rebuilt: list[dict] = []
                for rq, et, ht, sh in zip(raw_cues, en_times, hi_times, shares):
                    obj = {
                        "slide": rq["slide"],
                        "slot": rq["slot"],
                        "image": rq["image"],
                        "beat_text_en": rq["beat_text_en"],
                        "reason": rq["reason"],
                        "camera_move": rq["camera_move"],
                        "share": round(sh, 5),
                        "en": et,
                        "hi": ht,
                    }
                    if rq.get("is_flashback"):
                        obj["is_flashback"] = True
                    rebuilt.append(obj)
                c["cues"] = rebuilt

        c["chapter_en"] = {"start_s": round(cursor["en"], 3), "end_s": round(cursor["en"] + en_dur, 3)}
        c["chapter_hi"] = {"start_s": round(cursor["hi"], 3), "end_s": round(cursor["hi"] + hi_dur, 3)}
        for cue in c.get("cues") or []:
            for lang in ("en", "hi"):
                lt = cue.get(lang)
                if isinstance(lt, dict):
                    lt["chapter_start_s"] = round(cursor[lang] + float(lt["start_s"]), 3)
                    lt["chapter_end_s"] = round(cursor[lang] + float(lt["end_s"]), 3)
        cursor["en"] = c["chapter_en"]["end_s"]
        cursor["hi"] = c["chapter_hi"]["end_s"]

    summ = dict(plan.get("summary") or {})
    summ["total_cues"] = sum(len(c.get("cues") or []) for c in chunks)
    summ["flashback_cues"] = sum(
        1 for c in chunks for cue in (c.get("cues") or []) if cue.get("is_flashback")
    )
    plan["summary"] = summ
    write_variation_plan(chapter_dir, chapter, plan)
    return plan, added


# --- Pause-snapped SRT subtitle export ($0) -----------------------------------

def format_srt_timestamp(seconds: float) -> str:
    """Format seconds into SubRip `HH:MM:SS,mmm`."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    sec = total_s % 60
    total_m = total_s // 60
    mins = total_m % 60
    hrs = total_m // 60
    return f"{hrs:02d}:{mins:02d}:{sec:02d},{ms:03d}"


def _wrap_caption_two_lines(text: str, max_line_chars: int = DEFAULT_SRT_MAX_LINE_CHARS) -> str:
    """Wrap one caption block cleanly into 1 or 2 balanced lines."""
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean or len(clean) <= max_line_chars:
        return clean
    words = clean.split(" ")
    if len(words) <= 1:
        return clean
    best_split = -1
    best_diff = 10**9
    for k in range(1, len(words)):
        left = " ".join(words[:k])
        right = " ".join(words[k:])
        if len(left) <= max_line_chars and len(right) <= max_line_chars:
            diff = abs(len(left) - len(right))
            if diff < best_diff:
                best_diff = diff
                best_split = k
    if best_split > 0:
        return " ".join(words[:best_split]) + "\n" + " ".join(words[best_split:])
    # Fallback: closest split to midpoint.
    mid = len(clean) / 2.0
    acc = 0
    pick = 1
    best_gap = 10**9
    for k, w in enumerate(words[:-1], 1):
        acc += len(w) + (1 if k > 1 else 0)
        gap = abs(acc - mid)
        if gap < best_gap:
            best_gap = gap
            pick = k
    return " ".join(words[:pick]) + "\n" + " ".join(words[pick:])


def _split_caption_units(text: str, max_cue_chars: int) -> list[str]:
    """Split a long spoken beat into readable subtitle pieces `<= max_cue_chars`."""
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean:
        return []
    if len(clean) <= max_cue_chars:
        return [clean]
    # Prefer clause splits first.
    clauses = [c.strip() for c in re.split(r"(?<=[,;:\u2014])\s+", clean) if c.strip()]
    pieces: list[str] = []
    if len(clauses) > 1:
        buf = ""
        for cl in clauses:
            if not buf:
                buf = cl
            elif len(buf) + 1 + len(cl) <= max_cue_chars:
                buf = f"{buf} {cl}"
            else:
                pieces.append(buf)
                buf = cl
        if buf:
            pieces.append(buf)
    else:
        pieces = [clean]

    # Subdivide any remaining piece longer than max_cue_chars on balanced word boundaries.
    out: list[str] = []
    for piece in pieces:
        if len(piece) <= max_cue_chars:
            out.append(piece)
            continue
        words = piece.split(" ")
        n_parts = max(2, math.ceil(len(piece) / float(max_cue_chars)))
        target = len(piece) / float(n_parts)
        cur_words: list[str] = []
        cur_len = 0
        for idx, w in enumerate(words):
            rem_parts = n_parts - len(out) - 1
            next_len = cur_len + len(w) + (1 if cur_words else 0)
            if cur_words and next_len > max_cue_chars:
                out.append(" ".join(cur_words))
                cur_words = [w]
                cur_len = len(w)
            elif (
                cur_words
                and rem_parts > 0
                and cur_len >= target * 0.85
                and (len(words) - idx) >= rem_parts
            ):
                out.append(" ".join(cur_words))
                cur_words = [w]
                cur_len = len(w)
            else:
                cur_words.append(w)
                cur_len = next_len
        if cur_words:
            out.append(" ".join(cur_words))
    return out


def build_subtitles_for_lang(
    chapter_dir: Path,
    chapter: str,
    lang: str,
    *,
    max_line_chars: int = DEFAULT_SRT_MAX_LINE_CHARS,
    max_lines: int = DEFAULT_SRT_MAX_LINES,
) -> tuple[str, dict]:
    """Generate SubRip (`.srt`) captions from pause-snapped acoustic beats for one language."""
    sc_p = chapter_dir / f"script_{chapter}.json"
    if not sc_p.is_file():
        return "", {"lang": lang, "cues": 0, "skipped": "missing_script"}
    try:
        script_data = json.loads(sc_p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return "", {"lang": lang, "cues": 0, "skipped": "unreadable_script"}
    if not isinstance(script_data, list) or not script_data:
        return "", {"lang": lang, "cues": 0, "skipped": "empty_script"}

    probed = probe_chunk_audio(chapter_dir, len(script_data))[lang]
    wavs_probed = sum(1 for x in probed if x is not None)

    # Optional fallback to audio_manifest durations when WAVs are absent.
    manifest_durs: dict[int, float] = {}
    if wavs_probed == 0:
        am_p = chapter_dir / f"audio_manifest_{chapter}.json"
        if am_p.is_file():
            try:
                am = json.loads(am_p.read_text(encoding="utf-8"))
                am_chunks = am.get("chunks") or []
                if len(am_chunks) == len(script_data):
                    for idx, ch_row in enumerate(am_chunks):
                        slot = ch_row.get(lang) if isinstance(ch_row, dict) else None
                        if isinstance(slot, dict) and isinstance(slot.get("duration_s"), (int, float)) and slot["duration_s"] > 0:
                            manifest_durs[idx] = float(slot["duration_s"])
            except (json.JSONDecodeError, OSError, TypeError):
                manifest_durs = {}

    if wavs_probed == 0 and len(manifest_durs) != len(script_data):
        return "", {"lang": lang, "cues": 0, "skipped": "no_audio"}

    max_cue_chars = max(24, int(max_line_chars) * max(1, int(max_lines)))
    text_key = "text_en" if lang == "en" else "text"
    blocks: list[str] = []
    cue_num = 0
    cursor_s = 0.0
    prev_end_ms = 0
    pauses_snapped = 0

    for idx, seg in enumerate(script_data):
        pr = probed[idx] if idx < len(probed) else None
        dur_s = float(pr["duration_s"]) if pr is not None else float(manifest_durs.get(idx, 0.0))
        if dur_s <= 0.0:
            continue
        pauses = list(pr["pauses"]) if pr is not None else []
        raw_txt = str((seg or {}).get(text_key) or "").strip()
        clean_txt = re.sub(r"\s+", " ", strip_emotion_tags(raw_txt)).strip()
        chunk_end_ms = int(round((cursor_s + dur_s) * 1000.0))
        if not clean_txt:
            cursor_s = round(cursor_s + dur_s, 3)
            continue

        beats = build_acoustic_beats(clean_txt, dur_s, pauses)
        for beat in beats:
            if beat.get("snapped_pause_s") is not None:
                pauses_snapped += 1
            b_start = float(beat["start_s"])
            b_end = float(beat["end_s"])
            sub_units = _split_caption_units(str(beat["text"]), max_cue_chars)
            if not sub_units:
                continue
            if len(sub_units) == 1:
                spans = [(b_start, b_end, sub_units[0])]
            else:
                tot_c = sum(max(1, len(u)) for u in sub_units)
                spans = []
                sub_cur = b_start
                acc_c = 0
                for ui, u in enumerate(sub_units):
                    if ui == len(sub_units) - 1:
                        u_end = b_end
                    else:
                        acc_c += max(1, len(u))
                        est_t = b_start + (b_end - b_start) * (acc_c / float(tot_c))
                        lo = sub_cur + 0.7
                        hi = b_end - (len(sub_units) - 1 - ui) * 0.7
                        if hi > lo:
                            p_hit = _best_pause_near(est_t, pauses, window_s=0.6, lo_s=lo, hi_s=hi)
                            if p_hit is not None:
                                u_end = float(p_hit["mid_s"])
                                pauses_snapped += 1
                            else:
                                u_end = min(max(est_t, lo), hi)
                        else:
                            u_end = min(max(est_t, sub_cur + 0.25), b_end - 0.1)
                    spans.append((sub_cur, u_end, u))
                    sub_cur = u_end

            for s_rel, e_rel, u_txt in spans:
                st_ms = max(prev_end_ms, int(round((cursor_s + s_rel) * 1000.0)))
                en_ms = min(chunk_end_ms, int(round((cursor_s + e_rel) * 1000.0)))
                if en_ms <= st_ms:
                    en_ms = min(chunk_end_ms, st_ms + 250)
                if en_ms <= st_ms:
                    continue
                cue_num += 1
                wrapped = _wrap_caption_two_lines(u_txt, max_line_chars=max_line_chars)
                blocks.append(
                    f"{cue_num}\n"
                    f"{format_srt_timestamp(st_ms / 1000.0)} --> {format_srt_timestamp(en_ms / 1000.0)}\n"
                    f"{wrapped}\n"
                )
                prev_end_ms = en_ms

        cursor_s = round(cursor_s + dur_s, 3)

    srt_text = "\n".join(blocks)
    return srt_text, {
        "lang": lang,
        "cues": cue_num,
        "duration_s": round(cursor_s, 3),
        "wavs_probed": wavs_probed,
        "pauses_snapped": pauses_snapped,
    }


def build_chunk_subtitle_cues(
    clean_txt: str,
    dur_s: float,
    pauses: list[dict],
    *,
    max_line_chars: int = DEFAULT_SRT_MAX_LINE_CHARS,
    max_lines: int = DEFAULT_SRT_MAX_LINES,
    offset_s: float = 0.0,
    prev_end_ms: int = 0,
    start_cue_num: int = 1,
) -> tuple[list[dict], int, int]:
    """Build pause-snapped subtitle cue dicts for a single chunk.

    Returns `(cues, pauses_snapped, next_prev_end_ms)`.
    Each cue carries `index`, `start_s`, `end_s`, `start_ms`, `end_ms`, `text`.
    """
    clean = re.sub(r"\s+", " ", (clean_txt or "")).strip()
    if not clean or dur_s <= 0.0:
        return [], 0, prev_end_ms

    max_cue_chars = max(20, int(max_line_chars) * max(1, int(max_lines)))
    chunk_end_ms = int(round((offset_s + dur_s) * 1000.0))
    beats = build_acoustic_beats(clean, dur_s, pauses)
    cues: list[dict] = []
    cue_num = start_cue_num - 1
    pauses_snapped = 0

    for beat in beats:
        if beat.get("snapped_pause_s") is not None:
            pauses_snapped += 1
        b_start = float(beat["start_s"])
        b_end = float(beat["end_s"])
        sub_units = _split_caption_units(str(beat["text"]), max_cue_chars)
        if not sub_units:
            continue
        if len(sub_units) == 1:
            spans = [(b_start, b_end, sub_units[0])]
        else:
            tot_c = sum(max(1, len(u)) for u in sub_units)
            spans = []
            sub_cur = b_start
            acc_c = 0
            for ui, u in enumerate(sub_units):
                if ui == len(sub_units) - 1:
                    u_end = b_end
                else:
                    acc_c += max(1, len(u))
                    est_t = b_start + (b_end - b_start) * (acc_c / float(tot_c))
                    lo = sub_cur + 0.7
                    hi = b_end - (len(sub_units) - 1 - ui) * 0.7
                    if hi > lo:
                        p_hit = _best_pause_near(est_t, pauses, window_s=0.6, lo_s=lo, hi_s=hi)
                        if p_hit is not None:
                            u_end = float(p_hit["mid_s"])
                            pauses_snapped += 1
                        else:
                            u_end = min(max(est_t, lo), hi)
                    else:
                        u_end = min(max(est_t, sub_cur + 0.25), b_end - 0.1)
                spans.append((sub_cur, u_end, u))
                sub_cur = u_end

        for s_rel, e_rel, u_txt in spans:
            st_ms = max(prev_end_ms, int(round((offset_s + s_rel) * 1000.0)))
            en_ms = min(chunk_end_ms, int(round((offset_s + e_rel) * 1000.0)))
            if en_ms <= st_ms:
                en_ms = min(chunk_end_ms, st_ms + 250)
            if en_ms <= st_ms:
                continue
            cue_num += 1
            wrapped = _wrap_caption_two_lines(u_txt, max_line_chars=max_line_chars)
            cues.append({
                "index": cue_num,
                "start_ms": st_ms,
                "end_ms": en_ms,
                "start_s": round(st_ms / 1000.0, 3),
                "end_s": round(en_ms / 1000.0, 3),
                "text": wrapped,
            })
            prev_end_ms = en_ms

    return cues, pauses_snapped, prev_end_ms


def format_srt_from_cues(cues: list[dict]) -> str:
    """Format cue dicts into SubRip `.srt` content."""
    blocks = [
        f"{c['index']}\n"
        f"{format_srt_timestamp(c['start_ms'] / 1000.0)} --> "
        f"{format_srt_timestamp(c['end_ms'] / 1000.0)}\n"
        f"{c['text']}\n"
        for c in cues
    ]
    return "\n".join(blocks)


def build_subtitles_for_chunk(
    chapter_dir: Path,
    chapter: str,
    lang: str,
    script_index: int,
    *,
    max_line_chars: int = 30,
    max_lines: int = DEFAULT_SRT_MAX_LINES,
) -> tuple[str, list[dict], dict]:
    """Generate 0-based pause-snapped `.srt` + structured cues for one chunk (e.g. a Short)."""
    sc_p = chapter_dir / f"script_{chapter}.json"
    if not sc_p.is_file():
        return "", [], {"lang": lang, "cues": 0, "skipped": "missing_script"}
    try:
        script_data = json.loads(sc_p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return "", [], {"lang": lang, "cues": 0, "skipped": "unreadable_script"}
    if not isinstance(script_data, list) or not (0 <= script_index < len(script_data)):
        return "", [], {"lang": lang, "cues": 0, "skipped": "bad_script_index"}

    probed = probe_chunk_audio(chapter_dir, len(script_data))[lang]
    pr = probed[script_index] if script_index < len(probed) else None
    dur_s = float(pr["duration_s"]) if pr is not None else 0.0
    pauses = list(pr["pauses"]) if pr is not None else []
    if dur_s <= 0.0:
        am_p = chapter_dir / f"audio_manifest_{chapter}.json"
        if am_p.is_file():
            try:
                am = json.loads(am_p.read_text(encoding="utf-8"))
                am_chunks = am.get("chunks") or []
                if 0 <= script_index < len(am_chunks):
                    slot = am_chunks[script_index].get(lang)
                    if isinstance(slot, dict) and isinstance(slot.get("duration_s"), (int, float)):
                        dur_s = float(slot["duration_s"])
            except (json.JSONDecodeError, OSError, TypeError):
                dur_s = 0.0
    if dur_s <= 0.0:
        return "", [], {"lang": lang, "cues": 0, "skipped": "no_audio"}

    text_key = "text_en" if lang == "en" else "text"
    seg = script_data[script_index] or {}
    clean_txt = re.sub(r"\s+", " ", strip_emotion_tags(str(seg.get(text_key) or ""))).strip()
    cues, pauses_snapped, _ = build_chunk_subtitle_cues(
        clean_txt,
        dur_s,
        pauses,
        max_line_chars=max_line_chars,
        max_lines=max_lines,
        offset_s=0.0,
        prev_end_ms=0,
        start_cue_num=1,
    )
    srt_text = format_srt_from_cues(cues)
    return srt_text, cues, {
        "lang": lang,
        "script_index": script_index,
        "cues": len(cues),
        "duration_s": round(dur_s, 3),
        "wav_probed": pr is not None,
        "pauses_snapped": pauses_snapped,
    }


def short_subtitle_path(chapter_dir: Path, chapter: str, disc_index: int, lang: str) -> Path:
    return chapter_dir / "shorts" / f"short_{chapter}_disc_{disc_index:02d}_{lang}.srt"


def export_short_subtitle(
    chapter_dir: Path,
    chapter: str,
    lang: str,
    script_index: int,
    disc_index: int,
    *,
    max_line_chars: int = 30,
    max_lines: int = DEFAULT_SRT_MAX_LINES,
) -> tuple[Path | None, list[dict], dict]:
    """Write `shorts/short_<chapter>_disc_<NN>_<lang>.srt` for one discussion Short."""
    srt_text, cues, stats = build_subtitles_for_chunk(
        chapter_dir,
        chapter,
        lang,
        script_index,
        max_line_chars=max_line_chars,
        max_lines=max_lines,
    )
    if srt_text and cues:
        out_p = short_subtitle_path(chapter_dir, chapter, disc_index, lang)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(out_p, srt_text)
        return out_p, cues, {**stats, "file": f"shorts/{out_p.name}", "path": str(out_p)}
    return None, cues, stats


def export_chapter_subtitles(
    chapter_dir: Path,
    chapter: str,
    *,
    langs: tuple[str, ...] = ("en", "hi"),
    max_line_chars: int = DEFAULT_SRT_MAX_LINE_CHARS,
    max_lines: int = DEFAULT_SRT_MAX_LINES,
) -> dict[str, dict]:
    """Write `subtitles_<chapter>_<lang>.srt` for every language with audio."""
    out: dict[str, dict] = {}
    for lang in langs:
        srt_text, stats = build_subtitles_for_lang(
            chapter_dir,
            chapter,
            lang,
            max_line_chars=max_line_chars,
            max_lines=max_lines,
        )
        if srt_text and stats.get("cues", 0) > 0:
            p = subtitles_path(chapter_dir, chapter, lang)
            _atomic_write(p, srt_text)
            out[lang] = {**stats, "file": p.name, "path": str(p)}
        else:
            out[lang] = stats
    return out


# --- CLI entrypoint -----------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="MythologyMuse audio-contextual variation plan stage"
    )
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    ap.add_argument("--chapter", required=True)
    ap.add_argument("--dry-run", action="store_true",
                    help="build deterministic audio-aligned fallback plan ($0, no LLM)")
    ap.add_argument("--validate", action="store_true",
                    help="validate existing variation_plan_<chapter>.json")
    ap.add_argument("--resync-audio", action="store_true",
                    help="re-probe WAV durations/pauses and re-snap existing plan ($0)")
    ap.add_argument("--inject-flashbacks", action="store_true",
                    help="intercut 1-2 $0 narration-slide flashbacks into discussion chunks of an existing plan")
    ap.add_argument("--export-srt", action="store_true",
                    help="export pause-snapped subtitles_<chapter>_<lang>.srt files ($0)")
    ap.add_argument("--lang", choices=("en", "hi", "both"), default="both",
                    help="language(s) for --export-srt (default: both)")
    ap.add_argument("--export-variations-json", default="",
                    help="write --variations-json compatible file from existing plan")
    ap.add_argument("--fixed-grids", type=int, default=0,
                    help="force fixed grid count (1 or 2) per slide instead of adaptive")
    ap.add_argument("--min-shot-s", type=float, default=DEFAULT_MIN_SHOT_S)
    ap.add_argument("--no-pause-snap", action="store_true",
                    help="disable WAV silence-pause cut snapping")
    args = ap.parse_args(argv)

    try:
        myth_root = resolve_mythology_root(args.mythology)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2
    chapter_dir = assert_inside(myth_root, Path("outputs") / args.chapter)
    if not chapter_dir.is_dir():
        print(f"! variation-plan: missing chapter dir {chapter_dir}", file=sys.stderr)
        return 2

    if args.validate:
        ok, errs = validate_existing_plan(chapter_dir, args.chapter)
        print(json.dumps({"chapter": args.chapter, "valid": ok, "errors": errs}, indent=2))
        return 0 if ok else 1

    if args.export_srt:
        srt_langs = ("en", "hi") if args.lang == "both" else (args.lang,)
        srt_res = export_chapter_subtitles(chapter_dir, args.chapter, langs=srt_langs)
        wrote_any = any(int(v.get("cues") or 0) > 0 for v in srt_res.values())
        print(json.dumps({"chapter": args.chapter, "subtitles": srt_res}, indent=2))
        return 0 if wrote_any else 2

    if args.inject_flashbacks:
        try:
            plan, added = inject_flashbacks_into_plan(
                chapter_dir, args.chapter,
                min_shot_s=args.min_shot_s,
                snap_pauses=not args.no_pause_snap,
            )
        except (FileNotFoundError, ValueError) as e:
            print(f"! variation-plan: {e}", file=sys.stderr)
            return 2
        print(json.dumps({
            "chapter": args.chapter,
            "flashbacks_added": added,
            "summary": plan.get("summary"),
        }, indent=2))
        return 0

    if args.resync_audio:
        try:
            plan, notes = resync_plan_audio(
                chapter_dir, args.chapter,
                min_shot_s=args.min_shot_s,
                snap_pauses=not args.no_pause_snap,
            )
        except (FileNotFoundError, ValueError) as e:
            print(f"! variation-plan: {e}", file=sys.stderr)
            return 2
        srt_res = export_chapter_subtitles(chapter_dir, args.chapter)
        print(json.dumps({
            "chapter": args.chapter,
            "resynced": True,
            "changes": notes,
            "audio": plan.get("audio"),
            "subtitles": srt_res,
        }, indent=2))
        return 0

    if args.export_variations_json:
        plan = load_variation_plan(chapter_dir, args.chapter)
        if plan is None:
            print(f"! variation-plan: no plan found in {chapter_dir}", file=sys.stderr)
            return 2
        exported = export_variations_json_map(plan)
        out_p = Path(args.export_variations_json)
        _atomic_write(out_p, json.dumps(exported, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"exported_slides": len(exported), "path": str(out_p)}))
        return 0

    if not args.dry_run:
        print(
            "Use Antigravity `run_workflow` with tools/agy_chapter_workflow.py "
            "and `stages: \"variation_plan\"` for $0 LLM planning, or pass `--dry-run` "
            "for the deterministic audio-aligned fallback.",
            file=sys.stderr,
        )
        return 2

    av_p = chapter_dir / f"av_mapping_{args.chapter}.json"
    sc_p = chapter_dir / f"script_{args.chapter}.json"
    if not av_p.is_file() or not sc_p.is_file():
        print(f"! variation-plan: requires {av_p.name} and {sc_p.name}", file=sys.stderr)
        return 2

    av_data = json.loads(av_p.read_text(encoding="utf-8"))
    script_data = json.loads(sc_p.read_text(encoding="utf-8"))
    slide_meta = load_slide_metadata(chapter_dir, args.chapter)
    adaptive = args.fixed_grids <= 0
    max_g = args.fixed_grids if args.fixed_grids > 0 else DEFAULT_MAX_GRIDS

    groups, audio_info = build_planning_groups(
        av_data, script_data, slide_meta, chapter_dir,
        adaptive_grids=adaptive,
        max_grids=max_g,
        require_audio=False,
    )
    used_fb: set[int] = set()
    results = [
        build_fallback_group(
            g,
            min_shot_s=args.min_shot_s,
            snap_pauses=not args.no_pause_snap,
            used_flashback_slides=used_fb,
        )
        for g in groups
    ]
    plan = assemble_chapter_plan(
        args.chapter, "deterministic-audio-fallback-v1", results, audio_info
    )
    jp, mp = write_variation_plan(chapter_dir, args.chapter, plan)
    srt_res = export_chapter_subtitles(chapter_dir, args.chapter)
    print(json.dumps({
        "chapter": args.chapter,
        "dry_run": True,
        "json": str(jp),
        "markdown": str(mp),
        "summary": plan["summary"],
        "audio": plan["audio"],
        "subtitles": srt_res,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
