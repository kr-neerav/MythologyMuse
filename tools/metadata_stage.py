#!/usr/bin/env python3
"""MythologyMuse — upload-metadata stage (deterministic; no API calls).

Builds one copy-paste-ready metadata file per introduction/chapter:
``upload_metadata_<chapter>.json``. It holds everything needed to publish
the finished assets without re-reading the pipeline:

  youtube  — TWO separate monolingual uploads per chapter
             (``video_<ch>_en.mp4`` + ``video_<ch>_hi.mp4``), each with
             its own title, description, playlist, and timestamp chapters
             timed to its own narration track.
  spotify  — TWO separate monolingual podcast shows under one Spotify for
             Creators login (``Katha & Clarity (English)`` and
             ``Katha & Clarity (हिंदी)``). Upload the chapter ``.mp4``
             natively on Spotify for video + background audio; Spotify's
             auto-generated RSS feeds distribute audio to Amazon Music
             (Audible) and Apple Podcasts.

Separate-feed rule: YouTube gets one monolingual upload per language into
separate Podcast Playlists on the ``Katha & Clarity`` channel; podcast apps
get two separate language feeds so auto-play and language discovery stay
clean. Both languages' copy is therefore always generated.

Reads (under <mythology>/outputs/<chapter>/, all optional except script):
    script_<chapter>.json                  (required: segment texts)
    audio_manifest_<chapter>.json          (optional: per-chunk durations)
    video_manifest_<chapter>.json          (optional: confirms video builds)
Writes:
    upload_metadata_<chapter>.json
    upload_copy_<chapter>.txt               (paste-ready YouTube + Spotify copy)

Usage:
    python3 tools/metadata_stage.py --chapter Book_0_Introduction
    python3 tools/metadata_stage.py --chapter Book_1_Bala_Kanda_Chapter_1

Exit: 0 wrote file (limits valid), 2 bad invocation / missing script.
Limits (YouTube upload page; Spotify for Creators Details page):
    youtube title <= 100 chars, description <= 5000 chars,
    tags joined <= 500 chars.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_client import assert_inside, resolve_mythology_root  # noqa: E402

YT_TITLE_MAX = 100
YT_DESC_MAX = 5000
YT_TAGS_MAX = 500
YT_SHORT_MAX_S = 180.0

SERIES_EN = "Katha & Clarity"
SERIES_HI = "Katha & Clarity (हिंदी)"
SHOW_EN = "Katha & Clarity (English)"
SHOW_HI = "Katha & Clarity (हिंदी)"
NARRATOR = "Kavya"
CATEGORY = "Education"
PLAYLIST_EN = "Ramayana — Katha & Clarity (English)"
PLAYLIST_HI = "रामायण — Katha & Clarity (हिंदी)"
PLAYLIST_SHORTS_EN = "Ramayana Shorts — Katha & Clarity (English)"
PLAYLIST_SHORTS_HI = "रामायण शॉर्ट्स — Katha & Clarity (हिंदी)"
SHORTS_BASE_TAGS = [
    "shorts", "youtube shorts", "ramayana shorts", "ramayana", "ramayan",
    "valmiki ramayana", "dharma", "life lessons", "indian philosophy",
    "hindu mythology", "kavya narration", "katha and clarity",
]
MUSIC_CREDIT = (
    'Background music: "Meditation Impromptu 01" by Kevin MacLeod '
    "(incompetech.com) — Licensed under CC-BY 4.0: "
    "https://creativecommons.org/licenses/by/4.0/"
)
SOURCE_CREDIT_EN = (
    "Based on Manmatha Nath Dutt's prose Ramayana "
    "(Valmiki text via Project Gutenberg); structure, order and "
    "completeness kept, language simplified."
)
SOURCE_CREDIT_HI = (
    "आधार: मनमथा नाथ दत्त का गद्य-रामायण "
    "(प्रोजेक्ट गुटेनबर्ग के वाल्मीकि-पाठ पर); मूल संरचना, क्रम और "
    "पूर्णता ज्यों की त्यों, भाषा सरल-आधुनिक।"
)
FORMAT_EN = (
    "Each episode has two parts: Kavya narrates the tale, then pauses "
    "for reflective questions that connect it to today's decisions and "
    "relationships. Told in simple Hindi with a full English rendering."
)
FORMAT_HI = (
    "हर कड़ी दो भागों में: पहले काव्या कथा सुनाती हैं, फिर ठहरकर "
    "चिंतन-प्रश्नों पर विचार होता है जो कथा को आज के निर्णयों और "
    "संबंधों से जोड़ते हैं। सरल-आधुनिक हिंदी में, हर पंक्ति के सहज "
    "अंग्रेज़ी रूप के साथ।"
)

# Hand-locked per-chapter topics. Unknown future chapters fall back to a
# templated topic derived from the book/chapter numbers (see _fallback_info).
CHAPTER_INFO: dict[str, dict[str, str]] = {
    "Book_0_Introduction": {
        "topic_en": "Intro — Beginning the Ramayana Journey",
        "topic_hi": "परिचय — रामायण यात्रा का शुभारंभ",
        "blurb_en": (
            "Kavya opens the journey: what the Ramayana is, why Dutt's "
            "translation grounds every episode, how each tale pairs story "
            "with reflection, and how first-time listeners should begin."
        ),
        "blurb_hi": (
            "काव्या यात्रा का शुभारंभ करती हैं: रामायण क्या है, हर कड़ी "
            "दत्त के अनुवाद पर क्यों टिकी है, हर कथा के साथ चिंतन-प्रश्न "
            "क्यों हैं, और पहली बार सुनने वाला श्रोता शुरुआत कैसे करे।"
        ),
    },
    "Book_1_Bala_Kanda_Chapter_1": {
        "topic_en": "Who Is the Complete Man? Valmiki Questions Narada",
        "topic_hi": "पूर्ण पुरुष कौन है? वाल्मीकि का नारद से प्रश्न",
        "blurb_en": (
            "Valmiki asks Narada who in this age is full of dharma, truth "
            "and compassion; Narada answers with Rama's brief tale, the "
            "epic's executive summary."
        ),
        "blurb_hi": (
            "वाल्मीकि नारद से पूछते हैं — इस युग में धर्म, सत्य और करुणा "
            "से भरा पूर्ण पुरुष कौन है; नारद राम की संक्षिप्त कथा सुनाते "
            "हैं, महाकाव्य का कार्यकारी सारांश।"
        ),
    },
    "Book_1_Bala_Kanda_Chapter_2": {
        "topic_en": "The Curse That Became Compassion — Birth of the Shloka",
        "topic_hi": "शाप से करुणा तक — श्लोक का जन्म",
        "blurb_en": (
            "Grief over the slain krauncha bursts from Valmiki as the first "
            "shloka; Brahma turns the wound into work and orders the Rama "
            "tale sung."
        ),
        "blurb_hi": (
            "क्रौंच-वध के शोक से वाल्मीकि के मुख से पहला श्लोक फूटता है; "
            "ब्रह्मा घाव को कार्य में बदलकर राम-कथा गाने का आदेश देते हैं।"
        ),
    },
    "Book_1_Bala_Kanda_Chapter_3": {
        "topic_en": "Seeing the Tale in Yoga — Facing East",
        "topic_hi": "योग में कथा-दर्शन — पूर्वाभिमुख ध्यान",
        "blurb_en": (
            "What Narada told, Valmiki now beholds: seated facing east, he "
            "sees the whole tale in yoga — and honestly keeps even Sita's "
            "renunciation after victory."
        ),
        "blurb_hi": (
            "नारद ने जो सुनाया, वाल्मीकि उसे योग में देखते हैं — पूर्व "
            "दिशा में बैठकर संपूर्ण कथा का दर्शन; विजय के बाद सीता-त्याग "
            "सहित सत्य ज्यों का त्यों।"
        ),
    },
    "Book_1_Bala_Kanda_Chapter_4": {
        "topic_en": "Kush and Lav Learn the Vedas, Then Sing Rama",
        "topic_hi": "कुश-लव: पहले वेद-बोध, फिर राम-कथा का गान",
        "blurb_en": (
            "Valmiki first wakes Kush and Lav to the meaning of the Vedas, "
            "then gives them the sweet Rama tale they will sing in Rama's "
            "own court."
        ),
        "blurb_hi": (
            "वाल्मीकि पहले कुश-लव को वेदों के अर्थ से जगाते हैं, फिर मधुर "
            "राम-कथा सौंपते हैं जिसे वे राम के ही दरबार में गाएँगे।"
        ),
    },
    "Book_1_Bala_Kanda_Chapter_5": {
        "topic_en": "Kings Before Rama — Lineage as Restraint",
        "topic_hi": "राम से पहले राजा — संयम ही सभ्यता",
        "blurb_en": (
            "Before Rama is born, the tale sings bygone kings — Prajapati, "
            "Ikshvaku, Sagara: lineage as measure, where might that spares "
            "the hidden and the fleeing defines civilization."
        ),
        "blurb_hi": (
            "राम के जन्म से पहले बीते राजाओं का गान — प्रजापति, इक्ष्वाकु, "
            "सगर: वंशावली ही मापदंड, जहाँ छिपे और भागते पर वार न करने वाला "
            "संयम सभ्यता को परिभाषित करता है।"
        ),
    },
    "Book_1_Bala_Kanda_Chapter_6": {
        "topic_en": "The City Before the Hero — Ayodhya Described",
        "topic_hi": "नायक से पहले नगरी — अयोध्या का वर्णन",
        "blurb_en": (
            "Before Rama himself, Valmiki describes Ayodhya in full — the "
            "city of dharma whose adornment and order prefigure its king."
        ),
        "blurb_hi": (
            "राम से पहले वाल्मीकि अयोध्या का पूर्ण वर्णन करते हैं — धर्म "
            "की नगरी, जिसकी शोभा और व्यवस्था अपने राजा का पूर्वाभास देती है।"
        ),
    },
}

BASE_TAGS = [
    "ramayana", "ramayan", "ramayan katha", "ramayana hindi",
    "ramayana english", "bala kanda", "valmiki ramayana",
    "manmatha nath dutt", "kavya narration", "hindu mythology",
    "indian mythology podcast", "dharma", "ram katha hindi",
    "katha and clarity",
]


def _chapter_numbers(chapter: str) -> tuple[int, int, str]:
    """Return (season, episode, kind) without the strict Chapter_M parser.

    kind is 'intro' for Book_N_Introduction, else 'chapter'.
    """
    m = re.fullmatch(r"(Book_\d+_.+?)(?:_Chapter_(\d+))?", chapter)
    if not m:
        raise SystemExit(f"bad chapter id: {chapter!r}")
    book = m.group(1)
    season_m = re.match(r"Book_(\d+)_", book)
    season = int(season_m.group(1)) if season_m else 0
    if m.group(2) is not None:
        return season, int(m.group(2)), "chapter"
    return season, 0, "intro"


def _fallback_info(chapter: str) -> dict[str, str]:
    season, episode, kind = _chapter_numbers(chapter)
    label = f"S{season}E{episode}" if kind == "chapter" else "Introduction"
    return {
        "topic_en": f"{label} — Ramayana narration with reflection",
        "topic_hi": f"{label} — चिंतन सहित रामायण कथा",
        "blurb_en": (
            f"Kavya narrates {chapter} in simple Hindi with a full English "
            "rendering, then reflects on its choices for today's life."
        ),
        "blurb_hi": (
            f"काव्या {chapter} सरल हिंदी में सुनाती हैं, हर पंक्ति के सहज "
            "अंग्रेज़ी रूप के साथ, फिर उसके निर्णयों पर चिंतन होता है।"
        ),
    }


def _mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _clean_caption_snippet(text: str, max_chars: int = 58, max_words: int = 8) -> str:
    """Short, clean chapter heading snippet without tags, newlines, or mid-word cuts."""
    clean = re.sub(r"\s*<[^>]+>\s*", " ", text or "")
    clean = re.sub(r"\s+", " ", clean).strip().strip('"\'“”‘’')
    if not clean:
        return ""
    # Prefer the first sentence or clause if concise.
    first_sent = re.split(r"(?<=[.!?।])\s+", clean, maxsplit=1)[0].strip()
    if 8 <= len(first_sent) <= max_chars:
        return first_sent
    words = clean.split()
    out_words: list[str] = []
    for w in words[:max_words]:
        cand = " ".join(out_words + [w])
        if out_words and len(cand) > max_chars:
            break
        out_words.append(w)
    out = " ".join(out_words).rstrip(",;:-—")
    if len(words) > len(out_words):
        out += "..."
    return out


def _load_json_opt(path: Path) -> object | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _load_slide_chapter_labels(chapter_dir: Path, chapter: str) -> dict[int, dict]:
    """Load EN/HI slide titles & reflection questions from storyboard + variation plan."""
    labels: dict[int, dict] = {}
    sb = _load_json_opt(chapter_dir / f"comic_storyboard_{chapter}.json")
    if isinstance(sb, list):
        for row in sb:
            if isinstance(row, dict) and row.get("slide") is not None:
                try:
                    sn = int(row["slide"])
                except (TypeError, ValueError):
                    continue
                labels[sn] = {
                    "type": str(row.get("type") or "scene").strip().lower(),
                    "title_en": str(row.get("title") or "").strip(),
                    "question_en": str(row.get("question") or "").strip(),
                    "answer_en": str(row.get("answer") or "").strip(),
                    "text_en": str(row.get("on_slide_text") or "").strip(),
                    "title_hi": "",
                    "question_hi": "",
                    "answer_hi": "",
                    "text_hi": "",
                }
    sbh = _load_json_opt(chapter_dir / f"comic_storyboard_hindi_{chapter}.json")
    if isinstance(sbh, list):
        for row in sbh:
            if isinstance(row, dict) and row.get("slide") is not None:
                try:
                    sn = int(row["slide"])
                except (TypeError, ValueError):
                    continue
                cur = labels.setdefault(sn, {
                    "type": str(row.get("type") or "scene").strip().lower(),
                    "title_en": str(row.get("title") or "").strip(),
                    "question_en": "",
                    "answer_en": "",
                    "text_en": "",
                    "title_hi": "",
                    "question_hi": "",
                    "answer_hi": "",
                    "text_hi": "",
                })
                cur["question_hi"] = str(row.get("question") or "").strip()
                cur["answer_hi"] = str(row.get("answer") or "").strip()
                cur["text_hi"] = str(row.get("on_slide_text") or "").strip()
    vp = _load_json_opt(chapter_dir / f"variation_plan_{chapter}.json")
    if isinstance(vp, dict) and isinstance(vp.get("slides"), dict):
        for skey, srec in vp["slides"].items():
            if not isinstance(srec, dict):
                continue
            try:
                sn = int(skey)
            except (TypeError, ValueError):
                continue
            cur = labels.setdefault(sn, {
                "type": str(srec.get("type") or "scene").strip().lower(),
                "title_en": "",
                "question_en": "",
                "text_en": "",
                "title_hi": "",
                "question_hi": "",
                "text_hi": "",
            })
            if not cur["title_en"] and srec.get("title"):
                cur["title_en"] = str(srec["title"]).strip()
    av = _load_json_opt(chapter_dir / f"av_mapping_{chapter}.json")
    if isinstance(av, dict):
        for ch_row in av.get("chunks") or []:
            if not isinstance(ch_row, dict):
                continue
            for p in ch_row.get("panels") or []:
                if isinstance(p, dict) and isinstance(p.get("slide"), int):
                    sn = int(p["slide"])
                    cur = labels.setdefault(sn, {
                        "type": "insight" if ch_row.get("kind") == "discussion" else "scene",
                        "title_en": "",
                        "question_en": "",
                        "text_en": "",
                        "title_hi": "",
                        "question_hi": "",
                        "text_hi": "",
                    })
                    if not cur["title_en"] and p.get("title"):
                        cur["title_en"] = str(p["title"]).strip()
    return labels


def _format_beat_titles(
    *,
    kind: str,
    slide: int | None,
    script_index: int | None,
    script: list[dict],
    slide_labels: dict[int, dict],
) -> tuple[str, str]:
    """Return `(title_en, title_hi)` for one YouTube chapter beat."""
    seg = script[script_index] if (script_index is not None and 0 <= script_index < len(script)) else {}
    sl = slide_labels.get(slide) if slide is not None else None
    is_refl = (kind == "discussion") or (sl is not None and sl.get("type") == "insight")

    if is_refl:
        en_base = (sl or {}).get("title_en") or _clean_caption_snippet(
            (sl or {}).get("question_en") or seg.get("text_en", ""), max_chars=56, max_words=9
        )
        hi_q = (sl or {}).get("question_hi") or ""
        if not hi_q:
            raw_hi = re.sub(r"\s*<[^>]+>\s*", " ", seg.get("text", "")).strip()
            q_pos = raw_hi.find("?")
            hi_q = raw_hi[: q_pos + 1].strip() if q_pos != -1 else raw_hi
        hi_base = _clean_caption_snippet(hi_q, max_chars=62, max_words=10)
        en_title = f"Reflection: {en_base}" if en_base else "Reflection"
        hi_title = f"चिंतन: {hi_base}" if hi_base else "चिंतन"
        return en_title, hi_title

    en_title = (sl or {}).get("title_en") or _clean_caption_snippet(
        seg.get("text_en", ""), max_chars=56, max_words=8
    )
    hi_src = (sl or {}).get("text_hi") or seg.get("text", "")
    hi_title = _clean_caption_snippet(hi_src, max_chars=54, max_words=8)
    part_n = (script_index + 1) if script_index is not None else (slide or 1)
    return en_title or f"Part {part_n}", hi_title or f"भाग {part_n}"


def _normalize_youtube_chapters(
    raw_beats: list[dict],
    total_dur_s: float,
    *,
    min_gap_s: int = 10,
) -> list[dict]:
    """Enforce YouTube chapter compliance: start at 00:00, dedup, >=10s spacing."""
    if not raw_beats:
        return []
    enforce_gap = total_dur_s >= 30.0
    out: list[dict] = []
    seen_last_key: tuple | None = None
    for idx, b in enumerate(raw_beats):
        sec = 0 if idx == 0 else max(0, int(round(float(b["start_s"]))))
        key = (b.get("kind"), b.get("slide"), b.get("title_en"))
        if key == seen_last_key:
            continue
        seen_last_key = key
        row = {
            "start_s": sec,
            "start": _mmss(sec),
            "kind": b.get("kind") or "narration",
            "slide": b.get("slide"),
            "title_en": b["title_en"],
            "title_hi": b["title_hi"],
        }
        if not out:
            row["start_s"] = 0
            row["start"] = "00:00"
            out.append(row)
            continue
        gap = sec - out[-1]["start_s"]
        if enforce_gap and gap < min_gap_s:
            # Never lose the start of Reflection to a short narration tail right before it.
            if (
                row["kind"] == "discussion"
                and out[-1]["kind"] != "discussion"
                and len(out) > 1
                and (sec - out[-2]["start_s"]) >= min_gap_s
            ):
                out[-1] = row
            continue
        if not enforce_gap and sec <= out[-1]["start_s"]:
            continue
        out.append(row)
    return out


def _extract_timed_chapters_for_lang(
    chapter_dir: Path,
    chapter: str,
    lang: str,
    script: list[dict],
    slide_labels: dict[int, dict],
) -> tuple[list[dict], float | None, str]:
    """Derive exact YouTube chapter markers for `lang` from video_manifest -> variation_plan -> audio_manifest.

    Returns `(chapters, total_duration_s, timing_source)`.
    """
    n_seg = len(script)
    if n_seg <= 0:
        return [], None, "none"

    # 1. Highest authority: rendered/planned video_manifest_<chapter>.json timeline.
    vman = _load_json_opt(chapter_dir / f"video_manifest_{chapter}.json")
    if isinstance(vman, dict) and isinstance(vman.get("videos"), dict):
        vent = vman["videos"].get(lang)
        if isinstance(vent, dict):
            segs = [s for s in (vent.get("segments") or []) if isinstance(s, dict)]
            s_idxs = {
                int(s["script_index"])
                for s in segs
                if isinstance(s.get("script_index"), int)
            }
            if segs and len(s_idxs) == n_seg:
                raw_beats: list[dict] = []
                last_marker: tuple[str, int | None] | None = None
                for seg in segs:
                    if seg.get("is_flashback"):
                        continue
                    kind = str(seg.get("kind") or "narration").strip().lower()
                    sn = seg.get("slide") if isinstance(seg.get("slide"), int) else None
                    si = seg.get("script_index") if isinstance(seg.get("script_index"), int) else None
                    marker = (kind, sn if sn is not None else si)
                    if marker == last_marker:
                        continue
                    last_marker = marker
                    t_en, t_hi = _format_beat_titles(
                        kind=kind, slide=sn, script_index=si,
                        script=script, slide_labels=slide_labels,
                    )
                    raw_beats.append({
                        "start_s": float(seg.get("start_s") or 0.0),
                        "kind": kind,
                        "slide": sn,
                        "title_en": t_en,
                        "title_hi": t_hi,
                    })
                tot = float(vent.get("video_total_s") or vent.get("audio_total_s") or 0.0)
                if tot <= 0.0 and segs:
                    tot = float(segs[-1].get("end_s") or 0.0)
                chapters = _normalize_youtube_chapters(raw_beats, tot)
                return chapters, (round(tot, 1) if tot > 0 else None), "video_manifest"

    # 2. Second authority: variation_plan_<chapter>.json pause-snapped chapter timeline.
    vplan = _load_json_opt(chapter_dir / f"variation_plan_{chapter}.json")
    if isinstance(vplan, dict) and isinstance(vplan.get("chunks"), list):
        vp_chunks = vplan["chunks"]
        if len(vp_chunks) == n_seg:
            raw_beats = []
            last_marker = None
            tot = float(((vplan.get("audio") or {}).get(f"chapter_total_{lang}_s")) or 0.0)
            cursor = 0.0
            valid_vp = True
            for c in vp_chunks:
                if not isinstance(c, dict):
                    valid_vp = False
                    break
                dur = float(c.get(f"duration_{lang}_s") or 0.0)
                if dur <= 0.0:
                    valid_vp = False
                    break
                kind = str(c.get("kind") or "narration").strip().lower()
                si = int(c.get("script_index", int(c.get("chunk", 1)) - 1))
                cues = [q for q in (c.get("cues") or []) if isinstance(q, dict) and not q.get("is_flashback")]
                if cues:
                    for q in cues:
                        sn = int(q["slide"]) if q.get("slide") is not None else None
                        lt = q.get(lang) if isinstance(q.get(lang), dict) else {}
                        st = float(lt.get("chapter_start_s", cursor + float(lt.get("start_s") or 0.0)))
                        marker = (kind, sn if sn is not None else si)
                        if marker == last_marker:
                            continue
                        last_marker = marker
                        t_en, t_hi = _format_beat_titles(
                            kind=kind, slide=sn, script_index=si,
                            script=script, slide_labels=slide_labels,
                        )
                        raw_beats.append({
                            "start_s": st,
                            "kind": kind,
                            "slide": sn,
                            "title_en": t_en,
                            "title_hi": t_hi,
                        })
                else:
                    c_slides = c.get("slides") or []
                    sn = int(c_slides[0]) if c_slides else None
                    marker = (kind, sn if sn is not None else si)
                    if marker != last_marker:
                        last_marker = marker
                        t_en, t_hi = _format_beat_titles(
                            kind=kind, slide=sn, script_index=si,
                            script=script, slide_labels=slide_labels,
                        )
                        raw_beats.append({
                            "start_s": cursor,
                            "kind": kind,
                            "slide": sn,
                            "title_en": t_en,
                            "title_hi": t_hi,
                        })
                cursor += dur
            if valid_vp and raw_beats:
                tot = tot if tot > 0 else cursor
                chapters = _normalize_youtube_chapters(raw_beats, tot)
                return chapters, round(tot, 1), "variation_plan"

    # 3. Third authority: audio_manifest_<chapter>.json (+ av_mapping slide titles if present).
    aman = _load_json_opt(chapter_dir / f"audio_manifest_{chapter}.json")
    if isinstance(aman, dict) and isinstance(aman.get("chunks"), list):
        am_chunks = aman["chunks"]
        durs: list[float] = []
        for c in am_chunks:
            if isinstance(c, dict) and isinstance(c.get(lang), dict):
                d = c[lang].get("duration_s")
                if isinstance(d, (int, float)) and d > 0:
                    durs.append(float(d))
        tot_s = round(sum(durs), 1) if durs else None
        if len(durs) != n_seg:
            # Stale manifest: keep duration measurement, drop chapter timestamps.
            return [], tot_s, "stale_audio_manifest"

        av = _load_json_opt(chapter_dir / f"av_mapping_{chapter}.json")
        av_by_si: dict[int, dict] = {}
        if isinstance(av, dict):
            for c in av.get("chunks") or []:
                if isinstance(c, dict) and isinstance(c.get("script_index"), int):
                    av_by_si[int(c["script_index"])] = c

        raw_beats = []
        last_marker = None
        t = 0.0
        for i, dur in enumerate(durs):
            av_c = av_by_si.get(i) or {}
            kind = str(av_c.get("kind") or "narration").strip().lower()
            panels = [p for p in (av_c.get("panels") or []) if isinstance(p, dict)]
            if panels and len(panels) > 1:
                weights = [
                    float(p["share"]) if isinstance(p.get("share"), (int, float)) and p["share"] > 0 else 1.0
                    for p in panels
                ]
                wsum = sum(weights) or float(len(panels))
                sub_t = t
                for p, w in zip(panels, weights):
                    sn = int(p["slide"]) if isinstance(p.get("slide"), int) else None
                    marker = (kind, sn if sn is not None else i)
                    if marker != last_marker:
                        last_marker = marker
                        t_en, t_hi = _format_beat_titles(
                            kind=kind, slide=sn, script_index=i,
                            script=script, slide_labels=slide_labels,
                        )
                        raw_beats.append({
                            "start_s": sub_t,
                            "kind": kind,
                            "slide": sn,
                            "title_en": t_en,
                            "title_hi": t_hi,
                        })
                    sub_t += dur * (w / wsum)
            else:
                c_slides = av_c.get("slides") or []
                sn = int(c_slides[0]) if c_slides else None
                marker = (kind, sn if sn is not None else i)
                if marker != last_marker:
                    last_marker = marker
                    t_en, t_hi = _format_beat_titles(
                        kind=kind, slide=sn, script_index=i,
                        script=script, slide_labels=slide_labels,
                    )
                    raw_beats.append({
                        "start_s": t,
                        "kind": kind,
                        "slide": sn,
                        "title_en": t_en,
                        "title_hi": t_hi,
                    })
            t += dur
        chapters = _normalize_youtube_chapters(raw_beats, t)
        return chapters, tot_s, "audio_manifest"

    return [], None, "none"


def _fit_chapter_lines_to_limit(
    chapters: list[dict],
    title_key: str,
    base_len: int,
    max_desc_chars: int = YT_DESC_MAX,
) -> tuple[list[dict], str]:
    """Keep chapter lines inside YouTube's 5000-char description limit."""
    if not chapters:
        return [], ""
    picked = list(chapters)
    while True:
        lines = "\n".join(f"{r['start']} {r[title_key]}" for r in picked)
        if base_len + len(lines) + 20 <= max_desc_chars or len(picked) <= 4:
            return picked, lines
        # Thin every second non-reflection middle beat first, preserving 00:00 and all reflections.
        narr_mid = [
            i for i in range(1, len(picked))
            if picked[i].get("kind") != "discussion"
        ]
        if not narr_mid:
            # Last resort: shorten titles slightly.
            picked = [
                {**r, title_key: r[title_key][:45].rstrip() + ("..." if len(r[title_key]) > 45 else "")}
                for r in picked
            ]
            lines = "\n".join(f"{r['start']} {r[title_key]}" for r in picked)
            return picked, lines
        drop = set(narr_mid[1::2] or [narr_mid[-1]])
        picked = [r for i, r in enumerate(picked) if i not in drop]


