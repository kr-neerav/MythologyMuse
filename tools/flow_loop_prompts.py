#!/usr/bin/env python3
"""MythologyMuse - Google Flow seamless-loop prompt generator CLI.

Inspects every unique finalized slide image (`studio_images/slide_XX_final.jpg`)
in one or more chapters, sends each image + timing/mood context to Gemini
vision (`gemini-2.5-flash` by default, stdlib urllib only), and writes three
synchronized files into each chapter's output directory:

    flow_loop_prompts_<chapter>.md     Copy-paste Markdown guide + overview table
    flow_loop_prompts_<chapter>.json   Structured per-slide records (enables resume)
    flow_loop_sheet_<chapter>.html     1-click Copy browser sheet with thumbnails

Usage:
    python3 tools/flow_loop_prompts.py --list
    python3 tools/flow_loop_prompts.py --chapter 1
    python3 tools/flow_loop_prompts.py --chapter 1-3
    python3 tools/flow_loop_prompts.py --chapter Book_1_Bala_Kanda_Chapter_1
    python3 tools/flow_loop_prompts.py --chapter 1 --slides 2,8 --redo
    python3 tools/flow_loop_prompts.py --chapter 1 --dry-run
    python3 tools/flow_loop_prompts.py --chapter 0 --render-only

Key config: reads `GEMINI_VISION_API_KEY`, `GEMINI_IMAGE_API_KEY`,
`GEMINI_API_KEY`, or `GEMINI_TTS_API_KEY` from the environment or repo `.env`.

Exit codes:
    0  success
    1  API failure or validation failure
    2  bad invocation / missing inputs
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
PROMPT_FILE = PROJECT_ROOT / "prompts" / "flow_loop_director.md"

CLIP_S_DEFAULT = 8
ULTRA_CALM_THRESHOLD_S = 45.0
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_VISION_MODEL = "gemini-2.5-flash"
MAX_RETRIES = 3
DEFAULT_DELAY_S = 0.5
TAG_RE = re.compile(r"<([a-zA-Z_-]+)>")


# --- Environment & chapter discovery -----------------------------------------

def load_dotenv(env_path: Path | None = None) -> dict[str, str]:
    p = env_path or (PROJECT_ROOT / ".env")
    out: dict[str, str] = {}
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip("'\"")
    except OSError:
        pass
    return out


def resolve_gemini_key(dotenv: dict[str, str] | None = None) -> str:
    env_map = dotenv if dotenv is not None else load_dotenv()
    for name in (
        "GEMINI_VISION_API_KEY",
        "GEMINI_IMAGE_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_TTS_API_KEY",
    ):
        val = os.getenv(name, "").strip() or env_map.get(name, "").strip()
        if val:
            return val
    return ""


def resolve_vision_model(explicit: str = "",
                         dotenv: dict[str, str] | None = None) -> str:
    if explicit.strip():
        return explicit.strip()
    env_map = dotenv if dotenv is not None else load_dotenv()
    return (
        os.getenv("GEMINI_VISION_MODEL", "").strip()
        or env_map.get("GEMINI_VISION_MODEL", "").strip()
        or DEFAULT_VISION_MODEL
    )


def discover_all_chapters(mythology: str = "",
                          repo_root: Path | None = None) -> list[Path]:
    root = (repo_root or PROJECT_ROOT).resolve()
    if mythology:
        m = Path(mythology)
        if not m.is_absolute():
            m = root / m
        out_dir = (m / "outputs").resolve()
        if not out_dir.is_dir():
            return []
        candidates = [d for d in out_dir.iterdir() if d.is_dir()]
    else:
        candidates = [
            d
            for d in (root / "mythologies").glob("*/outputs/*")
            if d.is_dir()
        ]
    valid = [
        d.resolve()
        for d in candidates
        if (d / f"av_mapping_{d.name}.json").is_file()
    ]
    return sorted(valid, key=_chapter_sort_key)


def _chapter_sort_key(chapter_dir: Path) -> tuple[str, int, int, str]:
    name = chapter_dir.name
    myth = chapter_dir.parent.parent.name
    m_book = re.search(r"Book_(\d+)", name)
    m_ch = re.search(r"Chapter_(\d+)$", name)
    book_n = int(m_book.group(1)) if m_book else 999
    ch_n = int(m_ch.group(1)) if m_ch else (0 if "Introduction" in name else 999)
    return (myth, book_n, ch_n, name)


def _match_chapter_token(token: str, chapters: list[Path]) -> list[Path]:
    tok = token.strip()
    if not tok:
        return []
    if tok.lower() == "all":
        return list(chapters)

    # Numeric range like "1-3" or "0-2"
    m_range = re.fullmatch(r"(\d+)\s*-\s*(\d+)", tok)
    if m_range:
        lo, hi = int(m_range.group(1)), int(m_range.group(2))
        if lo > hi:
            lo, hi = hi, lo
        resolved: list[Path] = []
        for num in range(lo, hi + 1):
            resolved.extend(_match_chapter_token(str(num), chapters))
        return resolved

    # Single chapter number like "0" or "7"
    if tok.isdigit():
        num = int(tok)
        if num == 0:
            hits = [
                d for d in chapters
                if d.name == "Book_0_Introduction"
                or d.name.startswith("Book_0_")
                or re.search(r"_Chapter_0$", d.name)
            ]
        else:
            hits = [
                d for d in chapters
                if re.search(rf"_Chapter_{num}$", d.name)
            ]
        if not hits:
            raise ValueError(f"no chapter matching number {num!r}")
        if len(hits) > 1:
            names = ", ".join(f"{d.parent.parent.name}/{d.name}" for d in hits)
            raise ValueError(
                f"chapter number {num!r} is ambiguous ({names}); "
                f"pass full chapter ID or --mythology"
            )
        return hits

    # Exact chapter ID match (or substring if unique)
    exact = [d for d in chapters if d.name == tok]
    if len(exact) == 1:
        return exact
    if len(exact) > 1:
        names = ", ".join(f"{d.parent.parent.name}/{d.name}" for d in exact)
        raise ValueError(
            f"chapter {tok!r} exists in multiple mythologies ({names}); "
            f"pass --mythology"
        )
    sub = [d for d in chapters if tok.lower() in d.name.lower()]
    if len(sub) == 1:
        return sub
    if len(sub) > 1:
        names = ", ".join(d.name for d in sub)
        raise ValueError(f"chapter filter {tok!r} matched multiple: {names}")
    raise ValueError(f"chapter not found: {tok!r}")


def resolve_chapters(spec: str, mythology: str = "",
                     repo_root: Path | None = None) -> list[Path]:
    chapters = discover_all_chapters(mythology=mythology, repo_root=repo_root)
    if not chapters:
        raise ValueError("no chapters with av_mapping_*.json found")
    picked: list[Path] = []
    seen: set[Path] = set()
    for part in spec.split(","):
        for d in _match_chapter_token(part, chapters):
            if d not in seen:
                seen.add(d)
                picked.append(d)
    return picked


def parse_slide_filter(spec: str) -> set[int]:
    if not spec or not spec.strip():
        return set()
    picked: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s.strip()), int(hi_s.strip())
            if lo > hi:
                lo, hi = hi, lo
            picked.update(range(lo, hi + 1))
        else:
            picked.add(int(part))
    return picked


# --- Chapter slide inspection ------------------------------------------------

def probe_image_size(path: Path) -> list[int] | None:
    if not path.is_file():
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            return [int(im.size[0]), int(im.size[1])]
    except OSError:
        return None


def strip_tags(text: str) -> str:
    return TAG_RE.sub("", text or "").strip()


def extract_emotions(text: str) -> list[str]:
    found: list[str] = []
    for m in TAG_RE.finditer(text or ""):
        tag = m.group(1).lower()
        if tag not in found:
            found.append(tag)
    return found


def load_chapter_slides(chapter_dir: Path,
                        clip_s: int = CLIP_S_DEFAULT) -> dict:
    chapter = chapter_dir.name
    av_path = chapter_dir / f"av_mapping_{chapter}.json"
    if not av_path.is_file():
        raise ValueError(f"missing {av_path.name}")
    av_data = json.loads(av_path.read_text(encoding="utf-8"))

    script: list[dict] = []
    script_path = chapter_dir / f"script_{chapter}.json"
    if script_path.is_file():
        try:
            raw = json.loads(script_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                script = raw
        except (json.JSONDecodeError, OSError):
            script = []

    board_by_slide: dict[int, dict] = {}
    board_path = chapter_dir / f"comic_storyboard_{chapter}.json"
    if board_path.is_file():
        try:
            raw = json.loads(board_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and isinstance(item.get("slide"), int):
                        board_by_slide[item["slide"]] = item
        except (json.JSONDecodeError, OSError):
            board_by_slide = {}

    order: list[int] = []
    by_slide: dict[int, dict] = {}
    en_total_chapter = 0.0
    hi_total_chapter = 0.0

    for chunk in av_data.get("chunks") or []:
        c_num = chunk.get("chunk")
        kind = chunk.get("kind") or "narration"
        s_idx = chunk.get("script_index")
        seg_script = (
            script[s_idx]
            if isinstance(s_idx, int) and 0 <= s_idx < len(script)
            else {}
        )
        raw_en = seg_script.get("text_en") or ""
        raw_hi = seg_script.get("text") or ""
        emotions = extract_emotions(raw_en or raw_hi) or ["narrative"]
        clean_en = strip_tags(raw_en)

        audio_block = chunk.get("audio") or {}
        chunk_en = float((audio_block.get("en") or {}).get("duration_s") or 0.0)
        chunk_hi = float((audio_block.get("hi") or {}).get("duration_s") or 0.0)
        en_total_chapter += chunk_en
        hi_total_chapter += chunk_hi

        panels = chunk.get("panels") or []
        if not panels:
            imgs = chunk.get("images") or []
            s_nums = chunk.get("slides") or []
            n = max(len(imgs), len(s_nums), 1)
            for idx, img in enumerate(imgs):
                s_num = s_nums[idx] if idx < len(s_nums) else idx + 1
                panels.append({
                    "slide": s_num,
                    "image": img,
                    "title": f"Slide {s_num}",
                    "share": 1.0 / n,
                })

        for panel in panels:
            s_num = panel.get("slide")
            img_rel = panel.get("image") or ""
            if not isinstance(s_num, int):
                m = re.search(r"slide_(\d+)", img_rel)
                s_num = int(m.group(1)) if m else len(order) + 1
            if not img_rel:
                img_rel = f"studio_images/slide_{s_num:02d}_final.jpg"

            share = panel.get("share")
            share_f = (
                float(share)
                if isinstance(share, (int, float)) and share > 0
                else (1.0 / max(1, len(panels)))
            )
            p_en = float((panel.get("en") or {}).get("duration_s") or (chunk_en * share_f))
            p_hi = float((panel.get("hi") or {}).get("duration_s") or (chunk_hi * share_f))

            if s_num not in by_slide:
                order.append(s_num)
                b_info = board_by_slide.get(s_num) or {}
                img_abs = chapter_dir / img_rel
                by_slide[s_num] = {
                    "slide": s_num,
                    "title": panel.get("title") or b_info.get("title") or f"Slide {s_num}",
                    "type": panel.get("type") or b_info.get("type") or "scene",
                    "image": img_rel,
                    "image_exists": img_abs.is_file(),
                    "image_size": probe_image_size(img_abs),
                    "save_as": f"studio_videos/slide_{s_num:02d}.mp4",
                    "kinds": [],
                    "chunks": [],
                    "en_hold_s": 0.0,
                    "hi_hold_s": 0.0,
                    "emotions": [],
                    "muse_prompt": (panel.get("muse_prompt") or "").strip(),
                    "narration_snippets_en": [],
                }
            rec = by_slide[s_num]
            if kind not in rec["kinds"]:
                rec["kinds"].append(kind)
            if c_num is not None and c_num not in rec["chunks"]:
                rec["chunks"].append(c_num)
            rec["en_hold_s"] = round(rec["en_hold_s"] + p_en, 2)
            rec["hi_hold_s"] = round(rec["hi_hold_s"] + p_hi, 2)
            for em in emotions:
                if em not in rec["emotions"]:
                    rec["emotions"].append(em)
            if clean_en and clean_en not in rec["narration_snippets_en"]:
                rec["narration_snippets_en"].append(clean_en)

    slides_out: list[dict] = []
    missing_images: list[str] = []
    for s_num in order:
        rec = by_slide[s_num]
        if not rec["image_exists"]:
            missing_images.append(rec["image"])
        max_hold = max(rec["en_hold_s"], rec["hi_hold_s"])
        is_discussion = "discussion" in rec["kinds"] or rec["type"] == "insight"
        tier = "ultra-calm" if (is_discussion or max_hold > ULTRA_CALM_THRESHOLD_S) else "ambient"
        joined = " ".join(rec.pop("narration_snippets_en"))
        summary = joined[:260].rstrip() + ("..." if len(joined) > 260 else "")
        rec["clip_s"] = clip_s
        rec["en_loops"] = round(rec["en_hold_s"] / clip_s, 1) if rec["en_hold_s"] else 0.0
        rec["hi_loops"] = round(rec["hi_hold_s"] / clip_s, 1) if rec["hi_hold_s"] else 0.0
        rec["motion_tier"] = tier
        rec["narration_summary_en"] = summary
        slides_out.append(rec)

    return {
        "chapter": chapter,
        "chapter_dir": str(chapter_dir),
        "unique_slides": len(slides_out),
        "en_total_s": round(en_total_chapter, 1),
        "hi_total_s": round(hi_total_chapter, 1),
        "clip_s": clip_s,
        "missing_images": missing_images,
        "slides": slides_out,
    }


# --- Vision API & deterministic fallback -------------------------------------

def load_director_prompt(prompt_path: Path | None = None) -> str:
    p = prompt_path or PROMPT_FILE
    if p.is_file():
        return p.read_text(encoding="utf-8").strip()
    return (
        "Write an 85-130 word Google Flow seamless 8-second start=end loop prompt "
        "grounded strictly in the attached image. Return JSON with keys: prompt, mood_note, text_risk."
    )


def _extract_json_object(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def _sanitize_prompt(text: str, tier: str) -> str:
    clean = " ".join((text or "").replace("—", " - ").replace("–", "-").split())
    if not clean:
        return ""
    if not clean.lower().startswith("static tripod lock-off camera"):
        clean = f"Static tripod lock-off camera, {clean[0].lower()}{clean[1:]}"
    if "lip-sync" not in clean.lower():
        clean = clean.rstrip(".") + ". Mouths stay calmly closed or serene with no talking lip-sync."
    return clean


def call_gemini_vision(
    image_path: Path,
    slide_meta: dict,
    director_prompt: str,
    api_key: str,
    model: str = DEFAULT_VISION_MODEL,
    base_url: str = DEFAULT_GEMINI_BASE_URL,
) -> dict:
    """Send slide JPEG + slide metadata to Gemini vision and return {prompt, mood_note, text_risk}."""
    img_bytes = image_path.read_bytes()
    suffix = image_path.suffix.lower()
    mime = "image/png" if suffix == ".png" else "image/jpeg"
    b64 = base64.b64encode(img_bytes).decode("ascii")

    context_payload = {
        "slide": slide_meta["slide"],
        "title": slide_meta["title"],
        "kinds": slide_meta["kinds"],
        "emotions": slide_meta["emotions"],
        "en_hold_s": slide_meta["en_hold_s"],
        "hi_hold_s": slide_meta["hi_hold_s"],
        "en_loops": slide_meta["en_loops"],
        "hi_loops": slide_meta["hi_loops"],
        "clip_s": slide_meta["clip_s"],
        "motion_tier": slide_meta["motion_tier"],
        "narration_summary_en": slide_meta["narration_summary_en"],
    }
    user_text = (
        director_prompt
        + "\n\nSLIDE METADATA (for timing & mood only; inspect the attached image for all visual details):\n"
        + json.dumps(context_payload, ensure_ascii=False, indent=2)
    )
    body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": mime, "data": b64}},
                    {"text": user_text},
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
            "maxOutputTokens": 1024,
        },
    }
    url = f"{base_url.rstrip('/')}/models/{model}:generateContent?key={api_key}"
    data = json.dumps(body).encode("utf-8")

    last_err = ""
    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                resp_json = json.loads(resp.read().decode("utf-8"))
            cands = resp_json.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            raw_text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
            obj = _extract_json_object(raw_text)
            if obj and len(str(obj.get("prompt") or "").strip()) >= 40:
                tier = slide_meta["motion_tier"]
                return {
                    "prompt": _sanitize_prompt(str(obj["prompt"]), tier),
                    "mood_note": " ".join(str(obj.get("mood_note") or "").split())[:140],
                    "text_risk": " ".join(str(obj.get("text_risk") or "No").split())[:140] or "No",
                    "source": f"gemini-vision:{model}",
                }
            last_err = f"unparseable JSON reply ({raw_text[:120]!r})"
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
            except OSError:
                pass
            last_err = f"HTTP {exc.code}: {err_body}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait_s = float(retry_after) if (retry_after and retry_after.isdigit()) else (2.0 * attempt)
                time.sleep(min(wait_s, 15.0))
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = str(exc)
            if attempt < MAX_RETRIES:
                time.sleep(2.0 * attempt)
                continue
            break
    raise RuntimeError(f"slide {slide_meta['slide']:02d} vision call failed: {last_err}")


def build_offline_prompt(slide_meta: dict) -> dict:
    """Deterministic zero-API-spend prompt for --dry-run testing."""
    tier = slide_meta["motion_tier"]
    title = slide_meta["title"]
    clip_s = slide_meta["clip_s"]
    emotions = ", ".join(slide_meta["emotions"]) or "narrative"
    if tier == "ultra-calm":
        prompt = (
            f"Static tripod lock-off camera, ultra-calm meditative seamless {clip_s}-second "
            f"looping cinemagraph starting and ending on the exact same frame in warm 2D "
            f"Indian comic ink-and-paint art style for '{title}'. Soft ambient flames, "
            f"water shimmer, or distant mist move continuously at an unhurried meditative "
            f"pace while gentle air faintly brushes foliage, hair tips, and fabric edges. "
            f"All figures remain peacefully poised with slow natural breathing and occasional "
            f"quiet blinks, zero repeating gestures, mouths closed and serene with no talking "
            f"lip-sync, crisp ink linework preserved, effortless invisible loop return."
        )
    else:
        prompt = (
            f"Static tripod lock-off camera, seamless {clip_s}-second looping animation "
            f"starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint "
            f"art style for '{title}'. Warm ambient light, flickering flames, drifting dust "
            f"motes, and gentle breeze in foliage and draped fabric animate smoothly in a "
            f"natural cycle matching a {emotions} tone. Staged figures hold their poised "
            f"posture with calm natural breathing, soft blinks, and subtle returnable presence, "
            f"mouths calmly closed with no talking lip-sync, crisp 2D comic linework fully "
            f"preserved, smooth cyclic return to the exact starting frame."
        )
    return {
        "prompt": prompt,
        "mood_note": f"Dry-run placeholder ({emotions}) for {title}.",
        "text_risk": "No",
        "source": "dry-run-deterministic",
    }


# --- Markdown / JSON / HTML I/O ---------------------------------------------

def parse_prompt_markdown(md_text: str) -> dict[int, dict]:
    sections = re.split(r"\n(?=## Slide \d+\s*[-:])", md_text)
    parsed: dict[int, dict] = {}
    for sec in sections:
        first_line = sec.splitlines()[0].strip() if sec.splitlines() else ""
        m_head = re.match(r"^## Slide (\d+)\s*[-:]\s*(.+)$", first_line)
        if not m_head:
            continue
        num = int(m_head.group(1))
        raw_title = m_head.group(2).strip()
        title = re.sub(r"\s*\*?\([^)]*Ultra-Calm[^)]*\)\*?\s*$", "", raw_title, flags=re.I).strip()
        m_mood = re.search(r"\*\*(?:Narration|Discussion)?\s*Mood:\*\*\s*(.+)", sec)
        m_text_risk = re.search(r"\*\*Text Risk:\*\*\s*(.+)", sec, flags=re.I)
        m_prompt = re.search(r"```text\s*\n(.*?)\n```", sec, flags=re.S)
        if not m_prompt:
            continue
        mood_raw = m_mood.group(1).strip() if m_mood else ""
        mood_note = re.sub(r"^`[^`]+`\s*", "", mood_raw).strip()
        parsed[num] = {
            "title": title,
            "prompt": m_prompt.group(1).strip(),
            "mood_note": mood_note,
            "text_risk": m_text_risk.group(1).strip() if m_text_risk else "No",
            "source": "handcrafted-md",
        }
    return parsed


def load_existing_records(chapter_dir: Path, chapter: str) -> dict[int, dict]:
    """Load saved per-slide prompt records from JSON (preferred) or Markdown."""
    json_path = chapter_dir / f"flow_loop_prompts_{chapter}.json"
    if json_path.is_file():
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            slides = data.get("slides") if isinstance(data, dict) else None
            if isinstance(slides, list):
                out: dict[int, dict] = {}
                for item in slides:
                    if isinstance(item, dict) and isinstance(item.get("slide"), int) and item.get("prompt"):
                        out[item["slide"]] = item
                if out:
                    return out
        except (json.JSONDecodeError, OSError):
            pass
    md_path = chapter_dir / f"flow_loop_prompts_{chapter}.md"
    if md_path.is_file():
        try:
            return parse_prompt_markdown(md_path.read_text(encoding="utf-8"))
        except OSError:
            pass
    return {}


def render_markdown(meta: dict, records: list[dict]) -> str:
    chapter = meta["chapter"]
    clip_s = meta["clip_s"]
    n = len(records)
    first_s = records[0]["slide"] if records else 1
    last_s = records[-1]["slide"] if records else n

    lines = [
        f"# Google Flow Seamless Loop Prompts: `{chapter}`",
        "",
        "## Recommended Google Flow Settings",
        "",
        "- **Mode:** `Video -> Frames to Video` (First Frame + Last Frame)",
        "- **Start Frame AND End Frame:** Upload the exact same `studio_images/slide_XX_final.jpg` into both `+ Add start frame` and `+ Add end frame`.",
        f"- **Duration:** **{clip_s} seconds** (single-pass maximum; skip Flow `Extend` so the Frame-0 loop lock stays intact).",
        "- **Aspect Ratio:** `16:9` widescreen.",
        "- **Audio:** Ignore or mute Flow-generated audio (replaced by Gemini TTS WAVs + music bed in `build_video.py`).",
        f"- **Save Outputs As:** `studio_videos/slide_{first_s:02d}.mp4` .. `studio_videos/slide_{last_s:02d}.mp4` inside this chapter folder.",
        "",
        "## Slide-by-Slide Overview",
        "",
        "| Slide | Title | Kind | Image | EN / HI Hold | Loops (8s) | Motion Tier | Text Risk |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for rec in records:
        kind_label = "Discussion" if "discussion" in rec["kinds"] else "Narration"
        tier_label = "Ultra-Calm" if rec["motion_tier"] == "ultra-calm" else "Ambient"
        hold_str = f"{rec['en_hold_s']:.1f}s / {rec['hi_hold_s']:.1f}s"
        loop_str = f"{rec['en_loops']:.1f}x / {rec['hi_loops']:.1f}x"
        lines.append(
            f"| {rec['slide']:02d} | {rec['title']} | {kind_label} | `{rec['image']}` "
            f"| {hold_str} | {loop_str} | {tier_label} | {rec.get('text_risk', 'No')} |"
        )
    lines.extend(["", "---", ""])

    for rec in records:
        s_num = rec["slide"]
        is_disc = "discussion" in rec["kinds"]
        is_uc = rec["motion_tier"] == "ultra-calm"
        suffix = ""
        if is_uc:
            suffix = " *(Discussion - Ultra-Calm)*" if is_disc else " *(Long Hold - Ultra-Calm)*"
        mood_label = "Discussion Mood" if is_disc else "Narration Mood"
        em_tag = f"`<{rec['emotions'][0]}>`" if rec["emotions"] else "`<narrative>`"
        mood_note = rec.get("mood_note") or rec["title"]
        lines.extend([
            f"## Slide {s_num:02d} - {rec['title']}{suffix}",
            f"- **Image (Start & End Frame):** `{rec['image']}`",
            f"- **Save Output As:** `{rec['save_as']}`",
            f"- **Duration:** `{clip_s}s` (EN {rec['en_hold_s']:.1f}s / HI {rec['hi_hold_s']:.1f}s -> ~{rec['en_loops']:.1f}-{rec['hi_loops']:.1f} loops)",
            f"- **{mood_label}:** {em_tag} {mood_note}",
            f"- **Text Risk:** {rec.get('text_risk', 'No')}",
            "",
            "```text",
            rec["prompt"],
            "```",
            "",
            "---",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def render_html_sheet(meta: dict, records: list[dict]) -> str:
    chapter = meta["chapter"]
    safe_chapter = html.escape(chapter)
    ns = re.sub(r"[^a-zA-Z0-9_]", "_", chapter)
    en_total = meta["en_total_s"]
    hi_total = meta["hi_total_s"]
    clip_s = meta["clip_s"]
    total = len(records)
    first_s = records[0]["slide"] if records else 1
    last_s = records[-1]["slide"] if records else total

    cards_html: list[str] = []
    for rec in records:
        num = rec["slide"]
        img = rec["image"]
        save_as = rec["save_as"]
        is_uc = rec["motion_tier"] == "ultra-calm"
        is_disc = "discussion" in rec["kinds"]
        if is_uc:
            tier_label = "Discussion - Ultra-Calm Cinemagraph" if is_disc else "Long Hold - Ultra-Calm Cinemagraph"
            tier_cls = "tier-disc"
        else:
            tier_label = "Narration - Living Illustration"
            tier_cls = "tier-narr"

        em_str = f"<{rec['emotions'][0]}>" if rec["emotions"] else "<narrative>"
        timing_str = (
            f"EN {rec['en_hold_s']:.1f}s / HI {rec['hi_hold_s']:.1f}s "
            f"-> ~{rec['en_loops']:.1f}-{rec['hi_loops']:.1f} loops"
        )
        mood_str = f"{em_str} {rec.get('mood_note', '')}".strip()
        meta_line = f"{timing_str} | {mood_str}"

        text_risk = rec.get("text_risk") or "No"
        risk_badge = ""
        risk_note = ""
        if not text_risk.lower().startswith("no"):
            risk_badge = '<span class="badge tier-warn">Text Warp Risk</span>'
            risk_note = f'<div class="warn-line"><strong>Text Risk:</strong> {html.escape(text_risk)}</div>'

        cid = f"{ns}_slide_{num:02d}"
        cards_html.append(f"""
    <div class="card" id="{cid}">
      <div class="thumb">
        <a href="{html.escape(img)}" target="_blank"><img src="{html.escape(img)}" alt="Slide {num:02d}" loading="lazy"></a>
        <div class="file-row"><strong>Start &amp; End Frame:</strong> <code>{html.escape(img)}</code></div>
        <div class="file-row"><strong>Save As:</strong> <code>{html.escape(save_as)}</code></div>
      </div>
      <div class="body">
        <div class="badges">
          <span class="badge slide-b">Slide {num:02d}</span>
          <span class="badge dur-b">Flow: {clip_s}s (16:9)</span>
          <span class="badge {tier_cls}">{tier_label}</span>
          {risk_badge}
          <label class="done-box"><input type="checkbox" onchange="toggleDone('{cid}', this.checked)"> Generated</label>
        </div>
        <h2>{html.escape(rec['title'])}</h2>
        <div class="meta">{html.escape(meta_line)}</div>
        {risk_note}
        <div class="prompt-row">
          <textarea id="p_{cid}" readonly>{html.escape(rec['prompt'])}</textarea>
          <button type="button" class="copy-btn" onclick="copyText('p_{cid}', this)">Copy Prompt</button>
        </div>
      </div>
    </div>""")

    runtime_line = (
        f"One {total}-clip set drives both EN ({en_total:.0f}s) and HI ({hi_total:.0f}s)."
        if (en_total > 0 or hi_total > 0)
        else f"{total} unique looping clips."
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Google Flow Seamless Loop Sheet - {safe_chapter}</title>
<style>
  :root {{
    --bg: #0f141c; --panel: #18202c; --card: #1d2736; --border: #2e3d52;
    --text: #e6edf3; --muted: #9fb0c3; --accent: #38bdf8; --green: #22c55e; --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px 32px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; line-height: 1.5;
  }}
  header {{
    max-width: 1240px; margin: 0 auto 24px auto; padding: 20px 24px;
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap;
  }}
  header h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
  header p {{ margin: 4px 0; color: var(--muted); font-size: 14px; }}
  .progress-pill {{
    background: #132238; border: 1px solid var(--border); border-radius: 999px;
    padding: 8px 16px; font-size: 13px; font-weight: 600; color: var(--accent); white-space: nowrap;
  }}
  .wrap {{ max-width: 1240px; margin: 0 auto; }}
  .card {{
    display: grid; grid-template-columns: 320px 1fr; gap: 20px;
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 16px; margin-bottom: 16px; transition: opacity .2s, border-color .2s;
  }}
  .card.done {{ opacity: 0.55; border-color: var(--green); }}
  .thumb img {{ width: 100%; border-radius: 8px; display: block; border: 1px solid var(--border); }}
  .file-row {{ font-size: 12px; color: var(--muted); margin-top: 6px; word-break: break-all; }}
  .file-row code {{ color: var(--amber); }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }}
  .badge {{ font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px; }}
  .slide-b {{ background: #1d4ed8; color: #fff; }}
  .dur-b {{ background: #334155; color: #fff; }}
  .tier-narr {{ background: #0f766e; color: #fff; }}
  .tier-disc {{ background: #6d28d9; color: #ede9fe; }}
  .tier-warn {{ background: #b45309; color: #fef3c7; }}
  .done-box {{ margin-left: auto; font-size: 13px; color: var(--muted); cursor: pointer; }}
  h2 {{ margin: 0 0 4px 0; font-size: 17px; color: var(--accent); }}
  .meta {{ font-size: 12.5px; color: var(--muted); margin-bottom: 8px; }}
  .warn-line {{
    font-size: 12.5px; color: #fde68a; background: rgba(180, 83, 9, 0.22);
    border-left: 3px solid var(--amber); padding: 6px 10px; border-radius: 4px; margin-bottom: 10px;
  }}
  .prompt-row {{ display: flex; gap: 10px; align-items: stretch; }}
  textarea {{
    flex: 1; min-height: 122px; resize: vertical; background: #0b0f17; color: #f8fafc;
    border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; line-height: 1.48;
  }}
  .copy-btn {{
    background: var(--green); color: #052e16; font-weight: 700; border: none;
    border-radius: 8px; padding: 0 18px; cursor: pointer; font-size: 13px; white-space: nowrap;
  }}
  .copy-btn:hover {{ filter: brightness(1.1); }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Google Flow Seamless Loop Sheet: {safe_chapter} ({total} Slides)</h1>
    <p><strong>Mode:</strong> Video &rarr; Frames to Video | <strong>Start Frame = End Frame:</strong> same slide image in both slots | <strong>Duration:</strong> {clip_s}s | <strong>Aspect:</strong> 16:9</p>
    <p>Save exported MP4s to <code>studio_videos/slide_{first_s:02d}.mp4</code> .. <code>studio_videos/slide_{last_s:02d}.mp4</code>. {runtime_line}</p>
  </div>
  <div class="progress-pill" id="prog">0 / {total} generated</div>
</header>
<div class="wrap">
{"".join(cards_html)}
</div>
<script>
const TOTAL = {total};
function updateProgress() {{
  const done = document.querySelectorAll(".card.done").length;
  const el = document.getElementById("prog");
  if (el) el.textContent = done + " / " + TOTAL + " generated";
}}
function copyText(id, btn) {{
  const el = document.getElementById(id);
  navigator.clipboard.writeText(el.value).then(() => {{
    const orig = btn.textContent;
    btn.textContent = "Copied!";
    setTimeout(() => {{ btn.textContent = orig; }}, 1400);
  }});
}}
function toggleDone(id, checked) {{
  const el = document.getElementById(id);
  if (el) el.classList.toggle("done", checked);
  try {{ localStorage.setItem("flow_loop_" + id, checked ? "1" : "0"); }} catch (e) {{}}
  updateProgress();
}}
window.addEventListener("DOMContentLoaded", () => {{
  document.querySelectorAll(".card").forEach(c => {{
    try {{
      if (localStorage.getItem("flow_loop_" + c.id) === "1") {{
        c.classList.add("done");
        const cb = c.querySelector("input[type=checkbox]");
        if (cb) cb.checked = true;
      }}
    }} catch (e) {{}}
  }});
  updateProgress();
}});
</script>
</body>
</html>
"""


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def write_chapter_outputs(chapter_dir: Path, meta: dict, records: list[dict],
                          preserve_existing_md: bool = False) -> tuple[Path, Path, Path]:
    chapter = meta["chapter"]
    json_path = chapter_dir / f"flow_loop_prompts_{chapter}.json"
    md_path = chapter_dir / f"flow_loop_prompts_{chapter}.md"
    html_path = chapter_dir / f"flow_loop_sheet_{chapter}.html"

    json_doc = {
        "chapter": chapter,
        "clip_s": meta["clip_s"],
        "aspect_ratio": "16:9",
        "flow_mode": "Frames to Video (Start Frame = End Frame)",
        "en_total_s": meta["en_total_s"],
        "hi_total_s": meta["hi_total_s"],
        "unique_slides": len(records),
        "slides": records,
    }
    atomic_write(json_path, json.dumps(json_doc, ensure_ascii=False, indent=2) + "\n")
    if not (preserve_existing_md and md_path.is_file()):
        atomic_write(md_path, render_markdown(meta, records))
    atomic_write(html_path, render_html_sheet(meta, records))
    return json_path, md_path, html_path


