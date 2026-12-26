#!/usr/bin/env python3
"""Pure Python helpers, JSON schemas, and deterministic gates for the
Antigravity `run_workflow` chapter orchestrator (`tools/agy_chapter_workflow.py`).

Kept separate from `agy_chapter_workflow.py` (which uses top-level `await`
inside `run_workflow`) so standard Python tooling and `tools/selftest.py` can
import and unit-test every deterministic transformation without syntax errors.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
STUDIO_DIR = PROJECT_ROOT / "studio"
for _p in (str(TOOLS_DIR), str(STUDIO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import comic_stage as comic  # noqa: E402
import podcast_stage as podcast  # noqa: E402
import studio_loop as sloop  # noqa: E402

DEFAULT_STAGES = ("podcast", "bridge", "comic", "avmap", "metadata")
ALL_KNOWN_STAGES = DEFAULT_STAGES + ("flow_video", "variation_plan")

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# --- Execution-mode wrapper for zero-tool `research` workflow agents ----------
EXECUTION_PREAMBLE = (
    "EXECUTION MODE: Pure text generation task. ALL required source text and "
    "context are provided inline below.\n"
    "HARD RULES:\n"
    "1. Do NOT call read_file, run_command, search_web, or any other tool.\n"
    "2. Return the structured result directly by calling the `finish` tool "
    "matching the declared JSON schema (ignore any instruction below asking "
    "for ```json markdown fences or raw prose - pass structured JSON to `finish`).\n"
    "3. Obey every content, language, canon, length, and formatting rule below.\n\n"
)


def wrap_prompt(system_prompt: str, user_payload: str,
                extra_notes: str = "") -> str:
    """Combine a repo prompt file + inline user payload for a 1-turn finish agent."""
    parts = [EXECUTION_PREAMBLE, "=== ROLE & RULES ===\n", system_prompt.strip()]
    if extra_notes.strip():
        parts.extend(["\n\n=== ADDITIONAL CONSTRAINTS ===\n", extra_notes.strip()])
    parts.extend(["\n\n=== INPUT ===\n", user_payload.strip(),
                  "\n\nCall `finish` now with the structured JSON result."])
    return "".join(parts)


# --- JSON Schemas for `agent(..., schema=...)` --------------------------------
SEGMENTS_SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "character": {"type": "string"},
                    "voice": {"type": "string"},
                    "text": {"type": "string"},
                    "text_en": {"type": "string"},
                },
                "required": ["character", "voice", "text", "text_en"],
            },
        },
    },
    "required": ["segments"],
}

QA_SCHEMA = {
    "type": "object",
    "properties": {
        "strengths": {"type": "string"},
        "weaknesses": {
            "type": "array",
            "items": {"type": "string"},
        },
        "verdict": {
            "type": "string",
            "enum": ["APPROVED", "REJECTED"],
        },
    },
    "required": ["strengths", "weaknesses", "verdict"],
}

CHAPTER_INFO_SCHEMA = {
    "type": "object",
    "properties": {
        "topic_en": {"type": "string"},
        "topic_hi": {"type": "string"},
        "blurb_en": {"type": "string"},
        "blurb_hi": {"type": "string"},
    },
    "required": ["topic_en", "topic_hi", "blurb_en", "blurb_hi"],
}

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "characters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "canonical_name": {"type": "string"},
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "description": {"type": "string"},
                },
                "required": ["canonical_name", "aliases", "description"],
            },
        },
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "canonical_name": {"type": "string"},
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "description": {"type": "string"},
                },
                "required": ["canonical_name", "aliases", "description"],
            },
        },
    },
    "required": ["characters", "scenes"],
}

DESIGN_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "canonical_name": {"type": "string"},
                    "description": {"type": "string"},
                    "image_prompt": {"type": "string"},
                    "muse_prompt": {"type": "string"},
                },
                "required": [
                    "canonical_name",
                    "description",
                    "image_prompt",
                    "muse_prompt",
                ],
            },
        },
    },
    "required": ["entities"],
}

STORYBOARD_SCHEMA = {
    "type": "object",
    "properties": {
        "slides": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "slide": {"type": "integer"},
                    "slide_label": {"type": "string"},
                    "title": {"type": "string"},
                    "type": {"type": "string", "enum": ["scene", "insight"]},
                    "text_mode": {"type": "string"},
                    "speaker": {"type": "string"},
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                    "on_slide_text": {"type": "string"},
                    "characters": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "location": {"type": "string"},
                    "rationale": {"type": "string"},
                },
                "required": [
                    "slide",
                    "slide_label",
                    "title",
                    "type",
                    "on_slide_text",
                    "characters",
                    "rationale",
                ],
            },
        },
    },
    "required": ["slides"],
}

EVAL_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
        "strengths": {
            "type": "array",
            "items": {"type": "string"},
        },
        "weaknesses": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["verdict", "strengths", "weaknesses"],
}

PANEL_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "panels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "slide": {"type": "integer"},
                    "muse_prompt": {"type": "string"},
                },
                "required": ["slide", "muse_prompt"],
            },
        },
    },
    "required": ["panels"],
}

HINDI_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "slide": {"type": "integer"},
                    "on_slide_text": {"type": "string"},
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                },
                "required": ["slide", "on_slide_text"],
            },
        },
    },
    "required": ["translations"],
}

AV_SEMANTIC_SCHEMA = {
    "type": "object",
    "properties": {
        "mapping": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "script_index": {"type": "integer"},
                    "slides": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["script_index", "slides"],
            },
        },
    },
    "required": ["mapping"],
}

FLOW_VIDEO_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "chunk": {"type": "integer"},
                    "clips": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "part": {"type": "integer"},
                                "slide": {"type": "integer"},
                                "image": {"type": "string"},
                                "narration_en": {"type": "string"},
                                "view": {"type": "string"},
                                "camera_motion": {"type": "string"},
                                "flow_mode": {"type": "string"},
                                "transition_note": {"type": "string"},
                                "video_prompt": {"type": "string"},
                            },
                            "required": [
                                "part",
                                "slide",
                                "narration_en",
                                "view",
                                "camera_motion",
                                "flow_mode",
                                "transition_note",
                                "video_prompt",
                            ],
                        },
                    },
                },
                "required": ["chunk", "clips"],
            },
        },
    },
    "required": ["segments"],
}

VARIATION_PLAN_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "group_id": {"type": "integer"},
                    "slides": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "slide": {"type": "integer"},
                                "grid_count": {"type": "integer"},
                                "slots": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "slot": {"type": "integer"},
                                            "quadrant": {"type": "string"},
                                            "beat_anchor": {"type": "string"},
                                            "shot_scale": {"type": "string"},
                                            "subject_focus": {"type": "string"},
                                            "is_detail_or_broll": {"type": "boolean"},
                                            "prompt": {"type": "string"},
                                        },
                                        "required": [
                                            "slot",
                                            "quadrant",
                                            "beat_anchor",
                                            "shot_scale",
                                            "subject_focus",
                                            "is_detail_or_broll",
                                            "prompt",
                                        ],
                                    },
                                },
                            },
                            "required": ["slide", "grid_count", "slots"],
                        },
                    },
                    "chunks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "chunk": {"type": "integer"},
                                "cues": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "slide": {"type": "integer"},
                                            "slot": {"type": "integer"},
                                            "is_flashback": {"type": "boolean"},
                                            "start_s": {"type": "number"},
                                            "end_s": {"type": "number"},
                                            "beat_text_en": {"type": "string"},
                                            "reason": {"type": "string"},
                                            "camera_move": {
                                                "type": "string",
                                                "enum": [
                                                    "push_in",
                                                    "pull_out",
                                                    "pan_left",
                                                    "pan_right",
                                                    "hold",
                                                ],
                                            },
                                        },
                                        "required": [
                                            "slide",
                                            "slot",
                                            "start_s",
                                            "end_s",
                                            "beat_text_en",
                                            "reason",
                                            "camera_move",
                                        ],
                                    },
                                },
                            },
                            "required": ["chunk", "cues"],
                        },
                    },
                },
                "required": ["group_id", "slides", "chunks"],
            },
        },
    },
    "required": ["groups"],
}


# --- Pure stage helpers -------------------------------------------------------
def parse_stages(spec: str | list[str] | None,
                 with_flow_video: bool = False,
                 with_variation_plan: bool = False) -> list[str]:
    """Resolve stage selection into an ordered list of stage keys."""
    if not spec or spec == "all":
        selected = list(DEFAULT_STAGES)
    else:
        raw = spec.split(",") if isinstance(spec, str) else list(spec)
        tokens = [t.strip().lower().replace("-", "_") for t in raw if t and t.strip()]
        selected = []
        for t in tokens:
            if t == "all":
                for st in DEFAULT_STAGES:
                    if st not in selected:
                        selected.append(st)
            elif t in ALL_KNOWN_STAGES:
                if t not in selected:
                    selected.append(t)
            else:
                raise ValueError(
                    f"unknown stage {t!r} (expected one of {', '.join(ALL_KNOWN_STAGES)})"
                )
    if with_flow_video and "flow_video" not in selected:
        selected.append("flow_video")
    if with_variation_plan and "variation_plan" not in selected:
        selected.append("variation_plan")
    return selected


def prepare_shadow_root(source_myth_root: Path, shadow_root: Path) -> Path:
    """Create an isolated shadow mythology directory for safe A/B testing.

    Copies frozen `Book_*_narrative.json` files (not symlinked, so
    `muse_client.assert_inside` resolves them inside `shadow_root`) and
    `mythology.yaml`, and initializes an empty `entities/entity_repository.json`
    on first setup (never syncing entities from the legacy source folder;
    preserving existing shadow entities on resume).
    """
    source_myth_root = source_myth_root.resolve()
    shadow_root = shadow_root.resolve()
    shadow_root.mkdir(parents=True, exist_ok=True)

    src_dst = shadow_root / "sources"
    if src_dst.is_symlink():
        src_dst.unlink()
    src_dst.mkdir(parents=True, exist_ok=True)
    for nj in (source_myth_root / "sources").glob("Book_*_narrative.json"):
        target = src_dst / nj.name
        if not target.exists():
            shutil.copy2(nj, target)

    yaml_dst = shadow_root / "mythology.yaml"
    if not yaml_dst.exists():
        shutil.copy2(source_myth_root / "mythology.yaml", yaml_dst)

    ent_dir = shadow_root / "entities"
    ent_dir.mkdir(parents=True, exist_ok=True)
    repo_dst = ent_dir / "entity_repository.json"
    if not repo_dst.exists():
        empty_repo = {
            "corpus": shadow_root.name,
            "characters": {},
            "scenes": {},
        }
        repo_dst.write_text(
            json.dumps(empty_repo, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    (shadow_root / "outputs").mkdir(parents=True, exist_ok=True)
    return shadow_root


def format_qa_markdown(qa_obj: dict | None) -> str:
    """Render structured QA agent output into legacy `*_qa_*.md` contract."""
    if not isinstance(qa_obj, dict):
        return "- Strengths: (none)\n- Weaknesses: Empty QA output.\nREJECTED"
    strengths = str(qa_obj.get("strengths") or "").strip() or "None noted."
    weaknesses = [str(w).strip() for w in (qa_obj.get("weaknesses") or []) if str(w).strip()]
    verdict = str(qa_obj.get("verdict") or "REJECTED").strip().upper()
    if verdict not in ("APPROVED", "REJECTED"):
        verdict = "REJECTED"
    if weaknesses:
        weak_block = "\n".join(f"  {i}. {w}" for i, w in enumerate(weaknesses, 1))
        weak_str = "\n" + weak_block
    else:
        weak_str = " None material."
    return f"- Strengths: {strengths}\n- Weaknesses:{weak_str}\n{verdict}"


def podcast_narration_approved(chapter_dir: Path, chapter: str) -> list[dict] | None:
    """Adopt persisted approved narration so interrupted runs resume at Reflection."""
    narr_path = chapter_dir / f"narration_{chapter}.json"
    qa_path = chapter_dir / f"narration_qa_{chapter}.md"
    if not (narr_path.is_file() and qa_path.is_file()):
        return None
    try:
        segs = json.loads(narr_path.read_text(encoding="utf-8"))
        qa_text = qa_path.read_text(encoding="utf-8")
    except (json.JSONDecodeError, OSError):
        return None
    if podcast.parse_verdict(qa_text) != "APPROVED":
        return None
    if podcast.validate_segments(segs, "narration"):
        return None
    return segs


def chapter_entity_names(extracted: dict, repo: dict) -> tuple[list[str], list[str]]:
    """Map Stage E extracted items onto exact canonical names in `repo`.

    Keeps Stage S (`storyboard.md`) scoped to THIS chapter's entities instead
    of dumping the entire multi-book repository.
    """
    index, _ = comic.repo_index(repo)
    chars: list[str] = []
    scenes: list[str] = []
    for section, bucket in (("characters", chars), ("scenes", scenes)):
        for item in (extracted.get(section) or []):
            if not isinstance(item, dict):
                continue
            raw = str(item.get("canonical_name") or "").strip()
            if not raw:
                continue
            hit = index.get(comic.norm_key(raw))
            if hit:
                sec, key = hit
                ent = (repo.get(sec) or {}).get(key) or {}
                canon = str(ent.get("canonical_name") or raw).strip()
            else:
                canon = raw
            if canon and canon not in bucket:
                bucket.append(canon)
    return chars, scenes


def canonicalize_name(name: str, repo: dict) -> str:
    """Resolve an alias or casing variant to its repo canonical name if banked."""
    if not name or not isinstance(name, str):
        return ""
    raw = name.strip()
    if not raw:
        return ""
    hit = comic._find_entity(repo, raw)
    if hit:
        _, ent = hit
        return str(ent.get("canonical_name") or raw).strip()
    return raw


def normalize_storyboard_slides(raw_slides: list | None, repo: dict) -> list[dict]:
    """Normalize schema-returned slides into the exact legacy Layer A contract.

    Converts empty optional strings into None, omits question/answer on scene
    slides, and canonicalizes character/location aliases against `repo`.
    """
    if not isinstance(raw_slides, list):
        return []
    out: list[dict] = []
    for s in raw_slides:
        if not isinstance(s, dict):
            continue
        stype = str(s.get("type") or "").strip().lower()
        slide_num = s.get("slide")
        title = str(s.get("title") or "").strip()
        label = str(s.get("slide_label") or "").strip()
        if isinstance(slide_num, int) and title and not comic._LABEL_RE.match(label):
            label = f"Slide{slide_num:02d} - {title}"

        raw_chars = s.get("characters") or []
        chars: list[str] = []
        if isinstance(raw_chars, list):
            for c in raw_chars:
                cn = canonicalize_name(str(c), repo)
                if cn and cn not in chars:
                    chars.append(cn)

        raw_loc = str(s.get("location") or "").strip()
        loc = canonicalize_name(raw_loc, repo) if raw_loc and raw_loc.lower() != "null" else None

        on_slide = str(s.get("on_slide_text") or "").strip()
        rationale = str(s.get("rationale") or "").strip()

        if stype == "insight":
            question = str(s.get("question") or "").strip()
            answer = str(s.get("answer") or "").strip()
            if not on_slide and question and answer:
                on_slide = f"{question} {answer}".strip()
            out.append({
                "slide": slide_num,
                "slide_label": label,
                "title": title,
                "type": "insight",
                "text_mode": None,
                "speaker": None,
                "question": question,
                "answer": answer,
                "on_slide_text": on_slide,
                "characters": ["Kavya"],
                "location": None,
                "rationale": rationale,
            })
        else:
            tmode = str(s.get("text_mode") or "").strip().lower()
            if tmode not in ("caption", "dialogue"):
                tmode = "caption"
            raw_sp = str(s.get("speaker") or "").strip()
            speaker = (
                canonicalize_name(raw_sp, repo)
                if (tmode == "dialogue" and raw_sp and raw_sp.lower() != "null")
                else None
            )
            if tmode == "dialogue" and not speaker:
                tmode = "caption"
            out.append({
                "slide": slide_num,
                "slide_label": label,
                "title": title,
                "type": stype or "scene",
                "text_mode": tmode,
                "speaker": speaker,
                "on_slide_text": on_slide,
                "characters": chars,
                "location": loc,
                "rationale": rationale,
            })
    return out


def check_storyboard_gates(
    slides: list[dict],
    allowed_chars: list[str],
    allowed_scenes: list[str],
    max_faces: int = 5,
) -> dict:
    """Run legacy Layer A PLUS face-cap and chapter-entity discipline checks."""
    verdict = comic.check_storyboard_layer_a(slides)
    issues = list(verdict.get("issues") or [])
    char_keys = {comic.norm_key(c) for c in allowed_chars} | {comic.norm_key("Kavya")}
    scene_keys = {comic.norm_key(s) for s in allowed_scenes}

    for slide in slides or []:
        if not isinstance(slide, dict):
            continue
        num = slide.get("slide")
        chars = slide.get("characters") or []
        if len(chars) > max_faces:
            issues.append({
                "slide": num,
                "type": "FACE_CAP",
                "problem": (
                    f"Slide stages {len(chars)} faces ({chars}), exceeding "
                    f"max_faces={max_faces}. Trim to the apex beat cast "
                    f"(<= {max_faces} principals, push minors/crowds to background)."
                ),
            })
        if allowed_chars:
            for c in chars:
                if comic.norm_key(c) not in char_keys:
                    issues.append({
                        "slide": num,
                        "type": "UNKNOWN_CHARACTER",
                        "problem": (
                            f"Character {c!r} is not in this chapter's entity list. "
                            f"Reuse an exact listed name or omit non-staged mentions."
                        ),
                    })
        loc = slide.get("location")
        if loc and allowed_scenes and comic.norm_key(loc) not in scene_keys:
            issues.append({
                "slide": num,
                "type": "UNKNOWN_LOCATION",
                "problem": (
                    f"Location {loc!r} is not in this chapter's scene list. "
                    f"Reuse an exact listed scene name."
                ),
            })
        if slide.get("type") == "insight" and not comic._nonempty_str(slide.get("on_slide_text")):
            issues.append({
                "slide": num,
                "type": "INSIGHT_TEXT",
                "problem": "Insight slide on_slide_text is empty.",
            })

    verdict["issues"] = issues
    verdict["verdict"] = "PASS" if not issues else "FAIL"
    return verdict


def slim_slide_for_panels(slide: dict) -> dict:
    """Drop unused storyboard fields (`rationale`, `text_mode`, `speaker`)
    before sending a slide chunk to Stage F (`panel_prompts.md`)."""
    return {
        "slide": slide.get("slide"),
        "slide_label": slide.get("slide_label"),
        "title": slide.get("title"),
        "type": slide.get("type"),
        "on_slide_text": slide.get("on_slide_text"),
        "characters": slide.get("characters") or [],
        "location": slide.get("location"),
    }


def validate_panel_chunk(
    panels_list: list | None,
    chunk: list[dict],
    *,
    max_faces: int | None = None,
    sheet_facts: dict[str, str] | None = None,
) -> tuple[dict[int, str] | None, list[str]]:
    """Verify chunk completeness AND run zero-cost `prescan_prompt` policy/face gates."""
    problems: list[str] = []
    if not isinstance(panels_list, list):
        return None, ["panels output is not a list"]
    want = {s["slide"] for s in chunk}
    slides_by_num = {
        s["slide"]: s
        for s in chunk
        if isinstance(s, dict) and s.get("slide") is not None
    }
    char_counts = {
        sn: len(s.get("characters") or [])
        for sn, s in slides_by_num.items()
    }
    got: dict[int, str] = {}
    for entry in panels_list:
        if not isinstance(entry, dict):
            continue
        sn = entry.get("slide")
        text = str(entry.get("muse_prompt") or "").strip()
        if sn in want and text:
            got[sn] = text
    missing = sorted(want - set(got))
    if missing:
        problems.append(f"missing/empty muse_prompt for slides {missing}")
    facts_map = sheet_facts or {}
    for sn in sorted(got):
        slide_obj = slides_by_num.get(sn) or {}
        loc = str(slide_obj.get("location") or "").strip()
        loc_facts = facts_map.get(loc) or facts_map.get(comic.norm_key(loc)) or ""
        is_aerial = "aerial_city_plate" in loc_facts.lower()
        caption_text = " ".join(
            str(slide_obj.get(k) or "").strip()
            for k in ("on_slide_text", "answer")
            if slide_obj.get(k)
        ) or None
        fatal, warn = sloop.prescan_prompt(
            got[sn],
            "16:9",
            num_staged_faces=char_counts.get(sn),
            max_faces=max_faces,
            is_aerial_scene=is_aerial,
            on_slide_text=caption_text,
        )
        for f in fatal:
            problems.append(f"slide {sn}: {f}")
        for w in warn:
            wl = w.lower()
            if (
                "golden-cord" in wl
                or "crowd noun" in wl
                or "aerial-plate" in wl
                or "sword-pommel" in wl
                or "seated-throne sword" in wl
                or "solo-wide-bench" in wl
                or "text-magnet prop" in wl
                or "inward-angle forehead-mark" in wl
                or "prompt length" in wl
            ):
                problems.append(f"slide {sn}: {w}")
    if problems:
        return None, problems
    return got, []


def _format_sheet_facts(facts: dict) -> str:
    """Format a sheet fact dict into a compact single-line `k=v; ...` summary."""
    order = ("camera", "landmarks", "held_props", "headgear", "palette", "note")
    parts: list[str] = []
    seen: set[str] = set()
    for k in order:
        if k in facts and str(facts[k]).strip():
            parts.append(f"{k}={str(facts[k]).strip()}")
            seen.add(k)
    for k in sorted(facts):
        if k not in seen and str(facts[k]).strip():
            parts.append(f"{k}={str(facts[k]).strip()}")
    return "; ".join(parts)


def load_sheet_facts(work_root: Path, repo: dict) -> dict[str, str]:
    """Load compact locked sheet facts from `repo` and `sheet_verdicts.json`."""
    raw_facts: dict[str, dict] = {}
    alias_keys: dict[str, list[str]] = {}

    def _register(key: str, facts_obj: dict | None, *aliases: str) -> None:
        if not key:
            return
        bucket = raw_facts.setdefault(key, {})
        if isinstance(facts_obj, dict):
            for fk, fv in facts_obj.items():
                if str(fv).strip():
                    bucket[str(fk)] = str(fv).strip()
        names = alias_keys.setdefault(key, [])
        for a in (key, *aliases):
            a_str = str(a or "").strip()
            if a_str and a_str not in names:
                names.append(a_str)
            nk = comic.norm_key(a_str)
            if nk and nk not in names:
                names.append(nk)

    for sec in ("characters", "scenes"):
        for _, ent in (repo.get(sec) or {}).items():
            if not isinstance(ent, dict):
                continue
            ref = str(ent.get("flow_ref") or ent.get("canonical_name") or "").strip()
            _register(ref, ent.get("sheet_facts"), ent.get("canonical_name", ""))

    for vref, vent in (repo.get("sheet_variants") or {}).items():
        if not isinstance(vent, dict):
            continue
        ref = str(vent.get("flow_ref") or vref).strip()
        _register(ref, vent.get("sheet_facts"), vent.get("name", ""))

    sv_path = Path(work_root) / "outputs" / "sheet_verdicts.json"
    if sv_path.is_file():
        try:
            sv = json.loads(sv_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            sv = {}
        for ref, entry in (sv.get("entities") or {}).items():
            if not isinstance(entry, dict) or entry.get("verdict") != "PASS":
                continue
            fdict = entry.get("facts") if isinstance(entry.get("facts"), dict) else None
            _register(str(ref), fdict, entry.get("name", ""))
            if not raw_facts.get(str(ref)):
                note = str(entry.get("note") or "").strip()
                if note and not re.fullmatch(r"(?i)(?:round\s+\d+\s+)?pass", note):
                    cleaned = re.sub(
                        r"^(?:critique|round\s+\d+|repair)\s+PASS\s*:\s*",
                        "",
                        note,
                        flags=re.IGNORECASE,
                    ).strip()
                    if len(cleaned) > 12:
                        raw_facts[str(ref)]["note"] = cleaned[:180]

    out: dict[str, str] = {}
    for key, fdict in raw_facts.items():
        if not fdict:
            continue
        summary = _format_sheet_facts(fdict)
        if not summary:
            continue
        for kname in alias_keys.get(key, [key]):
            out[kname] = summary
    return out


_EXILE_MARKER_RE = re.compile(
    r"(?i)\b(?:jatabhara|valkala|bark[- ]cloth|bare[- ]headed|"
    r"hair\s+alone\s+on\s+his\s+head|ascetic\s+cloth|forest\s+exile|vanavasa)\b"
)
_LAKSHMANA_EXILE_RE = re.compile(
    r"(?i)\b(?:jatabhara|valkala|bark[- ]cloth|bare[- ]headed|"
    r"hair\s+alone\s+on\s+his\s+head|ascetic\s+cloth|forest\s+exile|vanavasa|"
    r"matted\s+topknot)\b"
)
_CROWNED_RAMA_RE = re.compile(
    r"(?i)\bcrowned\s+(?:\w+\s+){0,3}rama\b|"
    r"\brama\b[^.;]{0,120}\b(?:wears|wearing|under|in)\s+(?:a|an|his)\s+[^.;,]{0,45}"
    r"(?:kiritamukuta|kirita-mukuta|mukuta|crown)\b|\bpitambara\b"
)
_CROWNED_LAKSHMANA_RE = re.compile(
    r"(?i)\bcrowned\s+(?:\w+\s+){0,3}lakshmana\b|"
    r"\blakshmana\b[^.;]{0,120}\b(?:wears|wearing|under|in)\s+(?:a|an|his)\s+[^.;,]{0,45}"
    r"(?:kiritamukuta|kirita-mukuta|mukuta|crown)\b"
)
_SEATED_VALMIKI_RE = re.compile(
    r"(?i)\b(?:seated|cross-legged|meditat\w*|yoga|dhyana)\b"
)
_STANDING_VALMIKI_RE = re.compile(
    r"(?i)\b(?:standing|walking|striding|traveling|wandering)\b"
)


def _clause_matches(prompt: str, name_pat: str, pos_re: re.Pattern, neg_re: re.Pattern) -> bool:
    clauses = re.split(r"(?<=[.!?])\s+|;\s*", prompt or "")
    saw_pos = False
    for cl in clauses:
        if not re.search(name_pat, cl, re.IGNORECASE):
            continue
        if neg_re.search(cl):
            return False
        if pos_re.search(cl):
            saw_pos = True
    return saw_pos


def auto_tag_sheet_variants(
    render_plan: dict,
    repo: dict,
    work_root: Path | None = None,
) -> dict:
    """Sync standing roster prompts and auto-tag exile look variants on `render_plan`."""
    variants: dict[str, dict] = {}
    for vref, vent in (repo.get("sheet_variants") or {}).items():
        if isinstance(vent, dict):
            ref = str(vent.get("flow_ref") or vref).strip()
            if ref:
                variants[ref] = dict(vent)

    standing_prompts: dict[str, str] = {}
    for sec in ("characters", "scenes"):
        for _, ent in (repo.get(sec) or {}).items():
            if isinstance(ent, dict) and ent.get("flow_ref") and ent.get("image_prompt"):
                standing_prompts[str(ent["flow_ref"])] = str(ent["image_prompt"])
    for ref, vent in variants.items():
        if vent.get("image_prompt"):
            standing_prompts[ref] = str(vent["image_prompt"])

    sv_entities: dict = {}
    if work_root is not None:
        sv_path = Path(work_root) / "outputs" / "sheet_verdicts.json"
        if sv_path.is_file():
            try:
                sv = json.loads(sv_path.read_text(encoding="utf-8"))
                sv_entities = sv.get("entities") or {}
            except (json.JSONDecodeError, OSError):
                sv_entities = {}
        for ref, entry in sv_entities.items():
            if not isinstance(entry, dict) or entry.get("verdict") != "PASS":
                continue
            if ref not in variants and (
                "exile" in str(ref).lower()
                or "seated" in str(ref).lower()
                or ref not in standing_prompts
            ):
                variants[str(ref)] = {
                    "name": entry.get("name") or str(ref),
                    "kind": entry.get("kind") or "character",
                    "flow_ref": str(ref),
                    "image_prompt": standing_prompts.get(str(ref), ""),
                }

    roster = render_plan.setdefault("roster", [])
    roster_by_ref = {
        r.get("flow_ref"): r
        for r in roster
        if isinstance(r, dict) and r.get("flow_ref")
    }
    for ref, row in roster_by_ref.items():
        if ref in standing_prompts and row.get("image_prompt") != standing_prompts[ref]:
            row["image_prompt"] = standing_prompts[ref]

    tagged_slots = 0
    variants_added: list[str] = []

    def _ensure_in_roster(var_ref: str) -> None:
        if var_ref in roster_by_ref:
            return
        vent = variants[var_ref]
        new_row = {
            "name": vent.get("name") or var_ref,
            "kind": vent.get("kind") or "character",
            "flow_ref": var_ref,
            "image_prompt": vent.get("image_prompt") or "",
            "sheet_response_id": None,
        }
        roster.append(new_row)
        roster_by_ref[var_ref] = new_row
        variants_added.append(var_ref)

    ref_by_name: dict[str, str] = {}
    for sec in ("characters", "scenes"):
        for _, ent in (repo.get(sec) or {}).items():
            if isinstance(ent, dict) and ent.get("flow_ref"):
                ref = str(ent["flow_ref"]).strip()
                cname = str(ent.get("canonical_name") or "").strip()
                if cname:
                    ref_by_name[comic.norm_key(cname)] = ref
                ref_by_name[comic.norm_key(ref)] = ref

    for slide in render_plan.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        prompt = str(slide.get("muse_prompt") or "")
        rama_exile = _clause_matches(prompt, r"\brama\b", _EXILE_MARKER_RE, _CROWNED_RAMA_RE)
        lak_exile = rama_exile or _clause_matches(
            prompt,
            r"\blakshmana\b",
            _LAKSHMANA_EXILE_RE,
            _CROWNED_LAKSHMANA_RE,
        )
        for sub in slide.get("subjects") or []:
            if not isinstance(sub, dict):
                continue
            name = str(sub.get("name") or "").strip()
            if not name or str(sub.get("kind") or "").lower() == "scene":
                continue
            if name == "Rama" and rama_exile and "RamaExile" in variants:
                if sub.get("sheet") != "RamaExile":
                    sub["sheet"] = "RamaExile"
                    tagged_slots += 1
                _ensure_in_roster("RamaExile")
                continue
            if name == "Lakshmana" and lak_exile and "LakshmanaExile" in variants:
                if sub.get("sheet") != "LakshmanaExile":
                    sub["sheet"] = "LakshmanaExile"
                    tagged_slots += 1
                _ensure_in_roster("LakshmanaExile")
                continue
            base_ref = ref_by_name.get(comic.norm_key(name)) or re.sub(r"[^A-Za-z0-9]+", "", name)
            seated_var = f"{base_ref}Seated"
            if seated_var in variants and _clause_matches(
                prompt,
                rf"\b{re.escape(name)}\b",
                _SEATED_VALMIKI_RE,
                _STANDING_VALMIKI_RE,
            ):
                if sub.get("sheet") != seated_var:
                    sub["sheet"] = seated_var
                    tagged_slots += 1
                _ensure_in_roster(seated_var)

    if variants_added:
        roster.sort(key=lambda r: str(r.get("name") or ""))
    return {
        "tagged_slots": tagged_slots,
        "variants_added_to_roster": variants_added,
    }


def missing_roster_sheets(
    work_root: Path,
    chapter: str,
    slides: list[dict],
    repo: dict,
) -> list[str]:
    """Return sorted flow_refs required by `slides` that lack a finalized sheet."""
    import image_gen as ig
    prelim = comic._render_plan(slides, [], repo)
    auto_tag_sheet_variants(prelim, repo, work_root)
    images = ig.images_dir(Path(work_root) / "outputs", chapter)
    missing: list[str] = []
    for r in prelim.get("roster") or []:
        ref = str(r.get("flow_ref") or "").strip()
        if ref and r.get("image_prompt") and ig.sheet_final(images, ref) is None:
            missing.append(ref)
    return sorted(set(missing))


def validate_design_chunk(
    entities_list: list | None,
    chunk: list[tuple[str, dict, str]],
) -> tuple[dict[str, dict] | None, list[str]]:
    """Match returned entity designs to chunk items and run $0 sheet quality gates."""
    if not isinstance(entities_list, list):
        return None, ["entities output is not a list"]
    by_key: dict[str, dict] = {}
    for entry in entities_list:
        if isinstance(entry, dict) and comic._nonempty_str(entry.get("canonical_name")):
            by_key[comic.norm_key(entry["canonical_name"])] = entry
    got: dict[str, dict] = {}
    problems: list[str] = []
    for sec, item, name in chunk:
        nk = comic.norm_key(name)
        d = by_key.get(nk)
        if not d:
            problems.append(f"missing entity design for {name!r}")
            continue
        img_p = str(d.get("image_prompt") or "").strip()
        muse_p = str(d.get("muse_prompt") or "").strip()
        if not img_p:
            problems.append(f"{name!r}: missing image_prompt")
        if not muse_p:
            problems.append(f"{name!r}: missing muse_prompt")
        if img_p:
            ent_type = sec[:-1] if sec.endswith("s") else sec
            role_txt = " ".join(
                str(x or "") for x in (item.get("description"), d.get("description"), name)
            )
            sfatal, swarn = sloop.prescan_sheet_prompt(
                img_p, entity_type=ent_type, role=role_txt
            )
            for f in sfatal:
                problems.append(f"{name!r} image_prompt: {f}")
            for w in swarn:
                problems.append(f"{name!r} image_prompt: {w}")
        if muse_p and sloop.CHIN_MUDRA.search(muse_p):
            problems.append(
                f"{name!r} muse_prompt: literal-token trap 'chin-mudra' - use open palm-outward gesture instead"
            )
        if img_p and muse_p:
            got[nk] = d
    if problems or len(got) != len(chunk):
        return None, problems or ["design count mismatch"]
    return got, []


def validate_hindi_chunk(
    translations: list | None,
    chunk: list[dict],
) -> tuple[dict[int, dict] | None, list[str]]:
    """Validate Stage H flat translation items against `_hindi_need` chunk spec."""
    if not isinstance(translations, list):
        return None, ["translations output is not a list"]
    want = {item["slide"]: list(item["fields"].keys()) for item in chunk}
    by_slide: dict[int, dict] = {}
    for entry in translations:
        if isinstance(entry, dict) and entry.get("slide") in want:
            by_slide[entry["slide"]] = entry
    got: dict[int, dict] = {}
    problems: list[str] = []
    for sn, keys in want.items():
        entry = by_slide.get(sn)
        if not entry:
            problems.append(f"missing Hindi translation for slide {sn}")
            continue
        fields_out: dict[str, str] = {}
        for k in keys:
            val = str(entry.get(k) or "").strip()
            if not val:
                problems.append(f"slide {sn}: missing/empty `{k}`")
            elif not _DEVANAGARI_RE.search(val):
                problems.append(
                    f"slide {sn}: `{k}` contains no Devanagari script (must be Hindi)"
                )
            else:
                fields_out[k] = val
        if len(fields_out) == len(keys):
            got[sn] = fields_out
    if problems or len(got) != len(chunk):
        return None, problems or ["hindi chunk mismatch"]
    return got, []


def build_chapter_info_prompt(chapter: str, narration_en: str) -> str:
    """Compact prompt to generate `chapter_info_<chapter>.json` for Ch.7+ metadata."""
    system = (
        "You write concise YouTube and Spotify episode metadata copy for the "
        "bilingual Hindi + English mythology channel 'Katha & Clarity' "
        "(separate English and Hindi podcast feeds; starting with the Ramayana).\n"
        "Rules:\n"
        "- `topic_en`: crisp 5-10 word chapter topic title in English (<= 55 chars, "
        "no 'Book X - Chapter Y' prefix, no '(English)' suffix).\n"
        "- `topic_hi`: matching crisp topic title in modern Hindi Devanagari (<= 60 chars).\n"
        "- `blurb_en`: 1-2 sentence hook summarizing this chapter's core story + reflection "
        "(<= 220 chars, plain modern English).\n"
        "- `blurb_hi`: matching 1-2 sentence hook in natural modern Hindi Devanagari "
        "(<= 240 chars).\n"
        "- Ground ONLY in the narration text below. No clickbait or invented events."
    )
    return wrap_prompt(
        system,
        f"CHAPTER ID: {chapter}\n\nENGLISH NARRATION:\n{narration_en[:8000]}",
    )