def _segment_chapters(script: list[dict], durations: list[float] | None,
                      info: dict[str, str]) -> list[dict]:
    """Legacy fallback YouTube timestamp chapters: one per script segment when timed."""
    if not durations or len(durations) != len(script):
        return []
    rows: list[dict] = []
    t = 0.0
    for i, seg in enumerate(script):
        en = re.sub(r"\s*<[^>]+>\s*", "", seg.get("text_en", "")).strip()
        hi = re.sub(r"\s*<[^>]+>\s*", "", seg.get("text", "")).strip()
        en_words = en.split()
        hi_words = hi.split()
        en_short = " ".join(en_words[:7]) + ("…" if len(en_words) > 7 else "")
        hi_short = " ".join(hi_words[:7]) + ("…" if len(hi_words) > 7 else "")
        rows.append({"start": _mmss(t),
                     "title_en": en_short or f"Part {i + 1}",
                     "title_hi": hi_short or f"भाग {i + 1}"})
        t += durations[i]
    return rows


def _check_limits(yt_title: str, yt_desc: str, tags: list[str]) -> dict:
    return {
        "youtube_title_chars": len(yt_title),
        "youtube_title_ok": len(yt_title) <= YT_TITLE_MAX,
        "youtube_description_chars": len(yt_desc),
        "youtube_description_ok": len(yt_desc) <= YT_DESC_MAX,
        "youtube_tags_chars": len(",".join(tags)),
        "youtube_tags_ok": len(",".join(tags)) <= YT_TAGS_MAX,
    }