def _merge_slide_record(slide_meta: dict, gen: dict) -> dict:
    return {
        "slide": slide_meta["slide"],
        "title": slide_meta["title"],
        "type": slide_meta["type"],
        "kinds": slide_meta["kinds"],
        "chunks": slide_meta["chunks"],
        "image": slide_meta["image"],
        "save_as": slide_meta["save_as"],
        "en_hold_s": slide_meta["en_hold_s"],
        "hi_hold_s": slide_meta["hi_hold_s"],
        "en_loops": slide_meta["en_loops"],
        "hi_loops": slide_meta["hi_loops"],
        "clip_s": slide_meta["clip_s"],
        "motion_tier": slide_meta["motion_tier"],
        "emotions": slide_meta["emotions"],
        "mood_note": gen.get("mood_note") or slide_meta["title"],
        "text_risk": gen.get("text_risk") or "No",
        "source": gen.get("source") or "unknown",
        "prompt": gen["prompt"],
    }


def process_chapter(
    chapter_dir: Path,
    *,
    clip_s: int = CLIP_S_DEFAULT,
    slide_filter: set[int] | None = None,
    redo: bool = False,
    dry_run: bool = False,
    render_only: bool = False,
    rewrite_md: bool = False,
    model: str = DEFAULT_VISION_MODEL,
    api_key: str = "",
    delay_s: float = DEFAULT_DELAY_S,
    director_prompt: str = "",
) -> int:
    chapter = chapter_dir.name
    meta = load_chapter_slides(chapter_dir, clip_s=clip_s)
    if meta["missing_images"] and not dry_run:
        print(
            f"! {chapter}: missing finalized slide images ({len(meta['missing_images'])}): "
            + ", ".join(meta["missing_images"][:5]),
            file=sys.stderr,
        )
        return 2

    existing = load_existing_records(chapter_dir, chapter)

    if render_only:
        missing_prompts = [
            s["slide"] for s in meta["slides"]
            if s["slide"] not in existing or len(existing[s["slide"]].get("prompt", "")) < 40
        ]
        if missing_prompts:
            print(
                f"! {chapter}: --render-only missing prompts for slides {missing_prompts}",
                file=sys.stderr,
            )
            return 1
        records = [_merge_slide_record(s, existing[s["slide"]]) for s in meta["slides"]]
        json_p, md_p, html_p = write_chapter_outputs(
            chapter_dir, meta, records, preserve_existing_md=not rewrite_md
        )
        print(
            f"OK [{chapter}]: synced {len(records)} slides -> "
            f"{json_p.name}, {md_p.name}, {html_p.name}"
        )
        return 0

    to_generate: list[dict] = []
    for s in meta["slides"]:
        s_num = s["slide"]
        in_filter = (not slide_filter) or (s_num in slide_filter)
        has_live = (
            s_num in existing
            and len(existing[s_num].get("prompt", "")) >= 40
            and not str(existing[s_num].get("source", "")).startswith("dry-run")
        )
        if in_filter and (redo or not has_live):
            to_generate.append(s)

    if dry_run:
        n_uc = sum(1 for s in meta["slides"] if s["motion_tier"] == "ultra-calm")
        n_amb = len(meta["slides"]) - n_uc
        print(
            f"[dry-run] {chapter}: {len(meta['slides'])} unique slides "
            f"({n_amb} ambient, {n_uc} ultra-calm), EN {meta['en_total_s']:.1f}s / "
            f"HI {meta['hi_total_s']:.1f}s -> would generate {len(to_generate)} slide(s) "
            f"via {model} (keeping {len(meta['slides']) - len(to_generate)} existing)"
        )
        if not existing:
            sample = build_offline_prompt(meta["slides"][0])
            print(f"  sample slide {meta['slides'][0]['slide']:02d}: {sample['prompt'][:160]}...")
        return 0

    if to_generate and not api_key:
        print(
            f"! {chapter}: missing Gemini API key (set GEMINI_IMAGE_API_KEY or "
            f"GEMINI_VISION_API_KEY in .env), or pass --dry-run",
            file=sys.stderr,
        )
        return 2

    records_by_slide: dict[int, dict] = {}
    for s in meta["slides"]:
        s_num = s["slide"]
        if s_num in existing and s_num not in {x["slide"] for x in to_generate}:
            records_by_slide[s_num] = _merge_slide_record(s, existing[s_num])

    if to_generate:
        print(
            f"[{chapter}] generating {len(to_generate)}/{len(meta['slides'])} "
            f"Google Flow loop prompts via {model} ...",
            flush=True,
        )
    for idx, s in enumerate(to_generate, 1):
        s_num = s["slide"]
        img_abs = chapter_dir / s["image"]
        try:
            gen = call_gemini_vision(
                img_abs, s, director_prompt, api_key=api_key, model=model
            )
        except RuntimeError as exc:
            print(f"! {chapter}: {exc}", file=sys.stderr)
            # Persist partial progress so a rerun resumes cleanly.
            partial = [
                records_by_slide[x["slide"]]
                for x in meta["slides"]
                if x["slide"] in records_by_slide
            ]
            if partial:
                write_chapter_outputs(chapter_dir, meta, partial)
                print(
                    f"  saved partial progress ({len(partial)} slides) for resume",
                    file=sys.stderr,
                )
            return 1

        records_by_slide[s_num] = _merge_slide_record(s, gen)
        risk_tag = f" [TEXT RISK: {gen['text_risk']}]" if not gen["text_risk"].lower().startswith("no") else ""
        print(
            f"  [{idx}/{len(to_generate)}] slide_{s_num:02d} ({s['motion_tier']}) "
            f"- {s['title']}{risk_tag}",
            flush=True,
        )
        # Incremental checkpoint after every slide
        ordered_so_far = [
            records_by_slide[x["slide"]]
            for x in meta["slides"]
            if x["slide"] in records_by_slide
        ]
        write_chapter_outputs(chapter_dir, meta, ordered_so_far)
        if idx < len(to_generate) and delay_s > 0:
            time.sleep(delay_s)

    final_records = [
        records_by_slide[s["slide"]]
        for s in meta["slides"]
        if s["slide"] in records_by_slide
    ]
    if len(final_records) != len(meta["slides"]):
        missing = [s["slide"] for s in meta["slides"] if s["slide"] not in records_by_slide]
        print(f"! {chapter}: incomplete prompt set, missing slides {missing}", file=sys.stderr)
        return 1

    json_p, md_p, html_p = write_chapter_outputs(chapter_dir, meta, final_records)
    n_risk = sum(1 for r in final_records if not str(r.get("text_risk", "No")).lower().startswith("no"))
    print(
        f"OK [{chapter}]: {len(final_records)} slides ready "
        f"(text-risk: {n_risk}) -> {md_p.name}, {json_p.name}, {html_p.name}"
    )
    return 0


