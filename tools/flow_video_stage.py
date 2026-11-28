#!/usr/bin/env python3
"""MythologyMuse - Google Flow (Veo / Omni) video prompt stage.

Breaks each chapter audio segment into sequential ~10-second video clips,
assigns the reference image from ``av_mapping_<chapter>.json``, aligns each
10-second clip to its corresponding slice of the background narration
transcript from ``script_<chapter>.json``, and directs varied camera views,
single-axis movements, and smooth clip-to-clip transitions for Google Flow.

Reads (under <mythology>/outputs/<chapter>/):
    av_mapping_<chapter>.json          (required: segment -> slide images + durations)
    script_<chapter>.json              (required: English + Hindi narration transcripts)
    comic_storyboard_<chapter>.json    (optional: character/location/story context)
Writes:
    flow_video_plan_<chapter>.json     (structured per-segment, per-10s-clip plan)
    flow_video_prompts_<chapter>.md    (copy-paste Markdown guide per segment/part)
    flow_video_sheet_<chapter>.html    (interactive browser sheet with 1-click copy)

Usage:
    python3 tools/flow_video_stage.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
    python3 tools/flow_video_stage.py --chapter Book_1_Bala_Kanda_Chapter_1 --segments 1-3
    python3 tools/flow_video_stage.py --chapter Book_1_Bala_Kanda_Chapter_1

Exit codes:
    0  success
    2  bad invocation / missing required inputs
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge_stage import strip_emotion_tags  # noqa: E402
from muse_client import (  # noqa: E402
    PROJECT_ROOT,
    assert_inside,
    call_muse,
    resolve_mythology_root,
)
from podcast_stage import extract_json_array  # noqa: E402

DEFAULT_CLIP_S = 10.0
DEFAULT_DURATION_FALLBACK_S = 40.0
BATCH_SIZE_DEFAULT = 3
DIRECTOR_TOKENS = 24576
DIRECTOR_ATTEMPTS = 3
PROMPT_FILE = PROJECT_ROOT / "prompts" / "flow_video_director.md"

_TAG_RE = re.compile(r"<(excited|sad|reflective|warm|narrative)>", re.IGNORECASE)

# Varied view + single-axis motion cycle used by the deterministic fallback/repair
# so consecutive 10s clips on the same image never repeat the same framing or move.
_VIEW_MOTION_CYCLE = (
    ("Wide Establishing Shot", "Slow dolly in",
     "Start Frame: Reference Image",
     "Opens on the full reference frame and glides gently inward to a medium composition."),
    ("Medium Focal Shot", "Smooth lateral pan right",
     "Extend / End-Frame Bridge (+ Reference Image Ingredient)",
     "Continues from the medium framing with a steady lateral drift across the primary subject."),
    ("Over-the-Shoulder / Counterpart View", "Subtle semicircular arc shot",
     "Extend / End-Frame Bridge (+ Reference Image Ingredient)",
     "Shifts perspective smoothly toward the listener and sacred surroundings with a gentle arc."),
    ("Low-Angle Heroic Frame", "Slow pull-back reveal",
     "Extend / End-Frame Bridge (+ Reference Image Ingredient)",
     "Widens back out with a stately pull-back, settling cleanly for the next segment transition."),
    ("Medium Close-Up Detail View", "Tripod lock-off with shallow depth-of-field rack focus",
     "Extend / End-Frame Bridge (+ Reference Image Ingredient)",
     "Holds camera steady while shifting focus from foreground details to character expression."),
    ("Elevated Atmospheric View", "Gentle downward tilt",
     "Extend / End-Frame Bridge (+ Reference Image Ingredient)",
     "Descends smoothly from the canopy/sky line back to eye level on the subjects."),
)


def extract_emotion(text: str) -> str:
    m = _TAG_RE.search(text or "")
    return m.group(1).lower() if m else "narrative"


def split_text_into_parts(text: str, n_parts: int) -> list[str]:
    """Split a narration paragraph into n_parts sequential slices by clause/word count."""
    clean = strip_emotion_tags(text or "").strip()
    if n_parts <= 1 or not clean:
        return [clean]
    # Split on sentence boundaries first (. ! ? ।), keeping delimiters attached.
    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", clean) if s.strip()]
    if len(sentences) < n_parts:
        # Further split on commas/semicolons when sentences are fewer than clips.
        clauses = [c.strip() for c in re.split(r"(?<=[,;।.!?])\s+", clean) if c.strip()]
        units = clauses if len(clauses) >= n_parts else clean.split()
    else:
        units = sentences

    if len(units) < n_parts:
        words = clean.split()
        if not words:
            return [""] * n_parts
        units = words

    # Partition units into n_parts buckets weighted by character length.
    total_chars = sum(len(u) for u in units) or 1
    target = total_chars / n_parts
    buckets: list[list[str]] = [[] for _ in range(n_parts)]
    idx = 0
    acc = 0
    for pos, u in enumerate(units):
        remaining_units = len(units) - pos
        remaining_buckets = n_parts - idx
        if remaining_units <= remaining_buckets and buckets[idx]:
            idx = min(n_parts - 1, idx + 1)
            acc = 0
        buckets[idx].append(u)
        acc += len(u)
        if acc >= target and idx < n_parts - 1 and (len(units) - pos - 1) >= (n_parts - idx - 1):
            idx += 1
            acc = 0
    return [" ".join(b).strip() for b in buckets]


def parse_segment_filter(spec: str, total_chunks: int) -> list[int]:
    """Parse '--segments 1-3,7' into sorted 1-based chunk numbers."""
    if not spec or not spec.strip():
        return list(range(1, total_chunks + 1))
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
            for k in range(lo, hi + 1):
                if 1 <= k <= total_chunks:
                    picked.add(k)
        else:
            k = int(part)
            if 1 <= k <= total_chunks:
                picked.add(k)
    return sorted(picked)


def clip_count_for(duration_s: float, clip_s: float = DEFAULT_CLIP_S) -> int:
    if duration_s <= 0 or clip_s <= 0:
        return 1
    return max(1, round(duration_s / clip_s))


def distribute_slides_to_clips(panels: list[dict], n_clips: int) -> list[dict]:
    """Assign a panel dict to each of n_clips parts in order."""
    if not panels:
        return [{}] * n_clips
    n_panels = len(panels)
    if n_panels == 1:
        return [panels[0]] * n_clips
    out: list[dict] = []
    for k in range(n_clips):
        p_idx = min(n_panels - 1, int(k * n_panels / n_clips))
        out.append(panels[p_idx])
    # Ensure every panel appears at least once when n_clips >= n_panels.
    if n_clips >= n_panels:
        for p_idx in range(n_panels):
            slot = min(n_clips - 1, round(p_idx * (n_clips - 1) / max(1, n_panels - 1)))
            out[slot] = panels[p_idx]
    return out


def build_fallback_prompt(
    panel: dict,
    narration_en: str,
    emotion: str,
    view: str,
    camera_motion: str,
    part: int,
    n_clips: int,
) -> str:
    """Deterministic Veo prompt builder grounded in the panel's muse_prompt + narration slice."""
    muse_prompt = (panel.get("muse_prompt") or "").strip()
    title = (panel.get("title") or f"Slide {panel.get('slide', 1)}").strip()
    location = (panel.get("location") or "sacred ancient Indian setting").strip()
    chars = ", ".join(panel.get("characters") or []) or "the figures in the frame"
    anchor = muse_prompt[:320].rstrip(" ,.") if muse_prompt else f"{chars} at {location} ({title})"
    beat = narration_en.strip().rstrip(".")
    mood_map = {
        "sad": "somber, heavy-hearted atmosphere with slow, mournful posture and gentle wind",
        "reflective": "contemplative, serene meditative stillness with warm subtle light shifts",
        "excited": "heightened heroic energy with surging wind in garments and radiant light",
        "warm": "benevolent, affectionate warmth with soft golden light and gentle smiles",
        "narrative": "poised epic storytelling presence with natural breathing and expressive gestures",
    }
    mood_desc = mood_map.get(emotion, mood_map["narrative"])
    return (
        f"{camera_motion}, {view} anchored to the reference image ({title}). "
        f"Visual action depicts the narration beat: \"{beat}\" - {chars} express {mood_desc}, "
        f"with subtle head turns, shifting gaze, and natural hand gestures matching the spoken moment. "
        f"Environment and lighting stay locked to the reference plate: {anchor}. "
        f"Subtle atmospheric physics in the background (drifting smoke, rustling leaves, fabric movement, "
        f"or shimmering light). Natural breathing and expressive eye contact, mouths closed or serene "
        f"without rapid talking lip-sync, 16:9 widescreen, smooth motion hold at the end of part {part}/{n_clips}."
    )