def _load_chapter_info(chapter_dir: Path, chapter: str) -> dict[str, str]:
    """Resolve chapter copy: hand-locked CHAPTER_INFO -> chapter_info_<ch>.json -> fallback."""
    if chapter in CHAPTER_INFO:
        return CHAPTER_INFO[chapter]
    info_path = chapter_dir / f"chapter_info_{chapter}.json"
    if info_path.is_file():
        try:
            raw = json.loads(info_path.read_text(encoding="utf-8"))
            req = ("topic_en", "topic_hi", "blurb_en", "blurb_hi")
            if isinstance(raw, dict) and all(
                isinstance(raw.get(k), str) and raw[k].strip() for k in req
            ):
                return {k: raw[k].strip() for k in req}
        except (json.JSONDecodeError, OSError):
            pass
    return _fallback_info(chapter)


def _resolve_music_credit(chapter_dir: Path, chapter: str, lang: str) -> str:
    """Return CC-BY music attribution only if the chapter video uses that track."""
    vpath = chapter_dir / f"video_manifest_{chapter}.json"
    if not vpath.is_file():
        return ""
    try:
        vman = json.loads(vpath.read_text(encoding="utf-8"))
        videos = vman.get("videos", {}) if isinstance(vman, dict) else {}
    except (json.JSONDecodeError, OSError):
        return ""
    entry = videos.get(lang) or videos.get("dual")
    if not isinstance(entry, dict):
        for cand in videos.values():
            if isinstance(cand, dict) and cand.get("music"):
                entry = cand
                break
    music = entry.get("music") if isinstance(entry, dict) else None
    mfile = str(music.get("file", "")) if isinstance(music, dict) else ""
    rbed = music.get("reflection_bed") if isinstance(music, dict) else None
    rfile = str(rbed.get("file", "")) if isinstance(rbed, dict) else ""
    if "meditation_impromptu_01" in mfile.lower() or "meditation_impromptu_01" in rfile.lower():
        return MUSIC_CREDIT
    return ""