def cmd_list(mythology: str = "") -> int:
    chapters = discover_all_chapters(mythology=mythology)
    if not chapters:
        print("No chapters found with av_mapping_*.json")
        return 0
    print(f"{'Chapter':<34} {'Mythology':<24} {'Slides':>6} {'Videos':>6} {'Prompts'}")
    print("-" * 88)
    for d in chapters:
        ch = d.name
        myth = d.parent.parent.name
        try:
            meta = load_chapter_slides(d)
            n_slides = meta["unique_slides"]
            n_missing = len(meta["missing_images"])
        except (ValueError, OSError, json.JSONDecodeError):
            n_slides, n_missing = 0, 0
        vdir = d / "studio_videos"
        n_vids = len(list(vdir.glob("slide_*.mp4"))) if vdir.is_dir() else 0
        has_md = (d / f"flow_loop_prompts_{ch}.md").is_file()
        has_html = (d / f"flow_loop_sheet_{ch}.html").is_file()
        status = "ready (md+html)" if (has_md and has_html) else ("md only" if has_md else "-")
        slides_s = f"{n_slides}" if n_missing == 0 else f"{n_slides - n_missing}/{n_slides}"
        print(f"{ch:<34} {myth:<24} {slides_s:>6} {n_vids:>6} {status}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Generate pixel-grounded 8s Google Flow seamless-loop prompts per chapter."
    )
    ap.add_argument(
        "--chapter", "-c", default="",
        help="Chapter number, range, comma list, canonical ID, or 'all' "
             "(e.g. '0', '1', '1-3', 'Book_1_Bala_Kanda_Chapter_1')",
    )
    ap.add_argument(
        "--mythology", "-m", default="",
        help="Mythology root (auto-detected if chapter name is unique)",
    )
    ap.add_argument(
        "--slides", default="",
        help="Optional 1-based slide filter (e.g. '2,8' or '1-4')",
    )
    ap.add_argument(
        "--redo", action="store_true",
        help="Regenerate prompts even if already saved (scopes to --slides when given)",
    )
    ap.add_argument(
        "--dry-run", action="store_true",
        help="Plan only ($0, no API calls, does not overwrite saved prompts)",
    )
    ap.add_argument(
        "--render-only", action="store_true",
        help="Validate existing prompts and sync JSON + HTML sheet without calling the API",
    )
    ap.add_argument(
        "--rewrite-md", action="store_true",
        help="With --render-only, also rewrite the Markdown file cleanly from parsed records",
    )
    ap.add_argument(
        "--list", action="store_true",
        help="List all chapters with slide counts, studio_videos counts, and prompt status",
    )
    ap.add_argument(
        "--model", default="",
        help=f"Gemini multimodal vision model (default: GEMINI_VISION_MODEL or {DEFAULT_VISION_MODEL})",
    )
    ap.add_argument(
        "--clip-s", type=int, default=CLIP_S_DEFAULT,
        help=f"Flow clip length in seconds (default: {CLIP_S_DEFAULT})",
    )
    ap.add_argument(
        "--delay-s", type=float, default=DEFAULT_DELAY_S,
        help=f"Seconds between API calls (default: {DEFAULT_DELAY_S})",
    )
    args = ap.parse_args(argv)

    if args.list:
        return cmd_list(mythology=args.mythology)
    if not args.chapter:
        print("nothing to do: give --chapter <id|num|range|all> or --list", file=sys.stderr)
        return 2
    if args.clip_s < 2 or args.clip_s > 30:
        print(f"bad --clip-s {args.clip_s}", file=sys.stderr)
        return 2

    try:
        chapter_dirs = resolve_chapters(args.chapter, mythology=args.mythology)
    except ValueError as exc:
        print(f"! {exc}", file=sys.stderr)
        return 2

    try:
        slide_filter = parse_slide_filter(args.slides)
    except ValueError as exc:
        print(f"! bad --slides {args.slides!r}: {exc}", file=sys.stderr)
        return 2

    dotenv = load_dotenv()
    api_key = resolve_gemini_key(dotenv)
    model = resolve_vision_model(args.model, dotenv)
    director_prompt = load_director_prompt()

    rc = 0
    for cdir in chapter_dirs:
        code = process_chapter(
            cdir,
            clip_s=args.clip_s,
            slide_filter=slide_filter,
            redo=args.redo,
            dry_run=args.dry_run,
            render_only=args.render_only,
            rewrite_md=args.rewrite_md,
            model=model,
            api_key=api_key,
            delay_s=args.delay_s,
            director_prompt=director_prompt,
        )
        if code != 0:
            rc = code if rc == 0 else min(rc, code)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