def build_fallback_segment(seg_meta: dict) -> dict:
    """Deterministic segment plan used in --dry-run or when LLM retries are exhausted."""
    n_clips = seg_meta["clip_count"]
    dur_s = seg_meta["duration_s"]
    panels = seg_meta["panels"]
    emotion = seg_meta["emotion"]
    en_parts = seg_meta["en_parts"]
    hi_parts = seg_meta["hi_parts"]
    assigned_panels = distribute_slides_to_clips(panels, n_clips)

    clips: list[dict] = []
    each_s = round(dur_s / n_clips, 2)
    prev_slide = None
    for idx in range(n_clips):
        part = idx + 1
        start_s = round(idx * each_s, 2)
        end_s = round(dur_s, 2) if idx == n_clips - 1 else round((idx + 1) * each_s, 2)
        clip_dur = round(end_s - start_s, 2)
        panel = assigned_panels[idx]
        slide_num = panel.get("slide", 1)
        image_path = panel.get("image", f"studio_images/slide_{slide_num:02d}_final.jpg")
        view, cam_motion, default_mode, trans_note = _VIEW_MOTION_CYCLE[idx % len(_VIEW_MOTION_CYCLE)]
        if prev_slide != slide_num:
            flow_mode = "Start Frame: Reference Image"
            if idx == 0:
                trans_note = f"Starts segment {seg_meta['chunk']} from {image_path}; {trans_note}"
            else:
                trans_note = f"Switches reference image to {image_path} as narration moves to {panel.get('title', 'next beat')}."
        else:
            flow_mode = default_mode
        prev_slide = slide_num

        narr_en = en_parts[idx] if idx < len(en_parts) else ""
        narr_hi = hi_parts[idx] if idx < len(hi_parts) else ""
        prompt = build_fallback_prompt(panel, narr_en, emotion, view, cam_motion, part, n_clips)
        clips.append({
            "part": part,
            "start_s": start_s,
            "end_s": end_s,
            "duration_s": clip_dur,
            "slide": slide_num,
            "image": image_path,
            "slide_title": panel.get("title") or f"Slide {slide_num}",
            "narration_en": narr_en,
            "narration_hi": narr_hi,
            "view": view,
            "camera_motion": cam_motion,
            "flow_mode": flow_mode,
            "transition_note": trans_note,
            "video_prompt": prompt,
        })
    return {
        "chunk": seg_meta["chunk"],
        "kind": seg_meta["kind"],
        "script_index": seg_meta["script_index"],
        "emotion": emotion,
        "duration_s": dur_s,
        "clip_count": n_clips,
        "slides": [p.get("slide") for p in panels if p.get("slide") is not None],
        "images": [p.get("image") for p in panels if p.get("image")],
        "text_en": seg_meta["text_en"],
        "text_hi": seg_meta["text_hi"],
        "clips": clips,
    }