def _rel_chapter_dir(myth_root: Path, chapter: str) -> str:
    """Return a readable repo-relative chapter output path when inside project root."""
    from muse_client import PROJECT_ROOT  # noqa: E402
    ch_dir = (Path(myth_root) / "outputs" / chapter).resolve()
    try:
        return ch_dir.relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return f"mythologies/{Path(myth_root).name}/outputs/{chapter}"


def _strip_tags_clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\s*<[^>]+>\s*", " ", text or "")).strip()


def _extract_first_question(text: str) -> str:
    clean = _strip_tags_clean(text)
    if not clean:
        return ""
    qpos = clean.find("?")
    if qpos != -1:
        return clean[: qpos + 1].strip()
    return re.split(r"(?<=[.!।])\s+", clean, maxsplit=1)[0].strip()


def _extract_takeaway_snippet(text: str, max_chars: int = 240) -> str:
    clean = _strip_tags_clean(text)
    if not clean:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", clean) if s.strip()]
    if len(sents) >= 2:
        cand = " ".join(sents[-2:])
        if len(cand) <= max_chars:
            return cand
        cand = sents[-1]
        if len(cand) <= max_chars:
            return cand
    if len(clean) <= max_chars:
        return clean
    return clean[: max_chars - 3].rsplit(" ", 1)[0].rstrip(",;:-—") + "..."


