#!/usr/bin/env python3
"""Chapter bundle assembly (read-only) + deterministic mock image placeholders.

Reads pipeline outputs for one chapter and returns a single JSON-able
bundle for the review UI. Never writes. Mock images are inline SVG strings
(no deps, no network, no spend) keyed by label so text<->image mapping can
be reviewed before any real Muse Image wiring.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

import image_gen as image_gen_mod

_EMOTION_TAIL_RE = re.compile(r"<([a-zA-Z0-9_-]{1,40})>\s*$")
_EMOTION_TAG_RE = re.compile(r"<[^>\n]{1,40}>")


def _load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _extract_emotion(text: str) -> str:
    """Return trailing emotion tag name without angle brackets, or empty string."""
    m = _EMOTION_TAIL_RE.search(text or "")
    return m.group(1) if m else ""


def _strip_tags(text: str) -> str:
    """Strip inline/trailing emotion tags and normalize whitespace."""
    return re.sub(r"\s+", " ", _EMOTION_TAG_RE.sub(" ", text or "")).strip()


def _read_qa_verdict(path: Path) -> str:
    """Return APPROVED or REJECTED from the final non-empty line of a QA file."""
    if not path.is_file():
        return ""
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return ""
    if lines and lines[-1] in ("APPROVED", "REJECTED"):
        return lines[-1]
    return ""


def _read_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return []


def _chunk_duration(am_entry: dict, av_entry: dict, lang: str) -> float | None:
    """Resolve chunk audio duration in seconds from audio_manifest or av_mapping."""
    am_lang = am_entry.get(lang)
    if isinstance(am_lang, dict) and isinstance(am_lang.get("duration_s"), (int, float)):
        return float(am_lang["duration_s"])
    av_audio = av_entry.get("audio")
    if isinstance(av_audio, dict):
        av_lang = av_audio.get(lang)
        if isinstance(av_lang, dict) and isinstance(av_lang.get("duration_s"), (int, float)):
            return float(av_lang["duration_s"])
    return None


def _narration_bundle(d: Path, chapter: str) -> dict:
    """Assemble read-only bilingual narration + reflection bundle for one chapter."""
    nar_raw = _load_json(d / f"narration_{chapter}.json", [])
    if not isinstance(nar_raw, list):
        nar_raw = []
    disc_raw = _load_json(d / f"discussion_{chapter}.json", [])
    if not isinstance(disc_raw, list):
        disc_raw = []
    scr_raw = _load_json(d / f"script_{chapter}.json", [])
    if not isinstance(scr_raw, list):
        scr_raw = []
    audio_man = _load_json(d / f"audio_manifest_{chapter}.json", {})
    av_map = _load_json(d / f"av_mapping_{chapter}.json", {})

    am_chunks = audio_man.get("chunks", []) if isinstance(audio_man, dict) else []
    am_by_idx = {
        int(c["index"]): c
        for c in (am_chunks if isinstance(am_chunks, list) else [])
        if isinstance(c, dict) and isinstance(c.get("index"), int)
    }
    av_chunks = av_map.get("chunks", []) if isinstance(av_map, dict) else []
    av_by_idx = {
        int(c["chunk"]): c
        for c in (av_chunks if isinstance(av_chunks, list) else [])
        if isinstance(c, dict) and isinstance(c.get("chunk"), int)
    }

    entries: list[tuple[str, dict]] = []
    if (nar_raw or disc_raw) and (not scr_raw or len(nar_raw) + len(disc_raw) == len(scr_raw)):
        entries = (
            [("narration", s) for s in nar_raw if isinstance(s, dict)]
            + [("discussion", s) for s in disc_raw if isinstance(s, dict)]
        )
    elif scr_raw:
        for idx, s in enumerate(scr_raw, 1):
            if not isinstance(s, dict):
                continue
            sec = av_by_idx.get(idx, {}).get("kind") or "narration"
            entries.append((sec, s))
    else:
        en_lines = _read_lines(d / f"english_narration_{chapter}.txt")
        hi_lines = _read_lines(d / f"hindi_narration_{chapter}.txt")
        for i in range(max(len(en_lines), len(hi_lines))):
            entries.append((
                "narration",
                {
                    "character": "",
                    "text_en": en_lines[i] if i < len(en_lines) else "",
                    "text": hi_lines[i] if i < len(hi_lines) else "",
                },
            ))

    segments = []
    for idx, (section, seg) in enumerate(entries, 1):
        raw_en = str(seg.get("text_en") or "")
        raw_hi = str(seg.get("text") or "")
        emotion = _extract_emotion(raw_en) or _extract_emotion(raw_hi)
        en_clean = _strip_tags(raw_en)
        hi_clean = _strip_tags(raw_hi)
        rel_en = f"audio_en/chunk_{idx:03d}.wav"
        rel_hi = f"audio_hi/chunk_{idx:03d}.wav"
        audio_en = rel_en if (d / rel_en).is_file() else ""
        audio_hi = rel_hi if (d / rel_hi).is_file() else ""
        am_entry = am_by_idx.get(idx, {})
        av_entry = av_by_idx.get(idx, {})
        dur_en = _chunk_duration(am_entry, av_entry, "en")
        dur_hi = _chunk_duration(am_entry, av_entry, "hi")
        raw_slides = av_entry.get("slides")
        slides = [int(x) for x in raw_slides if isinstance(x, int)] if isinstance(raw_slides, list) else []
        segments.append({
            "index": idx,
            "section": section,
            "character": str(seg.get("character") or ""),
            "emotion": emotion,
            "english": en_clean,
            "hindi": hi_clean,
            "slides": slides,
            "audio_en": audio_en,
            "audio_hi": audio_hi,
            "duration_en_s": dur_en,
            "duration_hi_s": dur_hi,
        })

    t_en = f"audio_track_{chapter}_en.wav"
    t_hi = f"audio_track_{chapter}_hi.wav"
    return {
        "total": len(segments),
        "narration_count": sum(1 for s in segments if s["section"] == "narration"),
        "discussion_count": sum(1 for s in segments if s["section"] == "discussion"),
        "en_words": sum(len(s["english"].split()) for s in segments),
        "hi_words": sum(len(s["hindi"].split()) for s in segments),
        "audio_en_count": sum(1 for s in segments if s["audio_en"]),
        "audio_hi_count": sum(1 for s in segments if s["audio_hi"]),
        "qa_narration": _read_qa_verdict(d / f"narration_qa_{chapter}.md"),
        "qa_discussion": _read_qa_verdict(d / f"discussion_qa_{chapter}.md"),
        "track_en": t_en if (d / t_en).is_file() else "",
        "track_hi": t_hi if (d / t_hi).is_file() else "",
        "segments": segments,
    }


def mock_svg(label: str, aspect: str, sub: str = "") -> str:
    w, h = (320, 180) if aspect == "16:9" else (180, 270)
    safe = html.escape(label[:42])
    sub = html.escape(sub[:60])
    return (
        f"<svg xmlns='http://www.w3.org/2000/svg' width='{w}' height='{h}' "
        f"viewBox='0 0 {w} {h}'><rect width='{w}' height='{h}' fill='#1d1a14'/>"
        f"<rect x='8' y='8' width='{w-16}' height='{h-16}' fill='none' "
        f"stroke='#b98a2f' stroke-width='2'/>"
        f"<text x='{w//2}' y='{h//2-8}' fill='#e8d9b0' font-size='13' "
        f"text-anchor='middle' font-family='Georgia,serif'>{safe}</text>"
        f"<text x='{w//2}' y='{h//2+12}' fill='#9c8a63' font-size='10' "
        f"text-anchor='middle' font-family='Georgia,serif'>{sub} {aspect} mock</text>"
        "</svg>"
    )


def list_chapters(outputs_dir: Path) -> list:
    if not outputs_dir.is_dir():
        return []
    return sorted(p.name for p in outputs_dir.iterdir() if p.is_dir())


def chapter_bundle(outputs_dir: Path, chapter: str) -> dict:
    d = outputs_dir / chapter
    board = _load_json(d / f"comic_storyboard_{chapter}.json", [])
    prompts = _load_json(d / f"comic_muse_prompts_{chapter}.json", [])
    hindi = _load_json(d / f"comic_storyboard_hindi_{chapter}.json", [])
    ev = _load_json(d / f"comic_eval_{chapter}.json", {})
    prog = _load_json(d / f"comic_progress_{chapter}.json", {})
    plan = _load_json(d / f"comic_render_plan_{chapter}.json", {})
    review = _load_json(d / f"studio_review_{chapter}.json", {})

    panel_log = _load_json(d / "studio_images" / "panel_log.json", [])
    panel_hist = {}
    if isinstance(panel_log, list):
        for e in panel_log:
            if isinstance(e, dict) and e.get("slide") is not None:
                panel_hist[int(e["slide"])] = e
    prompt_by_slide = {p.get("slide"): p for p in prompts if isinstance(p, dict)}
    hindi_by_slide = {h.get("slide"): h for h in hindi if isinstance(h, dict)}
    plan_slides = {s.get("slide"): s for s in plan.get("slides", [])
                   if isinstance(s, dict)} if isinstance(plan, dict) else {}
    roster_list = plan.get("roster", []) if isinstance(plan, dict) else []
    ref_by_name = {}
    for r in roster_list:
        if isinstance(r, dict):
            if r.get("flow_ref"):
                ref_by_name[str(r.get("name", "")).lower()] = r["flow_ref"]
                ref_by_name[str(r.get("flow_ref", "")).lower()] = r["flow_ref"]

    imgs = outputs_dir / chapter / "studio_images"  # read-only: no mkdir here
    def _subjects_with_refs(raw):
        out = []
        for s in raw or []:
            if isinstance(s, str):
                name, kind, sheet = s, "", ""
            else:
                name, kind = s.get("name", ""), s.get("kind", "")
                sheet = s.get("sheet", "") or ""
            ref = ""
            if sheet:
                # Per-slide look variant (e.g. exile Rama): readiness
                # resolves against the variant sheet while the staged
                # character name stays. An unknown variant fails closed
                # (missing) instead of silently rendering the base look.
                ref = ref_by_name.get(str(sheet).lower(), "")
            if not ref:
                ref = "" if sheet else ref_by_name.get(str(name).lower(), "")
            st = image_gen_mod.sheet_status(imgs, ref)
            sub = {"name": name, "kind": kind, "flow_ref": ref,
                   "sheet_state": st["state"],
                   "sheet_final": st["final"],
                   "sheet_candidates": st["candidates"],
                   # Junk entities (kind unknown, no flow_ref, e.g.
                   # "Kavya") can never resolve: no Generate button,
                   # excluded from missing counts and the panel gate.
                   "generatable": bool(ref)}
            if sheet:
                sub["sheet"] = sheet
            out.append(sub)
        return out

    slides = []
    for s in board:
        n = s.get("slide")
        pp = prompt_by_slide.get(n, {})
        hh = hindi_by_slide.get(n, {})
        ps = plan_slides.get(n, {})
        # Panel renders are stable files (slide_NN_candidate_*.jpg), so a
        # reload or a slide approval must resurface them like sheets.
        try:
            panel_cands = sorted(
                q.name for q in imgs.glob(f"slide_{int(n):02d}_candidate_*.jpg")
                if q.is_file())
        except (TypeError, ValueError):
            panel_cands = []
        _pf = image_gen_mod.panel_final(imgs, n)
        panel_final_name = _pf.name if _pf is not None else ""
        slides.append({
            "slide": n,
            "slide_label": s.get("slide_label", ""),
            "title": s.get("title", ""),
            "type": s.get("type", ""),
            "on_slide_text": s.get("on_slide_text", ""),
            "characters": s.get("characters", []),
            "location": s.get("location", ""),
            "rationale": s.get("rationale", ""),
            "muse_prompt": pp.get("muse_prompt", ""),
            "subjects": _subjects_with_refs(ps.get("subjects", [])),
            "panel_candidates": panel_cands,
            "panel_final": panel_final_name,
            "size": ps.get("size", ""),
            "panel_history": panel_hist.get(n),
            "hindi_text": hh.get("on_slide_text", ""),
            "mock_panel": mock_svg(s.get("slide_label", f"Slide {n}"), "16:9",
                                   s.get("title", "")),
        })

    roster = []
    for r in roster_list:
        if not isinstance(r, dict):
            continue
        ref = r.get("flow_ref", "")
        st = image_gen_mod.sheet_status(imgs, ref)
        roster.append({
            "name": r.get("name", ""),
            "flow_ref": ref,
            "kind": r.get("kind", ""),
            "image_prompt": r.get("image_prompt", ""),
            "sheet_state": st["state"],
            "sheet_final": st["final"],
            "sheet_candidates": st["candidates"],
            "mock_sheet": mock_svg(r.get("name", "?"), "2:3", r.get("kind", "")),
        })

    return {
        "chapter": chapter,
        "counts": {"board": len(board), "prompts": len(prompts),
                   "hindi": len(hindi), "roster": len(roster)},
        "eval_verdict": ev.get("verdict"),
        "eval_dry_run": ev.get("dry_run"),
        "manifest": prog,
        "roster": roster,
        "slides": slides,
        "review": review,
        "narration": _narration_bundle(d, chapter),
    }