def validate_and_repair_segment(raw_seg: dict | None, seg_meta: dict) -> tuple[dict, bool]:
    """Validate an LLM-directed segment and repair any missing/invalid fields.

    Returns (repaired_segment_dict, was_clean_llm).
    """
    fallback = build_fallback_segment(seg_meta)
    if not isinstance(raw_seg, dict):
        return fallback, False
    raw_clips = raw_seg.get("clips")
    if not isinstance(raw_clips, list) or not raw_clips:
        return fallback, False

    n_clips = seg_meta["clip_count"]
    dur_s = seg_meta["duration_s"]
    each_s = round(dur_s / n_clips, 2)
    panels = seg_meta["panels"]
    panel_by_slide = {p.get("slide"): p for p in panels if p.get("slide") is not None}
    default_panels = distribute_slides_to_clips(panels, n_clips)

    repaired_clips: list[dict] = []
    prev_slide = None
    for idx in range(n_clips):
        part = idx + 1
        fb_clip = fallback["clips"][idx]
        rc = raw_clips[idx] if idx < len(raw_clips) and isinstance(raw_clips[idx], dict) else {}

        start_s = round(idx * each_s, 2)
        end_s = round(dur_s, 2) if idx == n_clips - 1 else round((idx + 1) * each_s, 2)
        clip_dur = round(end_s - start_s, 2)

        want_slide = rc.get("slide")
        if want_slide in panel_by_slide:
            panel = panel_by_slide[want_slide]
        else:
            panel = default_panels[idx]
        slide_num = panel.get("slide", fb_clip["slide"])
        image_path = panel.get("image", fb_clip["image"])

        narr_en = str(rc.get("narration_en") or "").strip() or fb_clip["narration_en"]
        narr_hi = fb_clip["narration_hi"]
        view = str(rc.get("view") or "").strip() or fb_clip["view"]
        cam_motion = str(rc.get("camera_motion") or "").strip() or fb_clip["camera_motion"]

        if prev_slide != slide_num:
            flow_mode = "Start Frame: Reference Image"
        else:
            flow_mode = str(rc.get("flow_mode") or "").strip() or fb_clip["flow_mode"]
        prev_slide = slide_num

        trans_note = str(rc.get("transition_note") or "").strip() or fb_clip["transition_note"]
        v_prompt = str(rc.get("video_prompt") or "").strip()
        if len(v_prompt) < 40:
            v_prompt = build_fallback_prompt(
                panel, narr_en, seg_meta["emotion"], view, cam_motion, part, n_clips
            )

        repaired_clips.append({
            "part": part,
            "start_s": start_s,
            "end_s": end_s,
            "duration_s": clip_dur,
            "slide": slide_num,
            "image": image_path,
            "slide_title": panel.get("title") or f"Slide {slide_num}",
            "narration_en": narr_en,
            "narration_hi": narr_hi,
            "view": view,
            "camera_motion": cam_motion,
            "flow_mode": flow_mode,
            "transition_note": trans_note,
            "video_prompt": v_prompt,
        })

    # Guarantee every mapped slide in the segment is used at least once when n_clips >= len(panels).
    if len(panels) > 1 and n_clips >= len(panels):
        used_slides = {c["slide"] for c in repaired_clips}
        for p_idx, p in enumerate(panels):
            s_num = p.get("slide")
            if s_num not in used_slides:
                slot = min(n_clips - 1, round(p_idx * (n_clips - 1) / max(1, len(panels) - 1)))
                repaired_clips[slot]["slide"] = s_num
                repaired_clips[slot]["image"] = p.get("image", repaired_clips[slot]["image"])
                repaired_clips[slot]["slide_title"] = p.get("title") or f"Slide {s_num}"

    out = dict(fallback)
    out["clips"] = repaired_clips
    return out, len(raw_clips) == n_clips