def _fit_short_title(
    hook: str,
    suffix: str,
    max_len: int = YT_TITLE_MAX,
    *,
    short_suffix: str = " #Shorts",
) -> str:
    """Build `<hook><suffix>` guaranteed <= YT_TITLE_MAX without awkward mid-clause cuts.

    If `<hook><suffix>` overflows, tries `<hook><short_suffix>` first so complete
    questions stay intact before falling back to a clean word-boundary ellipsis.
    """
    hook_c = re.sub(r"\s+", " ", (hook or "")).strip().strip('"\'“”‘’')
    if not hook_c:
        return suffix.lstrip(" |-—")[:max_len]
    if len(hook_c) + len(suffix) <= max_len:
        return f"{hook_c}{suffix}"
    if short_suffix and len(hook_c) + len(short_suffix) <= max_len:
        return f"{hook_c}{short_suffix}"
    active_suffix = short_suffix if (short_suffix and len(short_suffix) < len(suffix)) else suffix
    budget = max(12, max_len - len(active_suffix) - 1)
    words = hook_c.split(" ")
    kept: list[str] = []
    for w in words:
        trial = " ".join(kept + [w])
        if kept and len(trial) > budget:
            break
        kept.append(w)
    # Avoid ending on dangling Hindi/English connectors when truncating.
    dangling = {"के", "की", "का", "में", "से", "को", "पर", "और", "या", "तो", "the", "a", "an", "of", "to", "in", "for", "and", "or"}
    while len(kept) > 3 and kept[-1].rstrip(",;:-—?").lower() in dangling:
        kept.pop()
    trimmed = " ".join(kept).rstrip(",;:-— ")
    if not trimmed:
        trimmed = hook_c[:budget].rstrip()
    if len(trimmed) < len(hook_c) and not trimmed.endswith(("?", "!", ".", "।", "…")):
        trimmed += "…"
    return f"{trimmed}{active_suffix}"[:max_len]


def _discover_discussions(
    chapter_dir: Path,
    chapter: str,
    script: list[dict],
    slide_labels: dict[int, dict],
) -> list[dict]:
    """Identify every discussion segment in chapter order (1..K) with slide metadata."""
    n_seg = len(script)
    rows: list[dict] = []

    av = _load_json_opt(chapter_dir / f"av_mapping_{chapter}.json")
    if isinstance(av, dict) and isinstance(av.get("chunks"), list):
        disc_chunks = [
            c for c in av["chunks"]
            if isinstance(c, dict) and str(c.get("kind") or "").strip().lower() == "discussion"
        ]
        disc_chunks.sort(key=lambda c: int(c.get("script_index", int(c.get("chunk", 1)) - 1)))
        for idx, c in enumerate(disc_chunks, 1):
            si = int(c.get("script_index", int(c.get("chunk", idx)) - 1))
            ch_num = int(c.get("chunk") or (si + 1))
            slides = [int(s) for s in (c.get("slides") or []) if isinstance(s, int)]
            sn = slides[0] if slides else None
            rows.append({
                "discussion_index": idx,
                "chunk": ch_num,
                "script_index": si,
                "slide": sn,
            })

    if not rows:
        narr = _load_json_opt(chapter_dir / f"narration_{chapter}.json")
        disc = _load_json_opt(chapter_dir / f"discussion_{chapter}.json")
        if isinstance(narr, list) and isinstance(disc, list) and disc:
            start_si = len(narr)
            insight_slides = sorted(
                sn for sn, sl in slide_labels.items() if sl.get("type") == "insight"
            )
            for idx in range(1, len(disc) + 1):
                si = start_si + idx - 1
                if si >= n_seg:
                    break
                sn = insight_slides[idx - 1] if idx - 1 < len(insight_slides) else None
                rows.append({
                    "discussion_index": idx,
                    "chunk": si + 1,
                    "script_index": si,
                    "slide": sn,
                })

    vman = _load_json_opt(chapter_dir / f"video_manifest_{chapter}.json")
    shorts_man = vman.get("shorts") if isinstance(vman, dict) and isinstance(vman.get("shorts"), dict) else {}
    aman = _load_json_opt(chapter_dir / f"audio_manifest_{chapter}.json")
    am_chunks = aman.get("chunks") if isinstance(aman, dict) and isinstance(aman.get("chunks"), list) else []

    for r in rows:
        si = r["script_index"]
        seg = script[si] if 0 <= si < n_seg else {}
        sl = slide_labels.get(r["slide"]) if r["slide"] is not None else None
        r["title_en"] = (sl or {}).get("title_en") or _clean_caption_snippet(
            _extract_first_question(seg.get("text_en", "")), max_chars=58, max_words=9
        )
        r["question_en"] = (sl or {}).get("question_en") or _extract_first_question(seg.get("text_en", ""))
        r["answer_en"] = (sl or {}).get("answer_en") or _extract_takeaway_snippet(seg.get("text_en", ""), 260)
        r["question_hi"] = (sl or {}).get("question_hi") or _extract_first_question(seg.get("text", ""))
        r["answer_hi"] = (sl or {}).get("answer_hi") or _extract_takeaway_snippet(seg.get("text", ""), 260)
        r["text_en"] = _strip_tags_clean(seg.get("text_en", ""))
        r["text_hi"] = _strip_tags_clean(seg.get("text", ""))

        for lang in ("en", "hi"):
            dur: float | None = None
            uses_macleod = False
            entries = shorts_man.get(lang) if isinstance(shorts_man.get(lang), list) else []
            for ent in entries:
                if isinstance(ent, dict) and int(ent.get("discussion_index") or 0) == r["discussion_index"]:
                    dval = ent.get("video_total_s") or ent.get("audio_total_s")
                    if isinstance(dval, (int, float)) and dval > 0:
                        dur = round(float(dval), 2)
                    music = ent.get("music") if isinstance(ent.get("music"), dict) else {}
                    if "meditation_impromptu_01" in str(music.get("file", "")).lower():
                        uses_macleod = True
                    break
            if dur is None and 0 <= si < len(am_chunks):
                slot = am_chunks[si].get(lang) if isinstance(am_chunks[si], dict) else None
                if isinstance(slot, dict) and isinstance(slot.get("duration_s"), (int, float)) and slot["duration_s"] > 0:
                    dur = round(float(slot["duration_s"]), 2)
            r[f"duration_{lang}_s"] = dur
            r[f"macleod_{lang}"] = uses_macleod

    return rows


def _build_shorts_tags(season: int, kind: str, lang: str) -> list[str]:
    tags = list(SHORTS_BASE_TAGS)
    if lang == "hi":
        tags += ["ramayan katha", "ramayana hindi", "ram katha hindi", "hindi shorts"]
    else:
        tags += ["ramayana english", "indian mythology podcast"]
    if season == 1:
        tags += ["bala kanda", "ayodhya"]
    if kind == "intro":
        tags.append("ramayana introduction")
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        tl = t.lower().strip()
        if not tl or tl in seen:
            continue
        cand = ",".join(out + [t])
        if len(cand) > YT_TAGS_MAX:
            break
        seen.add(tl)
        out.append(t)
    return out