def prepare_segment_metadata(
    av_data: dict,
    script: list[dict],
    board: list[dict],
    lang: str = "en",
    clip_s: float = DEFAULT_CLIP_S,
) -> list[dict]:
    """Combine av_mapping chunks, script text, and storyboard metadata into director inputs."""
    board_by_slide = {s.get("slide"): s for s in (board or []) if isinstance(s, dict)}
    metas: list[dict] = []
    for c in av_data.get("chunks", []):
        chunk_num = c.get("chunk", 1)
        s_idx = c.get("script_index", chunk_num - 1)
        seg_script = script[s_idx] if 0 <= s_idx < len(script) else {}

        raw_en = seg_script.get("text_en") or ""
        raw_hi = seg_script.get("text") or ""
        emotion = extract_emotion(raw_en or raw_hi)
        clean_en = strip_emotion_tags(raw_en).strip()
        clean_hi = strip_emotion_tags(raw_hi).strip()

        audio_block = c.get("audio") or {}
        lang_audio = audio_block.get(lang) or audio_block.get("en") or audio_block.get("hi") or {}
        dur_s = float(lang_audio.get("duration_s") or DEFAULT_DURATION_FALLBACK_S)
        n_clips = clip_count_for(dur_s, clip_s)

        en_parts = split_text_into_parts(clean_en, n_clips)
        hi_parts = split_text_into_parts(clean_hi, n_clips)

        panels: list[dict] = []
        for p in c.get("panels") or []:
            s_num = p.get("slide")
            b_info = board_by_slide.get(s_num) or {}
            panels.append({
                "slide": s_num,
                "image": p.get("image") or f"studio_images/slide_{s_num:02d}_final.jpg",
                "title": p.get("title") or b_info.get("title") or f"Slide {s_num}",
                "type": p.get("type") or b_info.get("type") or "scene",
                "on_slide_text": b_info.get("on_slide_text") or "",
                "characters": b_info.get("characters") or [],
                "location": b_info.get("location") or "",
                "muse_prompt": p.get("muse_prompt") or "",
            })

        metas.append({
            "chunk": chunk_num,
            "kind": c.get("kind", "narration"),
            "script_index": s_idx,
            "emotion": emotion,
            "duration_s": round(dur_s, 2),
            "clip_count": n_clips,
            "text_en": clean_en,
            "text_hi": clean_hi,
            "en_parts": en_parts,
            "hi_parts": hi_parts,
            "panels": panels,
        })
    return metas