def _build_youtube_shorts(
    myth_root: Path,
    chapter_dir: Path,
    chapter: str,
    script: list[dict],
    season: int,
    episode: int,
    kind: str,
    slide_labels: dict[int, dict],
    yt_title_en: str,
    yt_title_hi: str,
    rel_dir: str,
) -> tuple[dict, dict]:
    """Build YouTube Shorts upload metadata for every discussion chunk (EN + HI)."""
    discussions = _discover_discussions(chapter_dir, chapter, script, slide_labels)
    total = len(discussions)
    if kind == "intro":
        ep_tag_en = "Ramayana Intro"
        ep_tag_hi = "रामायण परिचय"
        ch_hashtag = "Introduction"
    else:
        ep_tag_en = f"Ramayana B{season} Ch {episode}"
        ep_tag_hi = f"रामायण अध्याय {episode}"
        ch_hashtag = "BalaKanda" if season == 1 else f"Book{season}"

    hashtags_en = f"#Shorts #Ramayana #{ch_hashtag} #Dharma #LifeLessons #Kavya"
    hashtags_hi = f"#Shorts #रामायण #Ramayana #{ch_hashtag} #Dharma #Kavya"
    tags_en = _build_shorts_tags(season, kind, "en")
    tags_hi = _build_shorts_tags(season, kind, "hi")

    shorts_en: list[dict] = []
    shorts_hi: list[dict] = []
    all_ok = True

    for d in discussions:
        d_idx = d["discussion_index"]
        for lang in ("en", "hi"):
            vid_rel = f"shorts/short_{chapter}_disc_{d_idx:02d}_{lang}.mp4"
            srt_rel = f"shorts/short_{chapter}_disc_{d_idx:02d}_{lang}.srt"
            vid_ready = (chapter_dir / vid_rel).is_file()
            srt_ready = (chapter_dir / srt_rel).is_file()
            dur_s = d[f"duration_{lang}_s"]
            dur_ok = True if dur_s is None else (dur_s <= YT_SHORT_MAX_S)

            if lang == "en":
                hook = d["title_en"] or d["question_en"] or f"Reflection {d_idx}"
                title = _fit_short_title(hook, f" | {ep_tag_en} #Shorts")
                desc_lines = [
                    d["question_en"] or hook,
                    "",
                    d["answer_en"] or _extract_takeaway_snippet(d["text_en"], 260),
                    "",
                    f"Full episode ({yt_title_en}) on this channel.",
                    f"Narrated by {NARRATOR} • {SERIES_EN}",
                    f"Source: {SOURCE_CREDIT_EN}",
                ]
                if d["macleod_en"]:
                    desc_lines += ["", MUSIC_CREDIT]
                desc_lines += ["", hashtags_en]
                desc = "\n".join(desc_lines)
                tags = tags_en
                playlist = PLAYLIST_SHORTS_EN
                related_video = yt_title_en
                captions = (
                    f"Burned-in captions included; optional SRT upload: {rel_dir}/{srt_rel}"
                    if srt_ready
                    else f"Build Shorts + SRT via: python3 tools/build_video.py "
                         f"--mythology {Path(myth_root).name} --chapter {chapter} --shorts-only"
                )
            else:
                hook_hi = d["question_hi"] or d["title_en"] or f"चिंतन {d_idx}"
                title = _fit_short_title(hook_hi, f" | {ep_tag_hi} #Shorts")
                desc_lines = [
                    d["question_hi"] or hook_hi,
                    "",
                    d["answer_hi"] or _extract_takeaway_snippet(d["text_hi"], 260),
                    "",
                    f"पूरा अध्याय ({yt_title_hi}) इसी चैनल पर देखें।",
                    f"कथा: काव्या • {SERIES_HI}",
                    f"स्रोत: {SOURCE_CREDIT_HI}",
                ]
                if d["macleod_hi"]:
                    desc_lines += ["", MUSIC_CREDIT]
                desc_lines += ["", hashtags_hi]
                desc = "\n".join(desc_lines)
                tags = tags_hi
                playlist = PLAYLIST_SHORTS_HI
                related_video = yt_title_hi
                captions = (
                    f"वीडियो में हिंदी कैप्शन शामिल हैं; वैकल्पिक SRT अपलोड: {rel_dir}/{srt_rel}"
                    if srt_ready
                    else f"Build Shorts + SRT via: python3 tools/build_video.py "
                         f"--mythology {Path(myth_root).name} --chapter {chapter} --shorts-only"
                )

            item_limits = {
                "title_chars": len(title),
                "title_ok": len(title) <= YT_TITLE_MAX,
                "description_chars": len(desc),
                "description_ok": len(desc) <= YT_DESC_MAX,
                "tags_chars": len(",".join(tags)),
                "tags_ok": len(",".join(tags)) <= YT_TAGS_MAX,
                "duration_ok": dur_ok,
            }
            if not (
                item_limits["title_ok"]
                and item_limits["description_ok"]
                and item_limits["tags_ok"]
                and item_limits["duration_ok"]
            ):
                all_ok = False

            entry = {
                "discussion_index": d_idx,
                "total_discussions": total,
                "chunk": d["chunk"],
                "script_index": d["script_index"],
                "slide": d["slide"],
                "upload_file": vid_rel,
                "subtitles_file": srt_rel,
                "video_ready": vid_ready,
                "subtitles_ready": srt_ready,
                "language": lang,
                "duration_s": dur_s,
                "max_duration_s": YT_SHORT_MAX_S,
                "title": title,
                "hook_question": d["question_en"] if lang == "en" else d["question_hi"],
                "description": desc,
                "tags": tags,
                "category": CATEGORY,
                "playlist": playlist,
                "related_video": related_video,
                "audience": "general — not made for kids",
                "captions": captions,
                "limits": item_limits,
            }
            if lang == "en":
                shorts_en.append(entry)
            else:
                shorts_hi.append(entry)

    section = {
        "strategy": (
            "One vertical 9:16 YouTube Short per discussion reflection, "
            "separately for English and Hindi (linked back to the full episode)."
        ),
        "count_per_lang": total,
        "en": shorts_en,
        "hi": shorts_hi,
    }
    limits_extra = {
        "youtube_shorts_count": total * 2,
        "youtube_shorts_ok": all_ok,
    }
    return section, limits_extra


def build_metadata(myth_root: Path, chapter: str) -> dict:
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    script_path = chapter_dir / f"script_{chapter}.json"
    if not script_path.is_file():
        raise SystemExit(f"missing script (run podcast stage first): {script_path}")
    script = json.loads(script_path.read_text(encoding="utf-8"))
    info = _load_chapter_info(chapter_dir, chapter)
    season, episode, kind = _chapter_numbers(chapter)
    slide_labels = _load_slide_chapter_labels(chapter_dir, chapter)

    chapters_en, duration_en_s, timing_src_en = _extract_timed_chapters_for_lang(
        chapter_dir, chapter, "en", script, slide_labels
    )
    chapters_hi, duration_hi_s, timing_src_hi = _extract_timed_chapters_for_lang(
        chapter_dir, chapter, "hi", script, slide_labels
    )
    duration_s: float | None = None
    if duration_en_s is not None and duration_hi_s is not None:
        duration_s = round(max(duration_en_s, duration_hi_s), 1)
    elif duration_en_s is not None:
        duration_s = duration_en_s
    elif duration_hi_s is not None:
        duration_s = duration_hi_s

    # Titles name the book, chapter, and topic in English; the language
    # marker is the only difference between the two uploads.
    if kind == "chapter":
        yt_title = (f"Book{season} - Chapter {episode} - "
                    f"{info['topic_en']} (English)")
        yt_title_hi = (f"Book{season} - Chapter {episode} - "
                       f"{info['topic_en']} (Hindi)")
        yt_short = f"Book{season} - Chapter {episode} (English)"
        yt_short_hi = f"Book{season} - Chapter {episode} (Hindi)"
    else:
        yt_title = f"Introduction - {info['topic_en']} (English)"
        yt_title_hi = f"Introduction - {info['topic_en']} (Hindi)"
        yt_short = "Introduction (English)"
        yt_short_hi = "Introduction (Hindi)"
    if len(yt_title) > YT_TITLE_MAX:  # never ship an over-long default title
        yt_title = yt_short
    if len(yt_title_hi) > YT_TITLE_MAX:
        yt_title_hi = yt_short_hi

    hashtags = f"#{' #'.join(['रामायण', 'Ramayana', 'BalaKanda' if season == 1 else 'Introduction', 'Kavya'])}"

    music_credit_en = _resolve_music_credit(chapter_dir, chapter, "en")
    music_credit_hi = _resolve_music_credit(chapter_dir, chapter, "hi")

    yt_desc_parts = [
        f"{info['blurb_en']}",
        "",
        f"Narrated by {NARRATOR} • {len(script)} segments • {FORMAT_EN}",
        f"Source: {SOURCE_CREDIT_EN}",
        "",
        "This video is the English telling; the Hindi telling is a "
        "separate upload on this channel.",
    ]
    if music_credit_en:
        yt_desc_parts += ["", music_credit_en]
    base_en_len = len("\n".join(yt_desc_parts + ["", hashtags]))
    chapters_en, chapter_lines = _fit_chapter_lines_to_limit(
        chapters_en, "title_en", base_en_len, YT_DESC_MAX
    )
    if chapter_lines:
        yt_desc_parts += ["", "Chapters:", chapter_lines]
    yt_desc_parts += ["", hashtags]
    yt_desc = "\n".join(yt_desc_parts)

    yt_desc_hi_parts = [
        f"{info['blurb_hi']}",
        "",
        f"कथा: काव्या • {len(script)} खंड • {FORMAT_HI}",
        f"स्रोत: {SOURCE_CREDIT_HI}",
        "",
        "यह वीडियो हिंदी कथा है; अंग्रेज़ी कथा इसी चैनल पर अलग "
        "अपलोड के रूप में उपलब्ध है।",
    ]
    if music_credit_hi:
        yt_desc_hi_parts += ["", music_credit_hi]
    base_hi_len = len("\n".join(yt_desc_hi_parts + ["", hashtags]))
    chapters_hi, chapter_lines_hi = _fit_chapter_lines_to_limit(
        chapters_hi, "title_hi", base_hi_len, YT_DESC_MAX
    )
    if chapter_lines_hi:
        yt_desc_hi_parts += ["", "अध्याय:", chapter_lines_hi]
    yt_desc_hi_parts += ["", hashtags]
    yt_desc_hi = "\n".join(yt_desc_hi_parts)

    tags = list(BASE_TAGS)
    if season == 1:
        tags.append("ayodhya")
    if kind == "intro":
        tags.append("ramayana introduction")

    if kind == "intro":
        sp_title_hi = f"Introduction - {info['topic_hi']}"
        sp_title_en = f"Introduction - {info['topic_en']}"
    else:
        sp_title_hi = f"Book{season} - Chapter {episode} - {info['topic_hi']}"
        sp_title_en = f"Book{season} - Chapter {episode} - {info['topic_en']}"
    sp_desc_hi = "\n".join([
        f"{info['blurb_hi']}",
        "",
        f"कथा: काव्या • {FORMAT_HI}",
        f"स्रोत: {SOURCE_CREDIT_HI}",
        f"अंग्रेज़ी संस्करण के लिए अलग पॉडकास्ट फ़ीड \"{SHOW_EN}\" खोजें।",
    ])
    sp_desc_en = "\n".join([
        f"{info['blurb_en']}",
        "",
        f"Narrated by {NARRATOR} • {FORMAT_EN}",
        f"Source: {SOURCE_CREDIT_EN}",
        f"For the Hindi edition, search for our separate feed \"{SHOW_HI}\".",
    ])

    limits = _check_limits(yt_title, yt_desc, tags)
    limits["youtube_hi_title_chars"] = len(yt_title_hi)
    limits["youtube_hi_title_ok"] = len(yt_title_hi) <= YT_TITLE_MAX
    limits["youtube_hi_description_chars"] = len(yt_desc_hi)
    limits["youtube_hi_description_ok"] = len(yt_desc_hi) <= YT_DESC_MAX

    durations_timed = bool(chapters_en) and bool(chapters_hi)
    rel_dir = _rel_chapter_dir(myth_root, chapter)
    srt_en_name = f"subtitles_{chapter}_en.srt"
    srt_hi_name = f"subtitles_{chapter}_hi.srt"
    srt_en_ready = (chapter_dir / srt_en_name).is_file()
    srt_hi_ready = (chapter_dir / srt_hi_name).is_file()
    captions_en = (
        f"Upload timed English SRT captions: {rel_dir}/{srt_en_name}"
        if srt_en_ready
        else f"Generate timed SRT captions via: python3 tools/variation_plan_stage.py "
             f"--mythology {Path(myth_root).name} --chapter {chapter} --export-srt "
             f"(writes {srt_en_name})"
    )
    captions_hi = (
        f"Upload timed Hindi SRT captions: {rel_dir}/{srt_hi_name}"
        if srt_hi_ready
        else f"Generate timed SRT captions via: python3 tools/variation_plan_stage.py "
             f"--mythology {Path(myth_root).name} --chapter {chapter} --export-srt "
             f"(writes {srt_hi_name})"
    )

    shorts_section, shorts_limits = _build_youtube_shorts(
        myth_root, chapter_dir, chapter, script, season, episode, kind,
        slide_labels, yt_title, yt_title_hi, rel_dir,
    )
    limits.update(shorts_limits)

    return {
        "chapter": chapter,
        "series": {"title_en": SERIES_EN, "title_hi": SERIES_HI},
        "season": season,
        "episode": episode,
        "kind": kind,
        "assets": {
            "chapter_dir": rel_dir,
            "video_en": f"video_{chapter}_en.mp4",
            "video_hi": f"video_{chapter}_hi.mp4",
            "audio_en": f"audio_track_{chapter}_en.wav",
            "audio_hi": f"audio_track_{chapter}_hi.wav",
            "subtitles_en": srt_en_name,
            "subtitles_hi": srt_hi_name,
            "subtitles_ready": {"en": srt_en_ready, "hi": srt_hi_ready},
            "shorts_dir": "shorts",
            "shorts_count_per_lang": shorts_section["count_per_lang"],
            "shorts_en": [s["upload_file"] for s in shorts_section["en"]],
            "shorts_hi": [s["upload_file"] for s in shorts_section["hi"]],
            "duration_s": duration_s,
            "duration_en_s": duration_en_s,
            "duration_hi_s": duration_hi_s,
            "durations_timed": durations_timed,
            "chapter_timing_source": {"en": timing_src_en, "hi": timing_src_hi},
        },
        "youtube": {
            "strategy": ("Two separate monolingual uploads per chapter "
                         "(one file = one language)."),
            "uploads": {
                "en": {
                    "upload_file": f"video_{chapter}_en.mp4",
                    "subtitles_file": srt_en_name,
                    "language": "en",
                    "title": yt_title,
                    "description": yt_desc,
                    "tags": tags,
                    "category": CATEGORY,
                    "playlist": PLAYLIST_EN,
                    "audience": "general — not made for kids",
                    "chapters": [{"start": r["start"], "title": r["title_en"]}
                                 for r in chapters_en],
                    "captions": captions_en,
                },
                "hi": {
                    "upload_file": f"video_{chapter}_hi.mp4",
                    "subtitles_file": srt_hi_name,
                    "language": "hi",
                    "title": yt_title_hi,
                    "description": yt_desc_hi,
                    "tags": tags,
                    "category": CATEGORY,
                    "playlist": PLAYLIST_HI,
                    "audience": "general — not made for kids",
                    "chapters": [{"start": r["start"], "title": r["title_hi"]}
                                 for r in chapters_hi],
                    "captions": captions_hi,
                },
            },
            "shorts": shorts_section,
        },
        "spotify": {
            "strategy": (
                f"Two separate monolingual podcast shows under one Spotify for "
                f"Creators login ({SHOW_EN} and {SHOW_HI}). Upload the chapter "
                ".mp4 natively on Spotify for video + background audio; "
                "Spotify's RSS feeds auto-distribute audio to Amazon Music "
                "(Audible) and Apple Podcasts."
            ),
            "show": {"title_en": SHOW_EN, "title_hi": SHOW_HI},
            "episodes": {
                "hi": {
                    "show": SHOW_HI,
                    "upload_file": f"video_{chapter}_hi.mp4",
                    "audio_fallback": f"audio_track_{chapter}_hi.wav",
                    "title": sp_title_hi,
                    "description": sp_desc_hi,
                    "season": season, "episode": episode,
                    "language": "hi", "episode_type": "full",
                    "explicit": False,
                    "artwork": "show-level cover (assets/show_art/katha_and_clarity_cover_hi_3000.jpg)",
                },
                "en": {
                    "show": SHOW_EN,
                    "upload_file": f"video_{chapter}_en.mp4",
                    "audio_fallback": f"audio_track_{chapter}_en.wav",
                    "title": sp_title_en,
                    "description": sp_desc_en,
                    "season": season, "episode": episode,
                    "language": "en", "episode_type": "full",
                    "explicit": False,
                    "artwork": "show-level cover (assets/show_art/katha_and_clarity_cover_en_3000.jpg)",
                },
            },
        },
        "limits_check": limits,
    }