def direct_batch(
    prompt_text: str,
    batch_metas: list[dict],
    prev_tail_clip: dict | None = None,
) -> list[dict] | None:
    """Call Muse to direct a batch of segments into 10-second Google Flow video prompts."""
    payload_segments = []
    for m in batch_metas:
        payload_segments.append({
            "chunk": m["chunk"],
            "kind": m["kind"],
            "emotion": m["emotion"],
            "duration_s": m["duration_s"],
            "clip_count": m["clip_count"],
            "text_en": m["text_en"],
            "suggested_narration_splits_en": m["en_parts"],
            "panels": m["panels"],
        })
    payload = {
        "previous_segment_last_clip": (
            {
                "slide": prev_tail_clip.get("slide"),
                "image": prev_tail_clip.get("image"),
                "view": prev_tail_clip.get("view"),
                "camera_motion": prev_tail_clip.get("camera_motion"),
            }
            if prev_tail_clip
            else None
        ),
        "segments": payload_segments,
    }
    body = (
        prompt_text
        + "\n\nSEGMENTS TO DIRECT (JSON):\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    messages = [{"role": "user", "content": body}]
    for _ in range(DIRECTOR_ATTEMPTS):
        raw = call_muse(messages, thinking="high", max_tokens=DIRECTOR_TOKENS)
        arr = extract_json_array(raw) if raw else None
        if isinstance(arr, list) and arr:
            return arr
    return None


def stamp_chapter_timeline(segments: list[dict]) -> int:
    """Stamp cumulative chapter timestamps and global clip indices across segments."""
    cursor_s = 0.0
    global_clip = 0
    for seg in segments:
        seg_start = round(cursor_s, 2)
        for c in seg.get("clips", []):
            global_clip += 1
            c["global_clip"] = global_clip
            c["chapter_start_s"] = round(seg_start + c["start_s"], 2)
            c["chapter_end_s"] = round(seg_start + c["end_s"], 2)
        cursor_s = round(seg_start + seg.get("duration_s", 0.0), 2)
        seg["chapter_start_s"] = seg_start
        seg["chapter_end_s"] = cursor_s
    return global_clip


def fmt_mmss(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    return f"{s // 60:02d}:{s % 60:02d}"


def render_markdown(plan: dict) -> str:
    """Render a clean copy-paste Markdown guide organized by segment and 10s part."""
    chapter = plan["chapter"]
    segments = plan["segments"]
    total_clips = sum(len(s.get("clips", [])) for s in segments)
    lines = [
        f"# Google Flow Video Prompts: `{chapter}`",
        "",
        f"- **Segments Covered**: {len(segments)} / {plan.get('total_chapter_segments', len(segments))}",
        f"- **Total ~{int(plan.get('clip_target_s', 10))}s Video Clips**: {total_clips}",
        f"- **Strategy**: `{plan.get('strategy', '')}`",
        "",
        "## How to Use in Google Flow (Veo)",
        "1. For each part below, check the **Use Image** line and select that slide from `studio_images/`.",
        "2. When **Flow Action** says `Start Frame: Reference Image`, start a new clip anchored to that slide image.",
        "3. When **Flow Action** says `Extend / End-Frame Bridge`, either click **Extend** on the previous clip in Scenebuilder or use the previous clip's saved end frame + the reference slide as an Ingredient so the transition is seamless.",
        "4. Copy-paste the **Google Flow Video Prompt** block into the prompt box.",
        "",
        "---",
        "",
    ]
    for seg in segments:
        c_num = seg["chunk"]
        dur = seg["duration_s"]
        n_clips = seg["clip_count"]
        slides_str = ", ".join(f"`{img}`" for img in seg.get("images", []))
        lines.append(
            f"## Segment {c_num:02d} ({seg['kind'].title()} | {dur:.1f}s -> {n_clips} x ~10s Videos)"
        )
        lines.append(f"- **Chapter Window**: `{fmt_mmss(seg.get('chapter_start_s', 0))} - {fmt_mmss(seg.get('chapter_end_s', dur))}`")
        lines.append(f"- **Assigned Reference Image(s)**: {slides_str}")
        lines.append(f"- **Full Segment Narration (EN)**: {seg.get('text_en', '')}")
        lines.append("")
        for clip in seg.get("clips", []):
            part = clip["part"]
            g_idx = clip.get("global_clip", part)
            lines.append(
                f"### Segment {c_num:02d} - Video {part} of {n_clips} "
                f"(Clip #{g_idx:03d} | {clip['start_s']:.1f}s - {clip['end_s']:.1f}s, {clip['duration_s']:.1f}s)"
            )
            lines.append(f"- **Use Image**: `{clip['image']}` (Slide {clip['slide']:02d}: *{clip.get('slide_title', '')}*)")
            lines.append(f"- **Flow Action**: `{clip.get('flow_mode', 'Start Frame: Reference Image')}`")
            lines.append(f"- **View & Camera Motion**: `{clip['view']} | {clip['camera_motion']}`")
            lines.append(f"- **Background Narration (EN)**: \"{clip['narration_en']}\"")
            lines.append(f"- **Background Narration (HI)**: \"{clip['narration_hi']}\"")
            lines.append(f"- **Transition Continuity**: {clip['transition_note']}")
            lines.append("- **Google Flow Video Prompt**:")
            lines.append("```text")
            lines.append(clip["video_prompt"])
            lines.append("```")
            lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines)


def render_html(plan: dict) -> str:
    """Render a self-contained HTML sheet with thumbnails and 1-click Copy Prompt buttons."""
    chapter = html.escape(plan["chapter"])
    segments = plan["segments"]
    total_clips = sum(len(s.get("clips", [])) for s in segments)
    cards_html: list[str] = []

    for seg in segments:
        c_num = seg["chunk"]
        dur = seg["duration_s"]
        n_clips = seg["clip_count"]
        clip_rows: list[str] = []
        for clip in seg.get("clips", []):
            part = clip["part"]
            g_idx = clip.get("global_clip", part)
            img_rel = html.escape(clip["image"])
            slide_title = html.escape(clip.get("slide_title") or f"Slide {clip['slide']}")
            view_str = html.escape(f"{clip['view']} | {clip['camera_motion']}")
            flow_mode = html.escape(clip.get("flow_mode") or "")
            narr_en = html.escape(clip.get("narration_en") or "")
            narr_hi = html.escape(clip.get("narration_hi") or "")
            trans_note = html.escape(clip.get("transition_note") or "")
            prompt_esc = html.escape(clip.get("video_prompt") or "")
            clip_id = f"seg{c_num:02d}_part{part:02d}"

            clip_rows.append(f"""
            <div class="clip-card" id="{clip_id}">
              <div class="clip-thumb">
                <a href="{img_rel}" target="_blank"><img src="{img_rel}" alt="Slide {clip['slide']:02d}" loading="lazy"></a>
                <div class="img-badge">Use: <code>{img_rel}</code></div>
                <div class="img-sub">Slide {clip['slide']:02d}: {slide_title}</div>
              </div>
              <div class="clip-body">
                <div class="clip-header">
                  <span class="part-badge">Segment {c_num:02d} &bull; Video {part}/{n_clips} (Clip #{g_idx:03d})</span>
                  <span class="time-badge">{clip['start_s']:.1f}s - {clip['end_s']:.1f}s ({clip['duration_s']:.1f}s)</span>
                  <span class="view-badge">{view_str}</span>
                  <span class="mode-badge">{flow_mode}</span>
                  <label class="done-toggle"><input type="checkbox" onchange="toggleDone('{clip_id}', this.checked)"> Generated</label>
                </div>
                <div class="narration-box">
                  <div><strong>Spoken Narration (EN):</strong> &ldquo;{narr_en}&rdquo;</div>
                  <div class="hi-line"><strong>HI:</strong> &ldquo;{narr_hi}&rdquo;</div>
                </div>
                <div class="transition-line"><strong>Transition / Continuity:</strong> {trans_note}</div>
                <div class="prompt-wrap">
                  <textarea id="prompt_{clip_id}" readonly>{prompt_esc}</textarea>
                  <button type="button" class="copy-btn" onclick="copyPrompt('prompt_{clip_id}', this)">Copy Prompt</button>
                </div>
              </div>
            </div>
            """)

        cards_html.append(f"""
        <section class="segment-block">
          <div class="segment-header">
            <h2>Segment {c_num:02d} ({html.escape(seg['kind'].title())}) &mdash; {dur:.1f}s &rarr; {n_clips} &times; 10s Videos</h2>
            <div class="seg-meta">Chapter Time: {fmt_mmss(seg.get('chapter_start_s', 0))} - {fmt_mmss(seg.get('chapter_end_s', dur))} | Emotion: <code>{html.escape(seg.get('emotion', 'narrative'))}</code></div>
            <p class="seg-full-text">{html.escape(seg.get('text_en', ''))}</p>
          </div>
          <div class="clips-list">
            {''.join(clip_rows)}
          </div>
        </section>
        """)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Google Flow Video Sheet - {chapter}</title>
<style>
  :root {{
    --bg: #0f141c;
    --panel: #18202c;
    --card: #1e2938;
    --border: #2e3d52;
    --text: #e6edf3;
    --muted: #9fb0c3;
    --accent: #38bdf8;
    --green: #22c55e;
    --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px 32px;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.5;
  }}
  header {{
    max-width: 1280px; margin: 0 auto 24px auto;
    padding: 20px 24px; background: var(--panel);
    border: 1px solid var(--border); border-radius: 12px;
  }}
  header h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
  header p {{ margin: 4px 0; color: var(--muted); font-size: 14px; }}
  .segment-block {{
    max-width: 1280px; margin: 0 auto 28px auto;
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px;
  }}
  .segment-header h2 {{ margin: 0 0 6px 0; font-size: 18px; color: var(--accent); }}
  .seg-meta {{ font-size: 13px; color: var(--muted); margin-bottom: 8px; }}
  .seg-full-text {{
    font-size: 13px; color: var(--muted);
    background: rgba(0,0,0,0.25); padding: 10px 12px;
    border-radius: 6px; margin: 0 0 16px 0;
  }}
  .clip-card {{
    display: grid; grid-template-columns: 280px 1fr; gap: 18px;
    background: var(--card); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px; margin-bottom: 14px;
    transition: opacity 0.2s ease, border-color 0.2s ease;
  }}
  .clip-card.done {{ opacity: 0.55; border-color: var(--green); }}
  .clip-thumb img {{
    width: 100%; border-radius: 6px; display: block;
    border: 1px solid var(--border);
  }}
  .img-badge {{
    margin-top: 8px; font-size: 12px; color: var(--amber);
    word-break: break-all;
  }}
  .img-sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
  .clip-header {{
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
    margin-bottom: 10px;
  }}
  .part-badge {{
    background: #1d4ed8; color: #fff; font-weight: 600;
    font-size: 12px; padding: 3px 9px; border-radius: 999px;
  }}
  .time-badge {{
    background: #334155; color: var(--text);
    font-size: 12px; padding: 3px 9px; border-radius: 999px;
  }}
  .view-badge {{
    background: #0f766e; color: #fff;
    font-size: 12px; padding: 3px 9px; border-radius: 999px;
  }}
  .mode-badge {{
    background: #4c1d95; color: #e9d5ff;
    font-size: 12px; padding: 3px 9px; border-radius: 999px;
  }}
  .done-toggle {{
    margin-left: auto; font-size: 12px; color: var(--muted); cursor: pointer;
  }}
  .narration-box {{
    background: rgba(15, 20, 28, 0.55); border-left: 3px solid var(--accent);
    padding: 8px 12px; border-radius: 4px; font-size: 13px; margin-bottom: 8px;
  }}
  .hi-line {{ color: var(--muted); font-size: 12px; margin-top: 4px; }}
  .transition-line {{ font-size: 12px; color: var(--muted); margin-bottom: 8px; }}
  .prompt-wrap {{ display: flex; gap: 10px; align-items: stretch; }}
  .prompt-wrap textarea {{
    flex: 1; min-height: 86px; resize: vertical;
    background: #0b0f17; color: #f8fafc; border: 1px solid var(--border);
    border-radius: 6px; padding: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px; line-height: 1.45;
  }}
  .copy-btn {{
    background: var(--green); color: #052e16; font-weight: 700;
    border: none; border-radius: 6px; padding: 0 18px; cursor: pointer;
    font-size: 13px; white-space: nowrap;
  }}
  .copy-btn:hover {{ filter: brightness(1.1); }}
</style>
</head>
<body>
<header>
  <h1>Google Flow (Veo) Video Director Sheet: {chapter}</h1>
  <p>Segments Directed: <strong>{len(segments)}</strong> | Total ~10s Video Clips: <strong>{total_clips}</strong> | Strategy: <code>{html.escape(plan.get('strategy', ''))}</code></p>
  <p>For each 10-second part: upload/select the listed reference image in Google Flow, follow the Flow Action badge (Start Frame vs Extend/End-Frame Bridge), and click <strong>Copy Prompt</strong>.</p>
</header>
{''.join(cards_html)}
<script>
function copyPrompt(id, btn) {{
  const el = document.getElementById(id);
  navigator.clipboard.writeText(el.value).then(() => {{
    const orig = btn.textContent;
    btn.textContent = "Copied!";
    setTimeout(() => {{ btn.textContent = orig; }}, 1400);
  }});
}}
function toggleDone(cardId, checked) {{
  const card = document.getElementById(cardId);
  if (card) card.classList.toggle("done", checked);
  try {{ localStorage.setItem("flow_done_" + cardId, checked ? "1" : "0"); }} catch (e) {{}}
}}
window.addEventListener("DOMContentLoaded", () => {{
  document.querySelectorAll(".clip-card").forEach(card => {{
    try {{
      if (localStorage.getItem("flow_done_" + card.id) === "1") {{
        card.classList.add("done");
        const cb = card.querySelector("input[type=checkbox]");
        if (cb) cb.checked = true;
      }}
    }} catch (e) {{}}
  }});
}});
</script>
</body>
</html>
"""


def run_flow_video_stage(
    myth_root: Path,
    chapter: str,
    segments_spec: str = "",
    clip_s: float = DEFAULT_CLIP_S,
    lang: str = "en",
    batch_size: int = BATCH_SIZE_DEFAULT,
    dry_run: bool = False,
    prompt_path: Path | None = None,
) -> int:
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    if not chapter_dir.is_dir():
        print(f"! flow-video: no chapter dir {chapter_dir}", file=sys.stderr)
        return 2

    av_path = chapter_dir / f"av_mapping_{chapter}.json"
    script_path = chapter_dir / f"script_{chapter}.json"
    board_path = chapter_dir / f"comic_storyboard_{chapter}.json"

    if not av_path.is_file():
        print(f"! flow-video: missing {av_path.name} (run av_map_stage.py first)", file=sys.stderr)
        return 2
    if not script_path.is_file():
        print(f"! flow-video: missing {script_path.name} (run bridge_stage.py first)", file=sys.stderr)
        return 2

    try:
        av_data = json.loads(av_path.read_text(encoding="utf-8"))
        script = json.loads(script_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(f"! flow-video: unreadable input JSON: {e}", file=sys.stderr)
        return 2

    board: list[dict] = []
    if board_path.is_file():
        try:
            board = json.loads(board_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            board = []

    all_metas = prepare_segment_metadata(av_data, script, board, lang=lang, clip_s=clip_s)
    if not all_metas:
        print(f"! flow-video: no chunks in {av_path.name}", file=sys.stderr)
        return 2

    selected_chunks = set(parse_segment_filter(segments_spec, len(all_metas)))
    target_metas = [m for m in all_metas if m["chunk"] in selected_chunks]
    if not target_metas:
        print(f"! flow-video: --segments {segments_spec!r} matched no chunks (1..{len(all_metas)})", file=sys.stderr)
        return 2

    p_file = prompt_path or PROMPT_FILE
    if not p_file.is_file():
        print(f"! flow-video: director prompt missing: {p_file}", file=sys.stderr)
        return 2
    prompt_text = p_file.read_text(encoding="utf-8")

    # Load existing plan if present so pilot runs can merge/update cleanly.
    plan_json_path = chapter_dir / f"flow_video_plan_{chapter}.json"
    existing_by_chunk: dict[int, dict] = {}
    if plan_json_path.is_file():
        try:
            old_plan = json.loads(plan_json_path.read_text(encoding="utf-8"))
            for s in old_plan.get("segments", []):
                if isinstance(s, dict) and isinstance(s.get("chunk"), int):
                    existing_by_chunk[s["chunk"]] = s
        except (json.JSONDecodeError, OSError):
            existing_by_chunk = {}

    directed_by_chunk: dict[int, dict] = dict(existing_by_chunk)
    llm_clean_count = 0
    fallback_count = 0
    prev_tail_clip: dict | None = None

    if dry_run:
        for m in target_metas:
            seg_plan = build_fallback_segment(m)
            directed_by_chunk[m["chunk"]] = seg_plan
            fallback_count += 1
        strategy = "deterministic-dry-run-v1"
    else:
        for b_start in range(0, len(target_metas), max(1, batch_size)):
            batch = target_metas[b_start : b_start + max(1, batch_size)]
            chunk_ids = [m["chunk"] for m in batch]
            print(
                f"-- flow-video: directing segments {chunk_ids} "
                f"({sum(m['clip_count'] for m in batch)} clips)...",
                file=sys.stderr,
                flush=True,
            )
            raw_arr = direct_batch(prompt_text, batch, prev_tail_clip=prev_tail_clip)
            raw_by_chunk: dict[int, dict] = {}
            if isinstance(raw_arr, list):
                for pos, item in enumerate(raw_arr):
                    if isinstance(item, dict):
                        c_id = item.get("chunk")
                        if isinstance(c_id, int):
                            raw_by_chunk[c_id] = item
                        elif pos < len(batch):
                            raw_by_chunk[batch[pos]["chunk"]] = item
            for m in batch:
                seg_plan, is_clean = validate_and_repair_segment(raw_by_chunk.get(m["chunk"]), m)
                directed_by_chunk[m["chunk"]] = seg_plan
                if is_clean:
                    llm_clean_count += 1
                else:
                    fallback_count += 1
                if seg_plan.get("clips"):
                    prev_tail_clip = seg_plan["clips"][-1]
        strategy = (
            f"llm-flow-director-v1 (clean={llm_clean_count}, repaired/fallback={fallback_count})"
        )

    ordered_segments = [
        directed_by_chunk[k] for k in sorted(directed_by_chunk.keys())
    ]
    total_clips = stamp_chapter_timeline(ordered_segments)

    plan_out = {
        "chapter": chapter,
        "strategy": strategy,
        "lang_timing_source": lang,
        "clip_target_s": clip_s,
        "total_chapter_segments": len(all_metas),
        "directed_segments_count": len(ordered_segments),
        "total_clips": total_clips,
        "segments": ordered_segments,
    }

    md_path = chapter_dir / f"flow_video_prompts_{chapter}.md"
    html_path = chapter_dir / f"flow_video_sheet_{chapter}.html"

    plan_json_path.write_text(json.dumps(plan_out, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(plan_out), encoding="utf-8")
    html_path.write_text(render_html(plan_out), encoding="utf-8")

    print(
        f"flow-video: {chapter}: {len(ordered_segments)}/{len(all_metas)} segments -> "
        f"{total_clips} clips ({strategy})\n"
        f"  json: {plan_json_path}\n"
        f"  md  : {md_path}\n"
        f"  html: {html_path}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="MythologyMuse Google Flow (Veo / Omni) video prompt generator"
    )
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", default="", help="Chapter ID, e.g. Book_1_Bala_Kanda_Chapter_1")
    ap.add_argument(
        "--segments",
        default="",
        help="Optional 1-based segment range/list to pilot or update (e.g. '1-3' or '1,2,7'); default is all",
    )
    ap.add_argument(
        "--clip-duration",
        type=float,
        default=DEFAULT_CLIP_S,
        help="Target duration in seconds per sub-clip (default: 10.0)",
    )
    ap.add_argument(
        "--lang",
        choices=("en", "hi"),
        default="en",
        help="Audio track timing reference (default: en)",
    )
    ap.add_argument(
        "--batch-size",
        type=int,
        default=BATCH_SIZE_DEFAULT,
        help="Segments per LLM director call (default: 3)",
    )
    ap.add_argument("--dry-run", action="store_true", help="No network calls; deterministic prompt generation")
    args = ap.parse_args(argv)

    if not args.chapter:
        print("nothing to do: give --chapter", file=sys.stderr)
        return 2
    if args.clip_duration <= 0 or args.clip_duration > 60:
        print(f"bad --clip-duration {args.clip_duration!r} (expected 1..60)", file=sys.stderr)
        return 2

    try:
        myth_root = resolve_mythology_root(args.mythology)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2

    return run_flow_video_stage(
        myth_root=myth_root,
        chapter=args.chapter,
        segments_spec=args.segments,
        clip_s=args.clip_duration,
        lang=args.lang,
        batch_size=args.batch_size,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