def _format_shorts_copy_blocks(meta: dict) -> list[str]:
    """Render paste-ready YouTube Shorts upload blocks (EN + HI)."""
    chapter = meta["chapter"]
    rel_dir = (meta.get("assets") or {}).get("chapter_dir") or f"mythologies/ramayana_dutt/outputs/{chapter}"
    shorts = (meta.get("youtube") or {}).get("shorts") or {}
    out: list[str] = []
    for lang, label in (("en", "YOUTUBE SHORT — ENGLISH"), ("hi", "YOUTUBE SHORT — HINDI")):
        items = shorts.get(lang) or []
        total = len(items)
        for item in items:
            d_idx = item["discussion_index"]
            dur_str = f"{item['duration_s']:.1f}s" if isinstance(item.get("duration_s"), (int, float)) else "untimed"
            out += [
                "=" * 64,
                f"{label} ({d_idx}/{total}) — Chunk {item['chunk']} / Slide {item.get('slide') or '-'} ({dur_str})",
                f"File: {rel_dir}/{item['upload_file']}",
                f"Subtitles: {rel_dir}/{item['subtitles_file']}",
                f"Category: {item['category']} | Audience: {item['audience']} "
                f"| Language: {'English' if lang == 'en' else 'Hindi'}",
                f"Playlist: {item['playlist']}",
                f"Related Video (Shorts link): {item['related_video']}",
                "=" * 64,
                "TITLE:", item["title"], "",
                "DESCRIPTION:", item["description"], "",
                "TAGS (comma-separated):", ", ".join(item["tags"]), "",
                "CAPTIONS:", item["captions"], "",
            ]
    return out


def build_shorts_upload_copy(meta: dict) -> str:
    """Standalone paste-ready upload copy for all discussion YouTube Shorts."""
    chapter = meta["chapter"]
    shorts = (meta.get("youtube") or {}).get("shorts") or {}
    cnt = int(shorts.get("count_per_lang") or 0)
    out = [
        f"YOUTUBE SHORTS UPLOAD COPY — {chapter} — paste from this file, not from chat.",
        f"{cnt} discussion Short(s) per language ({cnt * 2} total uploads: EN + HI, vertical 9:16 1080x1920).",
        "",
    ]
    if cnt == 0:
        out.append("No discussion segments found for this chapter.")
        return "\n".join(out) + "\n"
    out.extend(_format_shorts_copy_blocks(meta))
    return "\n".join(out)


def build_upload_copy(meta: dict) -> str:
    """Paste-ready upload copy rendered from a built metadata dict."""
    chapter = meta["chapter"]
    rel_dir = (meta.get("assets") or {}).get("chapter_dir") or f"mythologies/ramayana_dutt/outputs/{chapter}"
    shorts_cnt = int(((meta.get("youtube") or {}).get("shorts") or {}).get("count_per_lang") or 0)
    shorts_note = f" + {shorts_cnt * 2} YouTube Shorts (EN + HI discussions)" if shorts_cnt > 0 else ""
    out = [f"UPLOAD COPY — {chapter} — paste from this file, not from chat.",
           f"Two separate YouTube uploads (EN + HI) plus two separate Spotify/RSS podcast feeds (auto-syncs audio to Amazon Music + Apple Podcasts){shorts_note}.",
           ""]
    for lang, label in (("en", "YOUTUBE — ENGLISH"), ("hi", "YOUTUBE — HINDI")):
        up = meta["youtube"]["uploads"][lang]
        srt_file = up.get("subtitles_file") or f"subtitles_{chapter}_{lang}.srt"
        out += ["=" * 64, label,
                f"File: {rel_dir}/{up['upload_file']}",
                f"Subtitles: {rel_dir}/{srt_file}",
                f"Category: {up['category']} | Audience: {up['audience']} "
                f"| Language: {'English' if lang == 'en' else 'Hindi'}",
                f"Playlist: {up['playlist']}", "=" * 64,
                "TITLE:", up["title"], "",
                "DESCRIPTION:", up["description"], "",
                "TAGS (comma-separated):", ", ".join(up["tags"]), "",
                "CAPTIONS:", up["captions"], ""]
    for lang, label in (("en", "SPOTIFY — ENGLISH"), ("hi", "SPOTIFY — HINDI")):
        ep = meta["spotify"]["episodes"][lang]
        out += ["=" * 64, label,
                f"Show (separate feed): {ep.get('show', '')}",
                f"File (Video -> Spotify; RSS audio -> Amazon Music & Apple): {rel_dir}/{ep['upload_file']}",
                f"Audio-only fallback: {rel_dir}/{ep.get('audio_fallback', '')}",
                "=" * 64,
                "TITLE:", ep["title"], "",
                "DESCRIPTION:", ep["description"], "",
                f"Season {ep['season']}, Episode {ep['episode']}, language "
                f"{ep['language']}, type {ep['episode_type']}, "
                f"explicit {ep['explicit']}.",
                f"Artwork: {ep['artwork']}", ""]
    if shorts_cnt > 0:
        out.extend(_format_shorts_copy_blocks(meta))
    return "\n".join(out)


def write_metadata(myth_root: Path, chapter: str) -> tuple[int, Path]:
    meta = build_metadata(myth_root, chapter)
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    out = chapter_dir / f"upload_metadata_{chapter}.json"
    out.write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    copy_path = chapter_dir / f"upload_copy_{chapter}.txt"
    copy_path.write_text(build_upload_copy(meta), encoding="utf-8")
    shorts_cnt = int(((meta.get("youtube") or {}).get("shorts") or {}).get("count_per_lang") or 0)
    shorts_copy_path = chapter_dir / f"upload_copy_shorts_{chapter}.txt"
    if shorts_cnt > 0:
        shorts_copy_path.write_text(build_shorts_upload_copy(meta), encoding="utf-8")
    bad = [k for k, v in meta["limits_check"].items() if k.endswith("_ok") and not v]
    if bad:
        print(f"metadata limits FAILED ({', '.join(bad)}); file kept: {out}",
              file=sys.stderr)
        return 1, out
    print(f"wrote {out}")
    print(f"wrote {copy_path}")
    if shorts_cnt > 0:
        print(f"wrote {shorts_copy_path}")
    return 0, out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build upload metadata for a chapter")
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", default="")
    args = ap.parse_args(argv)
    if not args.chapter:
        print("nothing to do: give --chapter", file=sys.stderr)
        return 2
    try:
        myth_root = resolve_mythology_root(args.mythology)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2
    try:
        rc, _ = write_metadata(myth_root, args.chapter)
        return rc
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
