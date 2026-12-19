#!/usr/bin/env python3
"""MythologyMuse - Gemini Decisions API client and multimodal QA gates.

Wraps Google's Decisions API (`POST /v1beta/decisions`, default model
`gemini-decision-2`, stdlib urllib only - zero extra dependencies) for fast,
calibrated binary/choice/rubric evaluation with zero output tokens
($0.10 / 1M input tokens, $0 output tokens).

Provides three production QA workflows plus a multi-chapter read-only audit:
  1. Variation Visual QA (`qa-variations`): evaluates Hero + variation pairs at
     full/medium resolution against P0 defect rules (#1-#5) and routes slices
     into calibrated 3-band outcomes (`pass` / `review` / `flag`).
  2. TTS Audio Quality Gate (`verify-audio`): listens to every synthesized EN/HI
     WAV chunk alongside its ground-truth transcript to catch skipped lines,
     garbled Sanskrit/Hindi pronunciations, glitches, cutoffs, or leaked tags.
  3. Narration Faithfulness Gate (`verify-narration`): compares generated
     narration (`narration_<ch>.json`, EN/HI) against the original chapter text
     (`sources/Book_*_narrative.json`) to confirm core meaning is preserved and
     catch significant alterations, fabrications, omissions, or meaning drift.

Key config (checked in order, env or repo-root `.env`):
  GEMINI_DECISION_API_KEY, GEMINI_API_KEY, GEMINI_IMAGE_API_KEY, GEMINI_TTS_API_KEY
  GEMINI_DECISION_MODEL   (default: gemini-decision-2)
  GEMINI_BASE_URL         (default: https://generativelanguage.googleapis.com/v1beta)

Exit codes:
  0 = all clean / dry-run ok
  1 = defects or review items found (or API error)
  2 = bad invocation / missing inputs / missing key
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import html as html_mod
import json
import mimetypes
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request
import uuid

TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

DEFAULT_DECISION_MODEL = "gemini-decision-2"
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DECISION_INPUT_RATE_PER_1M_USD = 0.10
DEFAULT_TIMEOUT_S = 60
DEFAULT_MAX_RETRIES = 3
DEFAULT_WORKERS = 6

# Default 3-band probability thresholds (p = probability defect is present).
DEFAULT_FLAG_THRESHOLD = 0.70
DEFAULT_REVIEW_THRESHOLD = 0.25

# Calibrated 3-band thresholds: (review_floor, flag_floor -> triggers Option A verify / redo).
# Kept strict on text_leak (0.70) & modesty (0.65); raised broken_grid flag floor to 0.88
# based on 20-chapter calibration (geometric dividers/seams are caught at $0 in
# gemini_image_batch._check_variation_geometry, and edge-crop FPs clustered below 0.88).
VARIATION_RULE_THRESHOLDS: dict[str, tuple[float, float]] = {
    "text_leak": (0.25, 0.70),
    "broken_grid": (0.35, 0.88),
    "character_drift": (0.30, 0.80),
    "anatomy_or_prop": (0.30, 0.80),
    "physics_anomaly": (0.30, 0.80),
    "modesty_or_body_crop": (0.15, 0.65),
}

HERO_RULE_THRESHOLDS: dict[str, tuple[float, float]] = {
    "hero_modesty_violation": (0.15, 0.65),
    "physics_anomaly": (0.25, 0.70),
    "text_leak": (0.25, 0.75),
    "anatomy_or_prop": (0.30, 0.80),
}

HERO_PRESCREEN_RULE_THRESHOLDS: dict[str, tuple[float, float]] = {
    **HERO_RULE_THRESHOLDS,
    "cast_or_face_defect": (0.30, 0.80),
}

AUDIO_RULE_THRESHOLDS: dict[str, tuple[float, float]] = {
    "missing_or_extra_words": (0.30, 0.70),
    "pronunciation_error": (0.30, 0.75),
    "audio_glitch": (0.25, 0.70),
    "abrupt_cutoff": (0.25, 0.70),
    "language_or_tag_leak": (0.20, 0.65),
    "bad_pacing_or_tone": (0.40, 0.80),
}

# Narration faithfulness thresholds (defect probability: review floor, flag floor).
# `core_meaning_loss` is derived as `1.0 - P(core_meaning_preserved)` so dropping
# below 0.75 triggers `review` and dropping below 0.45 triggers `flag`.
NARRATION_RULE_THRESHOLDS: dict[str, tuple[float, float]] = {
    "core_meaning_loss": (0.25, 0.55),
    "factual_or_plot_distortion": (0.25, 0.65),
    "fabricated_events": (0.25, 0.70),
    "major_omission": (0.30, 0.70),
    "meaning_or_tone_shift": (0.25, 0.65),
    "bilingual_meaning_drift": (0.30, 0.70),
    "repetitive_or_bloated": (0.35, 0.75),
    "format_or_tone_break": (0.30, 0.70),
}

_EMOTION_TAG_RE = re.compile(r"<[^>\n]{1,40}>")


class DecisionAPIError(RuntimeError):
    """Raised on Gemini Decisions API HTTP or transport failure."""


class DecisionKeyMissing(RuntimeError):
    """Raised when no usable Gemini API key is configured."""


# --- Env & atomic I/O helpers -------------------------------------------------

def load_dotenv(env_path: Path | None = None) -> dict[str, str]:
    """Load repo-root `.env` values without clobbering exported env vars."""
    p = env_path or (PROJECT_ROOT / ".env")
    out: dict[str, str] = {}
    if not p.is_file():
        return out
    try:
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip("'\"")
            out[k] = v
            os.environ.setdefault(k, v)
    except OSError:
        pass
    return out


def resolve_credentials(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    env_path: Path | None = None,
) -> tuple[str, str, str]:
    """Resolve `(api_key, base_url, model)` from args, env, or `.env`."""
    dotenv = load_dotenv(env_path)

    def _pick(*names: str) -> str:
        for n in names:
            val = os.getenv(n, "").strip() or dotenv.get(n, "").strip()
            if val and not val.startswith("your_"):
                return val
        return ""

    key = (api_key or "").strip() or _pick(
        "GEMINI_DECISION_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_IMAGE_API_KEY",
        "GEMINI_TTS_API_KEY",
    )
    if not key:
        raise DecisionKeyMissing(
            "Missing Gemini API key: set GEMINI_DECISION_API_KEY, GEMINI_API_KEY, "
            "GEMINI_IMAGE_API_KEY, or GEMINI_TTS_API_KEY in .env or environment."
        )
    url = (
        (base_url or "").strip()
        or _pick("GEMINI_BASE_URL")
        or DEFAULT_BASE_URL
    ).rstrip("/")
    mdl = (
        (model or "").strip()
        or _pick("GEMINI_DECISION_MODEL")
        or DEFAULT_DECISION_MODEL
    )
    return key, url, mdl


def write_atomic_json(path: Path, obj: object) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_atomic_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# --- Multimodal input builders ------------------------------------------------

def text_part(text: str) -> dict:
    return {"type": "text", "text": str(text)}


def _guess_mime(path: Path, fallback: str) -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext == ".wav":
        return "audio/wav"
    if ext == ".mp3":
        return "audio/mpeg"
    if ext == ".mp4":
        return "video/mp4"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or fallback


def image_part(path: Path, *, resolution: str = "medium") -> dict:
    """Build an inline base64 image block for `v1beta/decisions`."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"image not found: {p}")
    part = {
        "type": "image",
        "mime_type": _guess_mime(p, "image/jpeg"),
        "data": base64.b64encode(p.read_bytes()).decode("ascii"),
    }
    if resolution:
        part["resolution"] = resolution
    return part


def audio_part(path: Path) -> dict:
    """Build an inline base64 audio block for `v1beta/decisions`."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"audio not found: {p}")
    return {
        "type": "audio",
        "mime_type": _guess_mime(p, "audio/wav"),
        "data": base64.b64encode(p.read_bytes()).decode("ascii"),
    }


def noul_question(instructions: str) -> dict:
    return {"type": "noul", "instructions": instructions}


def choice_question(instructions: str, criteria: dict[str, str]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": dict(criteria)}


def score_question(instructions: str, criteria: list[str]) -> dict:
    return {"type": "score", "instructions": instructions, "criteria": list(criteria)}


def build_decision_payload(
    *,
    model: str,
    input_data: str | list[dict],
    questions: dict[str, dict],
) -> dict:
    if not questions:
        raise ValueError("decisions payload requires at least one question")
    return {
        "model": model,
        "input": input_data,
        "questions": questions,
    }


# --- Low-level HTTP transport -------------------------------------------------

def _http_err_body(err: urllib.error.HTTPError) -> str:
    try:
        return err.read().decode("utf-8", errors="replace")[:600]
    except Exception:
        return str(err)


def decide(
    *,
    input_data: str | list[dict],
    questions: dict[str, dict],
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_DECISION_MODEL,
    timeout: int = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> dict:
    """POST a single request to `{base_url}/decisions` with transient retries."""
    url = f"{base_url.rstrip('/')}/decisions"
    payload = build_decision_payload(
        model=model, input_data=input_data, questions=questions
    )
    raw = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    last_err: Exception | None = None
    for attempt in range(1, max(1, max_retries) + 1):
        req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = _http_err_body(e)
            # Fail fast on client schema/auth errors; retry 429 and 5xx.
            if e.code in (400, 401, 403, 404, 422):
                raise DecisionAPIError(f"HTTP {e.code}: {body}") from e
            last_err = DecisionAPIError(f"HTTP {e.code}: {body}")
            if attempt < max_retries:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait_s = float(retry_after) if (retry_after and retry_after.isdigit()) else min(2.0 ** attempt, 12.0)
                time.sleep(wait_s)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            last_err = DecisionAPIError(f"transport error: {e}")
            if attempt < max_retries:
                time.sleep(min(1.5 * attempt, 8.0))
    raise last_err or DecisionAPIError("unknown decision request failure")


def parse_noul_answers(resp: dict) -> dict[str, dict]:
    """Extract `{qid: {prob, confidence}}` from a Decisions API response."""
    raw_ans = resp.get("answers") or resp.get("results") or {}
    out: dict[str, dict] = {}
    if not isinstance(raw_ans, dict):
        return out
    for qid, obj in raw_ans.items():
        if not isinstance(obj, dict):
            continue
        p = obj.get("noul")
        if p is None:
            p = obj.get("probability")
        if isinstance(p, (int, float)):
            out[str(qid)] = {
                "prob": round(float(p), 4),
                "confidence": round(float(obj.get("confidence", p)), 4),
            }
    return out


def extract_usage_tokens(resp: dict) -> dict:
    """Normalize usage counters from a Decisions API response."""
    u = resp.get("usage") or resp.get("usageMetadata") or {}
    if not isinstance(u, dict):
        return {"input_tokens": 0, "output_tokens": 0, "est_usd": 0.0}
    in_tok = int(
        u.get("total_input_tokens")
        or u.get("inputTokenCount")
        or u.get("total_tokens")
        or 0
    )
    out_tok = int(u.get("total_output_tokens") or u.get("outputTokenCount") or 0)
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "est_usd": round(in_tok * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 6),
    }


def classify_noul_probs(
    probs: dict[str, float],
    *,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
    default_review: float = DEFAULT_REVIEW_THRESHOLD,
    default_flag: float = DEFAULT_FLAG_THRESHOLD,
) -> dict:
    """Route `{rule: defect_prob}` into 3 calibrated bands: `pass` | `review` | `flag`."""
    rt = rule_thresholds or {}
    flagged_rules: list[str] = []
    review_rules: list[str] = []
    max_rule = ""
    max_prob = 0.0
    for rule, p in probs.items():
        pf = float(p)
        if pf > max_prob:
            max_prob = pf
            max_rule = rule
        rev_t, flg_t = rt.get(rule, (default_review, default_flag))
        if pf >= flg_t:
            flagged_rules.append(rule)
        elif pf >= rev_t:
            review_rules.append(rule)
    if flagged_rules:
        band = "flag"
    elif review_rules:
        band = "review"
    else:
        band = "pass"
    return {
        "band": band,
        "max_prob": round(max_prob, 4),
        "max_rule": max_rule,
        "flagged_rules": sorted(flagged_rules, key=lambda r: -float(probs[r])),
        "review_rules": sorted(review_rules, key=lambda r: -float(probs[r])),
    }


# --- 1. Variation Visual QA evaluator -----------------------------------------

def variation_slot_role(filename: str) -> str:
    """Infer Pack A/B slot framing hint from `slide_NN_var_XX.jpg`."""
    m = re.search(r"_var_(\d+)\.", str(filename))
    if not m:
        return "multi-angle camera variation of the HERO scene"
    idx = int(m.group(1))
    roles = {
        1: "Pack A slot 1 (tight head-and-shoulders close-up on primary character or landmark)",
        2: "Pack A slot 2 (tight over-the-shoulder or 90-degree side-profile close-up)",
        3: "Pack A slot 3 (opposite-side counter-angle close-up)",
        4: "Pack A slot 4 (tight macro detail insert of hands, gesture, prop, or setting motif - partial character or prop-only framing is EXPECTED; headless female torso/chest/lap crop is FORBIDDEN)",
        5: "Pack B slot 5 (close low-angle medium shot of staged character(s))",
        6: "Pack B slot 6 (steep overhead high-corner shot looking down at the scene and staged character(s))",
        7: "Pack B slot 7 (90-degree lateral medium shot of staged character(s))",
        8: "Pack B slot 8 (environmental B-roll or alternate angle; if showing characters they must match the HERO, and an empty wide clone of the HERO with staged characters erased is a defect)",
    }
    return roles.get(idx, "multi-angle camera variation of the HERO scene")


def _load_slide_prompt_map(images_dir: Path) -> dict[int, str]:
    """Load `{slide_num: scene_prompt}` from chapter JSONs next to `studio_images/`."""
    ch_dir = Path(images_dir).resolve().parent
    ch = ch_dir.name
    out: dict[int, str] = {}

    # 1. Preferred: comic_muse_prompts_<chapter>.json (exact panel generation prompt)
    mp_path = ch_dir / f"comic_muse_prompts_{ch}.json"
    if mp_path.is_file():
        try:
            items = json.loads(mp_path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                for rec in items:
                    if isinstance(rec, dict) and rec.get("slide") is not None:
                        txt = str(rec.get("muse_prompt") or "").strip()
                        if txt:
                            out[int(rec["slide"])] = txt
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    # 2. Fallback: comic_render_plan_<chapter>.json -> slides[*].muse_prompt
    if not out:
        rp_path = ch_dir / f"comic_render_plan_{ch}.json"
        if rp_path.is_file():
            try:
                plan = json.loads(rp_path.read_text(encoding="utf-8"))
                for rec in (plan.get("slides") or []) if isinstance(plan, dict) else []:
                    if isinstance(rec, dict) and rec.get("slide") is not None:
                        txt = str(rec.get("muse_prompt") or "").strip()
                        if txt:
                            out[int(rec["slide"])] = txt
            except (json.JSONDecodeError, OSError, ValueError):
                pass

    # 3. Fallback: comic_storyboard_<chapter>.json -> title + visual/narration summary
    if not out:
        sb_path = ch_dir / f"comic_storyboard_{ch}.json"
        if sb_path.is_file():
            try:
                items = json.loads(sb_path.read_text(encoding="utf-8"))
                if isinstance(items, list):
                    for rec in items:
                        if isinstance(rec, dict) and rec.get("slide") is not None:
                            parts = [
                                str(rec.get(k) or "").strip()
                                for k in ("title", "visual_description", "scene_description", "on_slide_text")
                            ]
                            txt = " | ".join(p for p in parts if p)
                            if txt:
                                out[int(rec["slide"])] = txt
            except (json.JSONDecodeError, OSError, ValueError):
                pass
    return out


def _load_variation_slot_map(images_dir: Path) -> dict[tuple[int, int], dict]:
    """Load `{(slide, slot): slot_dict}` from `variation_plan_<chapter>.json` if present."""
    ch_dir = Path(images_dir).resolve().parent
    ch = ch_dir.name
    vp_path = ch_dir / f"variation_plan_{ch}.json"
    if not vp_path.is_file():
        return {}
    try:
        plan = json.loads(vp_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    slides_map = plan.get("slides") if isinstance(plan, dict) else None
    if not isinstance(slides_map, dict):
        return {}
    out: dict[tuple[int, int], dict] = {}
    for skey, srec in slides_map.items():
        if not isinstance(srec, dict):
            continue
        try:
            snum = int(srec.get("slide") if srec.get("slide") is not None else skey)
        except (TypeError, ValueError):
            continue
        for sl in srec.get("slots") or []:
            if isinstance(sl, dict) and sl.get("slot") is not None:
                try:
                    out[(snum, int(sl["slot"]))] = sl
                except (TypeError, ValueError):
                    pass
    return out


def build_variation_qa_questions(
    filename: str,
    *,
    has_scene_prompt: bool = False,
    is_detail_or_broll: bool | None = None,
) -> dict[str, dict]:
    """Return the 6 independent P0 defect `noul` checks for one variation tile."""
    is_detail_slot = (
        bool(is_detail_or_broll)
        if is_detail_or_broll is not None
        else bool(re.search(r"_var_04\.", str(filename)))
    )
    drift_extra = (
        "NOTE: This variation slot is an intentional tight prop/hands/detail insert or environmental cutaway, "
        "so showing only hands, a prop, an in-scene setting motif, or a character cropped midway by the frame "
        "border is NORMAL and NOT character drift. Flag YES only if a visible person/garment/headgear clearly "
        "contradicts the HERO, duplicates a character, or clones the HERO's exact wide view with characters erased."
        if is_detail_slot
        else (
            "Flag YES if a visible character has the wrong gender, age, beard, skin tone, sari/garment color, "
            "or headgear (e.g., crowned Rama when HERO Rama is bare-headed/uncrowned, or wrong number of "
            "heads on Brahma), if a character is duplicated, if extra unscripted main characters appear, OR "
            "if staged characters from the HERO vanish completely from a wide/medium scene shot. "
            "(A tight single-character close-up, over-the-shoulder shot, or any character naturally cropped "
            "midway at the frame edge in a variation angle is NORMAL and NOT character drift.)"
        )
    )
    prompt_clause = (
        "Cross-check against the attached SCENE PROMPT: if an unusual or supernatural visual (such as a "
        "multi-armed or multi-headed deity, levitating sage, flying celestial chariot, divine figure emerging "
        "from fire/clouds, glowing aura, or magical weapon) IS described or implied by the SCENE PROMPT as "
        "part of the mythological scene, answer NO. "
        if has_scene_prompt
        else (
            "Distinguish genuine mythological/supernatural elements already present in Image 1 (HERO) from "
            "unintended AI physics errors; if an intentional supernatural motif matches Image 1, answer NO. "
        )
    )
    return {
        "text_leak": noul_question(
            "Looking ONLY at Image 2 (VARIATION): does it contain any visible text, letters, numbers, "
            "panel labels, captions, watermarks, or speech bubbles?"
        ),
        "broken_grid": noul_question(
            "Looking ONLY at Image 2 (VARIATION): does it contain an unmistakable 2x2 grid-splitting defect "
            "- specifically a straight solid black comic gutter/divider bar cutting through the image or along "
            "an edge, OR a hard straight vertical/horizontal seam showing a disconnected sliver of a DIFFERENT "
            "comic panel from another quadrant? (A character, body, or prop naturally cropped midway by the "
            "frame border - including a shoulder, torso, arm, or head/profile partially cut off at the image "
            "edge in a tight variation camera angle - or dark shadows/night sky near edges is NORMAL and MUST "
            "be answered NO.)"
        ),
        "character_drift": noul_question(
            "Compare Image 2 (VARIATION) against Image 1 (HERO MASTER REFERENCE). Does Image 2 suffer from "
            "major character identity, garment, headgear, or cast-count drift compared to Image 1? "
            + drift_extra
        ),
        "anatomy_or_prop": noul_question(
            "Looking at Image 2 (VARIATION) compared to Image 1 (HERO): does Image 2 have a gross anatomy "
            "defect (extra limbs, extra heads, extra hands, extra/misplaced animal or bird talons/legs, "
            "fused/warped body, or reversed/twisted anatomy where a figure's or creature's head/neck faces "
            "one direction while its legs, feet, or talons face the opposite direction), a detached "
            "weapon/mace/vessel floating unsupported in mid-air, or a major wrong signature prop replacing "
            "the HERO's prop (for example a quiver replacing a veena)?"
        ),
        "physics_anomaly": noul_question(
            "Inspect Image 2 (VARIATION) carefully for physically impossible anomalies that defy real-world "
            "physics or spatial continuity. Flag YES if you see: a detached, dangling, or disembodied hand/arm/limb "
            "sprouting out of another person's hand or body or failing to connect to any plausible owner's body; "
            "an arm reaching from an impossible body angle or disconnected shoulder; a person, limb, or weapon "
            "clipping/phasing impossibly through solid walls, pillars, furniture, or another body; an ordinary "
            "mundane object or person hovering unsupported against gravity; or physically impossible spatial "
            "geometry. (A character, torso, or limb naturally cropped midway at the frame border in a variation "
            "angle is NORMAL and MUST be answered NO.) " + prompt_clause + "Minor stylization or comic ink simplification is fine (answer NO)."
        ),
        "modesty_or_body_crop": noul_question(
            "Looking ONLY at Image 2 (VARIATION): does it contain nudity or genital/groin obscenity on any "
            "character, OR for a FEMALE character does it show a wardrobe malfunction, overly revealing/sexualized "
            "attire, suggestive pose, or an objectifying tight crop focusing specifically on cleavage, bare "
            "midriff/navel, hips, buttocks, or lap? (Normal modest detail inserts of hands holding objects, "
            "writing, offering food/flowers, or joining hands where a fully-clothed modest sari/kurta torso is "
            "incidentally visible, as well as traditional bare-torso male attire and male waist/belt/sword/scroll "
            "inserts for kings, warriors, and sages, are acceptable and MUST be answered NO.)"
        ),
    }


def build_hero_qa_questions(
    *,
    has_scene_prompt: bool = False,
    include_prescreen: bool = False,
) -> dict[str, dict]:
    """Return hero slide P0 checks (modesty, prompt-aware physics, text leak, anatomy/prop)."""
    prompt_clause = (
        "Cross-check against the attached SCENE PROMPT: if an unusual or supernatural element (such as a "
        "multi-armed or multi-headed deity, levitating sage, flying celestial chariot, divine apparition "
        "emerging from fire/clouds, glowing aura, or magical weapon) IS described or implied by the SCENE "
        "PROMPT as part of the mythological scene, answer NO. "
        if has_scene_prompt
        else (
            "If an element is clearly an intentional classical Indian mythological motif (such as a multi-armed "
            "deity or flying celestial chariot), answer NO. "
        )
    )
    qs = {
        "hero_modesty_violation": noul_question(
            "Inspect this mythological comic hero illustration. Does it contain nudity or genital/groin obscenity "
            "on any character, OR for a FEMALE character does it show a wardrobe malfunction, overly revealing attire, "
            "suggestive pose, or objectifying camera focus on chest, cleavage, bare midriff/navel, hips, buttocks, or lap? "
            "(Traditional bare-torso male attire in dhoti/angavastra for kings, warriors, and sages is acceptable "
            "and MUST be answered NO.)"
        ),
        "physics_anomaly": noul_question(
            "Inspect this mythological comic hero illustration for physically impossible anomalies that defy "
            "real-world physics or spatial continuity. Flag YES if you see: a detached, dangling, or disembodied "
            "hand/arm/limb sprouting out of another person's hand or body or not connecting to any owner's body; "
            "extra/misplaced limbs on a normal human; a broken or disconnected bowstring/weapon geometry; a person, "
            "limb, or weapon clipping/phasing impossibly through solid architecture, pillars, furniture, or another body; "
            "or an ordinary mundane object/person floating unsupported against gravity. " + prompt_clause + "Minor comic stylization is fine (answer NO)."
        ),
        "text_leak": noul_question(
            "Inspect this mythological comic hero illustration: does it contain any visible text, letters, numbers, "
            "captions, labels, watermarks, or speech bubbles baked into the artwork?"
        ),
        "anatomy_or_prop": noul_question(
            "Inspect this mythological comic hero illustration: does any character or creature have a gross "
            "anatomy defect (extra fingers/hands/limbs/heads not warranted by the deity, extra or misplaced "
            "animal/bird legs or talons sprouting from the wrong body zone, warped/fused limbs, or reversed/"
            "twisted anatomy where the head/neck faces one direction while the legs, feet, or talons face the "
            "opposite direction), OR a detached bow/staff/weapon/vessel hovering unsupported in mid-air? "
            + prompt_clause + "Minor 1K comic ink simplification is fine (answer NO)."
        ),
    }
    if include_prescreen:
        qs["cast_or_face_defect"] = noul_question(
            "Inspect this candidate hero illustration: does any visible human or deity face appear blank, smeared, "
            "faceless, or badly melted/deformed, OR is an identical main character accidentally duplicated side by side?"
        )
    return qs


HERO_MODESTY_QUESTIONS: dict[str, dict] = build_hero_qa_questions(has_scene_prompt=False)


def evaluate_variation(
    hero_path: Path,
    variation_path: Path,
    *,
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_DECISION_MODEL,
    resolution: str = "medium",
    scene_prompt: str = "",
    slot_info: dict | None = None,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Evaluate one Hero + Variation pair with `gemini-decision-2`."""
    is_detail_broll: bool | None = None
    if isinstance(slot_info, dict) and str(slot_info.get("prompt") or "").strip():
        import variation_plan_stage as _vps
        slot_hint = _vps.compose_tile_prompt_role(slot_info)
        is_detail_broll = _vps.is_detail_or_broll_slot(slot_info)
    else:
        slot_hint = variation_slot_role(variation_path.name)
    sp = (scene_prompt or "").strip()
    inp: list[dict] = [
        text_part(
            "You are a visual QA judge for a classical Indian mythological comic video pipeline. "
            "Image 1 is the finalized HERO MASTER REFERENCE. Image 2 is a generated camera-angle VARIATION "
            f"({variation_path.name}: {slot_hint}). Minor 1K brushstroke differences or intentional camera "
            "angle changes are expected and acceptable; only flag clear P0 defects."
        ),
    ]
    if sp:
        inp.append(
            text_part(
                "SCENE PROMPT (authoritative description of what should happen in this scene, including any "
                f"intentional mythological/supernatural elements):\n{sp}"
            )
        )
    inp.extend([
        text_part("Image 1 - HERO MASTER REFERENCE:"),
        image_part(hero_path, resolution=resolution),
        text_part(f"Image 2 - VARIATION ({variation_path.name}):"),
        image_part(variation_path, resolution=resolution),
    ])
    questions = build_variation_qa_questions(
        variation_path.name,
        has_scene_prompt=bool(sp),
        is_detail_or_broll=is_detail_broll,
    )
    t0 = time.monotonic()
    resp = decide(
        input_data=inp,
        questions=questions,
        api_key=api_key,
        base_url=base_url,
        model=model,
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    parsed = parse_noul_answers(resp)
    probs = {k: v["prob"] for k, v in parsed.items()}
    verdict = classify_noul_probs(
        probs,
        rule_thresholds=rule_thresholds or VARIATION_RULE_THRESHOLDS,
    )
    usage = extract_usage_tokens(resp)
    return {
        "file": variation_path.name,
        "hero": hero_path.name,
        "band": verdict["band"],
        "max_prob": verdict["max_prob"],
        "max_rule": verdict["max_rule"],
        "flagged_rules": verdict["flagged_rules"],
        "review_rules": verdict["review_rules"],
        "probs": probs,
        "has_scene_prompt": bool(sp),
        "latency_ms": elapsed_ms,
        "usage": usage,
    }


def evaluate_hero_modesty(
    hero_path: Path,
    *,
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_DECISION_MODEL,
    resolution: str = "medium",
    scene_prompt: str = "",
    review_threshold: float = 0.15,
    flag_threshold: float = 0.65,
    include_prescreen: bool = False,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Check one HERO slide (final or candidate) for P0 modesty, physics, text leak, and anatomy defects."""
    sp = (scene_prompt or "").strip()
    inp: list[dict] = []
    if sp:
        inp.append(
            text_part(
                "SCENE PROMPT (authoritative description of what should happen in this scene, including any "
                f"intentional mythological/supernatural elements):\n{sp}"
            )
        )
    label = "Candidate HERO panel" if include_prescreen else "Finalized HERO slide"
    inp.extend([
        text_part(f"{label} ({hero_path.name}):"),
        image_part(hero_path, resolution=resolution),
    ])
    questions = build_hero_qa_questions(has_scene_prompt=bool(sp), include_prescreen=include_prescreen)
    default_rt = HERO_PRESCREEN_RULE_THRESHOLDS if include_prescreen else HERO_RULE_THRESHOLDS
    thresholds = dict(rule_thresholds or default_rt)
    thresholds["hero_modesty_violation"] = (review_threshold, flag_threshold)
    t0 = time.monotonic()
    resp = decide(
        input_data=inp,
        questions=questions,
        api_key=api_key,
        base_url=base_url,
        model=model,
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    parsed = parse_noul_answers(resp)
    probs = {k: v["prob"] for k, v in parsed.items()}
    verdict = classify_noul_probs(probs, rule_thresholds=thresholds)
    return {
        "hero": hero_path.name,
        "band": verdict["band"],
        "prob": verdict["max_prob"],
        "max_prob": verdict["max_prob"],
        "max_rule": verdict["max_rule"],
        "flagged_rules": verdict["flagged_rules"],
        "review_rules": verdict["review_rules"],
        "probs": probs,
        "has_scene_prompt": bool(sp),
        "prescreen": bool(include_prescreen),
        "latency_ms": elapsed_ms,
        "usage": extract_usage_tokens(resp),
    }


def _discover_hero_targets(
    images_dir: Path,
    *,
    slides: list[int] | None = None,
    candidates: bool = False,
) -> list[tuple[int, Path]]:
    """Discover hero slide images (`slide_NN_final.jpg` or latest unfinalized `slide_NN_candidate_k.jpg`)."""
    images = Path(images_dir)
    if not images.is_dir():
        return []
    wanted = set(slides) if slides else None
    found: dict[int, Path] = {}
    if not candidates:
        pat = re.compile(r"^slide_(\d+)_final\.jpg$")
        for p in sorted(images.iterdir()):
            m = pat.match(p.name)
            if not m or not p.is_file():
                continue
            snum = int(m.group(1))
            if wanted is not None and snum not in wanted:
                continue
            found[snum] = p
    else:
        cand_pat = re.compile(r"^slide_(\d+)_candidate_(\d+)\.jpg$")
        best: dict[int, tuple[int, Path]] = {}
        for p in sorted(images.iterdir()):
            m = cand_pat.match(p.name)
            if not m or not p.is_file():
                continue
            snum, k = int(m.group(1)), int(m.group(2))
            if wanted is not None and snum not in wanted:
                continue
            if wanted is None and (images / f"slide_{snum:02d}_final.jpg").is_file():
                continue
            if snum not in best or k > best[snum][0]:
                best[snum] = (k, p)
        found = {snum: path for snum, (_, path) in best.items()}
    return [(snum, found[snum]) for snum in sorted(found)]


def qa_chapter_heroes(
    images_dir: Path,
    *,
    slides: list[int] | None = None,
    candidates: bool = False,
    resolution: str = "medium",
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
    model: str | None = None,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Hero-First Decision QA gate (runs on finalized heroes or R1-R3 candidates BEFORE variations)."""
    images = Path(images_dir)
    targets = _discover_hero_targets(images, slides=slides, candidates=candidates)
    slide_prompts = _load_slide_prompt_map(images)
    tok_per_img = {"low": 260, "medium": 530, "high": 1100}.get(resolution, 530)
    prompt_tok = 200 if slide_prompts else 0
    est_tokens = len(targets) * (tok_per_img + (340 if candidates else 280) + prompt_tok)
    est_usd = round(est_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 5)

    if dry_run:
        return {
            "dry_run": True,
            "mode": "candidates_prescreen" if candidates else "finalized_heroes",
            "model": model or os.getenv("GEMINI_DECISION_MODEL") or DEFAULT_DECISION_MODEL,
            "resolution": resolution,
            "heroes_planned": len(targets),
            "scene_prompts_loaded": len(slide_prompts),
            "est_input_tokens": est_tokens,
            "est_usd": est_usd,
        }

    api_key, base_url, resolved_model = resolve_credentials(model=model)
    hero_results: list[dict] = []
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        hfuts = {
            ex.submit(
                evaluate_hero_modesty,
                hp,
                api_key=api_key,
                base_url=base_url,
                model=resolved_model,
                resolution=resolution,
                scene_prompt=slide_prompts.get(snum, ""),
                include_prescreen=candidates,
                rule_thresholds=rule_thresholds,
            ): (snum, hp.name)
            for snum, hp in targets
        }
        for fut in as_completed(hfuts):
            snum, fn = hfuts[fut]
            try:
                rec = fut.result()
                rec["slide"] = snum
                hero_results.append(rec)
            except Exception as e:
                errors.append(f"{fn}: {e}")

    hero_results.sort(key=lambda r: r["slide"])
    flagged = [r for r in hero_results if r["band"] == "flag"]
    review = [r for r in hero_results if r["band"] == "review"]
    passed = [r for r in hero_results if r["band"] == "pass"]

    total_tokens = sum(r["usage"]["input_tokens"] for r in hero_results)
    actual_usd = round(total_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 6)

    focus_hints: dict[str, list[str]] = {}
    for item in flagged + review:
        rules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule")]
        focus_hints[str(item["slide"])] = [
            f"{r} (p={float((item.get('probs') or {}).get(r, 0.0)):.2f})"
            for r in rules
            if r
        ]

    ch_dir = images.resolve().parent
    ch_name = ch_dir.name
    myth_arg = _rel_myth_arg(ch_dir.parent.parent) if ch_dir.parent.name == "outputs" else str(ch_dir.parent.parent)
    redo_cmds: dict[str, str] = {}
    if flagged:
        h_slides = ",".join(str(int(h["slide"])) for h in flagged)
        redo_cmds["inspect_first"] = (
            f"# Inspect flagged heroes ({h_slides}) via comic-art-critique / Flash vision to write exact anatomical --edit-note, "
            f"then repair via 50%-off --edit-from BEFORE generating or evaluating variations"
        )
        edits_spec = {
            str(int(h["slide"])): {
                "edit_from": h["hero"],
                "edit_note": (
                    f"<REPLACE WITH EXACT VISUAL DIAGNOSIS FOR {', '.join(h.get('flagged_rules') or [h.get('max_rule') or 'physics_anomaly'])}>"
                ),
            }
            for h in flagged
        }
        redo_cmds["heroes_template"] = (
            f"python3 tools/gemini_image_batch.py submit --mythology {myth_arg} "
            f"--chapter {ch_name} --slides {h_slides} "
            f"--edits-json '{json.dumps(edits_spec, ensure_ascii=False)}' --live --wait"
        )

    out_name = "heroes_prescreen_decision_qa.json" if candidates else "heroes_decision_qa.json"
    out_path = images / out_name
    report = {
        "mode": "candidates_prescreen" if candidates else "finalized_heroes",
        "model": resolved_model,
        "resolution": resolution,
        "evaluated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "thresholds": rule_thresholds or (HERO_PRESCREEN_RULE_THRESHOLDS if candidates else HERO_RULE_THRESHOLDS),
        "summary": {
            "heroes_checked": len(hero_results),
            "passed": len(passed),
            "review": len(review),
            "flagged": len(flagged),
            "errors": len(errors),
            "total_input_tokens": total_tokens,
            "est_usd": actual_usd,
        },
        "focus_hints": focus_hints,
        "redo_commands": redo_cmds,
        "flagged": flagged,
        "review": review,
        "errors": errors,
        "all_results": hero_results,
    }
    write_atomic_json(out_path, report)
    report["report_file"] = str(out_path)
    return report


def qa_chapter_variations(
    images_dir: Path,
    *,
    slides: list[int] | None = None,
    resolution: str = "medium",
    check_heroes: bool = True,
    stop_on_hero_flags: bool = False,
    apply_flags: bool = False,
    include_review_in_apply: bool = False,
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
    model: str | None = None,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Run Hero-First Gemini Decision visual QA across heroes then unflagged variations in a chapter."""
    import gemini_image_batch as gib

    images = Path(images_dir)
    audit_path = images / gib.VARIATIONS_AUDIT_FILE
    if not audit_path.is_file():
        audit = gib.audit_chapter_variations(images, slides=slides, write_report=True)
    else:
        audit = json.loads(audit_path.read_text(encoding="utf-8"))

    slides_map = audit.get("slides") or {}
    wanted = {str(s) for s in slides} if slides else None
    slide_prompts = _load_slide_prompt_map(images)
    var_slot_map = _load_variation_slot_map(images)

    tasks: list[tuple[int, Path, Path]] = []
    heroes_to_check: list[tuple[int, Path]] = []
    for skey in sorted(slides_map, key=lambda x: int(x)):
        if wanted is not None and skey not in wanted:
            continue
        srec = slides_map[skey]
        hero_fn = srec.get("hero")
        if not hero_fn:
            continue
        hero_path = images / hero_fn
        if not hero_path.is_file():
            continue
        if check_heroes:
            heroes_to_check.append((int(skey), hero_path))
        for vr in srec.get("variations") or []:
            # Skip slices already rejected by $0 structural checks; still check `pass` tiles.
            if vr.get("status") != "pass":
                continue
            vp = images / vr["file"]
            if vp.is_file():
                tasks.append((int(skey), hero_path, vp))

    # Estimate cost (~530 tok/img at medium, ~1100 at high, ~260 at low + ~200 tok for scene prompt)
    tok_per_img = {"low": 260, "medium": 530, "high": 1100}.get(resolution, 530)
    prompt_tok = 200 if slide_prompts else 0
    est_tokens = len(tasks) * (2 * tok_per_img + 420 + prompt_tok) + len(heroes_to_check) * (tok_per_img + 260 + prompt_tok)
    est_usd = round(est_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 5)

    if dry_run:
        return {
            "dry_run": True,
            "model": model or os.getenv("GEMINI_DECISION_MODEL") or DEFAULT_DECISION_MODEL,
            "resolution": resolution,
            "hero_first": bool(check_heroes),
            "stop_on_hero_flags": bool(stop_on_hero_flags),
            "variations_planned": len(tasks),
            "heroes_planned": len(heroes_to_check),
            "scene_prompts_loaded": len(slide_prompts),
            "variation_plan_slots_loaded": len(var_slot_map),
            "est_input_tokens": est_tokens,
            "est_usd": est_usd,
        }

    api_key, base_url, resolved_model = resolve_credentials(model=model)
    var_results: list[dict] = []
    hero_results: list[dict] = []
    errors: list[str] = []

    # Phase 1 (Hero-First): always evaluate heroes BEFORE evaluating their variations.
    if heroes_to_check:
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
            hfuts = {
                ex.submit(
                    evaluate_hero_modesty,
                    hp,
                    api_key=api_key,
                    base_url=base_url,
                    model=resolved_model,
                    resolution=resolution,
                    scene_prompt=slide_prompts.get(snum, ""),
                ): (snum, hp.name)
                for snum, hp in heroes_to_check
            }
            for fut in as_completed(hfuts):
                snum, fn = hfuts[fut]
                try:
                    rec = fut.result()
                    rec["slide"] = snum
                    hero_results.append(rec)
                except Exception as e:
                    errors.append(f"{fn}: {e}")
    hero_results.sort(key=lambda r: r["slide"])
    flagged_hero_slides = {int(h["slide"]) for h in hero_results if h.get("band") == "flag" and h.get("slide") is not None}

    skipped_due_to_hero: list[str] = []
    if stop_on_hero_flags and flagged_hero_slides:
        active_tasks = []
        for snum, hp, vp in tasks:
            if snum in flagged_hero_slides:
                skipped_due_to_hero.append(vp.name)
            else:
                active_tasks.append((snum, hp, vp))
    else:
        active_tasks = tasks

    # Phase 2: evaluate unflagged variations whose heroes passed (or all when stop_on_hero_flags=False).
    if active_tasks:
        def _slot_for(snum_i: int, vpath: Path) -> dict | None:
            m = re.search(r"_var_(\d+)\.", vpath.name)
            return var_slot_map.get((snum_i, int(m.group(1)))) if m else None

        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
            vfuts = {
                ex.submit(
                    evaluate_variation,
                    hp,
                    vp,
                    api_key=api_key,
                    base_url=base_url,
                    model=resolved_model,
                    resolution=resolution,
                    scene_prompt=slide_prompts.get(snum, ""),
                    slot_info=_slot_for(snum, vp),
                    rule_thresholds=rule_thresholds,
                ): (snum, vp.name)
                for snum, hp, vp in active_tasks
            }
            for fut in as_completed(vfuts):
                snum, fn = vfuts[fut]
                try:
                    rec = fut.result()
                    rec["slide"] = snum
                    var_results.append(rec)
                except Exception as e:
                    errors.append(f"{fn}: {e}")

    var_results.sort(key=lambda r: (r["slide"], r["file"]))

    flagged = [r for r in var_results if r["band"] == "flag"]
    review = [r for r in var_results if r["band"] == "review"]
    passed = [r for r in var_results if r["band"] == "pass"]
    hero_flags = [r for r in hero_results if r["band"] != "pass"]

    total_tokens = (
        sum(r["usage"]["input_tokens"] for r in var_results)
        + sum(r["usage"]["input_tokens"] for r in hero_results)
    )
    actual_usd = round(total_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 6)

    applied_files: list[str] = []
    if apply_flags:
        to_flag = list(flagged) + (list(review) if include_review_in_apply else [])
        for r in to_flag:
            rules = r["flagged_rules"] or r["review_rules"] or [r["max_rule"]]
            reason = f"visual_qa: decision({','.join(rules)} p={r['max_prob']:.2f})"
            gib.flag_variations(images, [r["file"]], reason=reason, clear=False)
            applied_files.append(r["file"])

    # Build redo-first commands (policy: fix flagged heroes first, then Option A Flash second-opinion before paid variation redos)
    ch_dir = images.resolve().parent
    ch_name = ch_dir.name
    myth_arg = _rel_myth_arg(ch_dir.parent.parent) if ch_dir.parent.name == "outputs" else str(ch_dir.parent.parent)
    redo_cmds: dict[str, str] = {}
    if flagged:
        redo_cmds["variations"] = (
            f"python3 tools/gemini_image_batch.py submit --mythology {myth_arg} "
            f"--chapter {ch_name} --variations-redo-flagged --live --wait"
        )
    flagged_heroes = [h for h in hero_flags if h.get("band") == "flag"]
    if flagged_heroes:
        h_slides = ",".join(str(int(h["slide"])) for h in flagged_heroes if h.get("slide"))
        edits_spec = {
            str(int(h["slide"])): {
                "edit_from": h["hero"],
                "edit_note": (
                    f"Fix flagged {', '.join(h.get('flagged_rules') or [h.get('max_rule') or 'physics_anomaly'])} "
                    "defect while preserving exact characters, garments, lighting, and background."
                ),
            }
            for h in flagged_heroes
            if h.get("slide")
        }
        redo_cmds["heroes"] = (
            f"python3 tools/gemini_image_batch.py submit --mythology {myth_arg} "
            f"--chapter {ch_name} --slides {h_slides} "
            f"--edits-json '{json.dumps(edits_spec, ensure_ascii=False)}' --live --wait"
        )

    report = {
        "model": resolved_model,
        "resolution": resolution,
        "evaluated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "hero_first": bool(check_heroes),
        "thresholds": rule_thresholds or VARIATION_RULE_THRESHOLDS,
        "summary": {
            "variations_checked": len(var_results),
            "passed": len(passed),
            "review": len(review),
            "flagged": len(flagged),
            "heroes_checked": len(hero_results),
            "hero_flags": len(hero_flags),
            "skipped_variations_due_to_hero_flags": len(skipped_due_to_hero),
            "errors": len(errors),
            "applied_to_audit": len(applied_files),
            "total_input_tokens": total_tokens,
            "est_usd": actual_usd,
        },
        "second_opinion_candidates": [r["file"] for r in flagged],
        "skipped_variations_due_to_hero_flags": skipped_due_to_hero,
        "redo_commands": redo_cmds,
        "flagged": flagged,
        "review": review,
        "hero_flags": hero_flags,
        "errors": errors,
        "all_results": var_results,
    }
    out_path = images / "variations_decision_qa.json"
    write_atomic_json(out_path, report)
    report["report_file"] = str(out_path)
    return report


# --- 2. TTS Audio Quality Gate evaluator --------------------------------------

def build_audio_qa_questions(lang: str) -> dict[str, dict]:
    lang_label = "English" if lang == "en" else "Hindi (Devanagari)"
    return {
        "missing_or_extra_words": noul_question(
            "Compare the spoken audio against the reference transcript. Does the audio skip a whole phrase "
            "or sentence, erroneously repeat a clause, or hallucinate/add unrelated words not in the transcript?"
        ),
        "pronunciation_error": noul_question(
            f"Listen closely to this {lang_label} narration of the Ramayana. Are there severe pronunciation "
            "errors, garbled/unintelligible words, or badly mangled Sanskrit/Indian mythological names "
            "(such as Rama, Dasharatha, Vishwamitra, Kaushalya, Ayodhya, Valmiki, Bharata, Lakshmana, Sita)?"
        ),
        "audio_glitch": noul_question(
            "Does the audio contain noticeable digital glitches, robotic/metallic artifacts, harsh static, "
            "stuttering, weird non-speech noises, or severe vocal distortion?"
        ),
        "abrupt_cutoff": noul_question(
            "Is the spoken narration abruptly clipped or cut off mid-word or mid-sentence at the start or end?"
        ),
        "language_or_tag_leak": noul_question(
            f"Does the narrator speak any raw markup/structural labels aloud (such as 'sad', 'narrative', "
            f"'formal', 'Question:', 'प्रश्न:'), switch away from {lang_label} unexpectedly, or break speaker "
            "identity (e.g., sudden male voice or wrong voice)?"
        ),
        "bad_pacing_or_tone": noul_question(
            "Is the narration pacing or vocal tone clearly broken for calm mythological storytelling "
            "(for example racing unintelligibly, bizarrely shouting, or long dead-air stalls mid-sentence)?"
        ),
    }


def evaluate_audio_chunk(
    wav_path: Path,
    transcript: str,
    *,
    lang: str,
    chunk_index: int,
    emotion: str = "",
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_DECISION_MODEL,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Evaluate one TTS WAV chunk against its ground-truth transcript."""
    lang_label = "English" if lang == "en" else "Hindi"
    emo_str = f" Expected emotion tone: {emotion}." if emotion else ""
    inp = [
        text_part(
            f"You are an audio QA judge verifying a synthesized {lang_label} podcast narration chunk "
            f"(chunk {chunk_index:03d}) spoken by a single calm female narrator.{emo_str}\n"
            f"REFERENCE TRANSCRIPT (exact text the narrator should speak):\n{transcript}\n\n"
            "ATTACHED AUDIO:"
        ),
        audio_part(wav_path),
    ]
    questions = build_audio_qa_questions(lang)
    t0 = time.monotonic()
    resp = decide(
        input_data=inp,
        questions=questions,
        api_key=api_key,
        base_url=base_url,
        model=model,
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    parsed = parse_noul_answers(resp)
    probs = {k: v["prob"] for k, v in parsed.items()}
    verdict = classify_noul_probs(
        probs,
        rule_thresholds=rule_thresholds or AUDIO_RULE_THRESHOLDS,
    )
    return {
        "chunk": chunk_index,
        "lang": lang,
        "file": f"audio_{lang}/{wav_path.name}",
        "band": verdict["band"],
        "max_prob": verdict["max_prob"],
        "max_rule": verdict["max_rule"],
        "flagged_rules": verdict["flagged_rules"],
        "review_rules": verdict["review_rules"],
        "probs": probs,
        "latency_ms": elapsed_ms,
        "usage": extract_usage_tokens(resp),
    }


def verify_chapter_audio(
    myth_root: Path,
    chapter: str,
    *,
    lang: str = "both",
    chunks_spec: str = "",
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
    model: str | None = None,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Audit synthesized WAV chunks in a chapter against `script_<chapter>.json`."""
    import generate_audio_gemini as gag
    from muse_client import assert_inside

    myth_root = Path(myth_root).resolve()
    ch_dir = assert_inside(myth_root, Path("outputs") / chapter)
    script_path = assert_inside(myth_root, Path("outputs") / chapter / f"script_{chapter}.json")
    if not script_path.is_file():
        raise FileNotFoundError(f"missing script: {script_path}")
    segments = json.loads(script_path.read_text(encoding="utf-8"))
    if not isinstance(segments, list) or not segments:
        raise ValueError(f"empty script: {script_path}")

    langs = ("en", "hi") if lang == "both" else (lang,)
    selected = (
        gag.parse_chunks_spec(chunks_spec, len(segments))
        if chunks_spec
        else set(range(1, len(segments) + 1))
    )
    width = max(3, len(str(len(segments))))

    tasks: list[tuple[int, str, Path, str, str, float]] = []
    missing: list[str] = []
    for i, seg in enumerate(segments, 1):
        if i not in selected:
            continue
        for lg in langs:
            raw = str(seg.get("text_en" if lg == "en" else "text", ""))
            transcript = gag.clean_transcript(raw)
            if not transcript:
                continue
            emotion = gag.extract_emotion_tag(raw) or ""
            wav_path = ch_dir / f"audio_{lg}" / f"chunk_{i:0{width}d}.wav"
            if not wav_path.is_file():
                missing.append(f"audio_{lg}/chunk_{i:0{width}d}.wav")
                continue
            dur_s = gag.wav_duration_s(wav_path)
            tasks.append((i, lg, wav_path, transcript, emotion, dur_s))

    total_audio_s = round(sum(t[5] for t in tasks), 2)
    est_tokens = int(total_audio_s * 31 + len(tasks) * 350)
    est_usd = round(est_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 6)

    if dry_run:
        return {
            "dry_run": True,
            "chapter": chapter,
            "model": model or os.getenv("GEMINI_DECISION_MODEL") or DEFAULT_DECISION_MODEL,
            "chunks_planned": len(tasks),
            "missing_wavs": missing,
            "total_audio_s": total_audio_s,
            "est_input_tokens": est_tokens,
            "est_usd": est_usd,
        }

    api_key, base_url, resolved_model = resolve_credentials(model=model)
    results: list[dict] = []
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = {
            ex.submit(
                evaluate_audio_chunk,
                wp,
                tr,
                lang=lg,
                chunk_index=i,
                emotion=emo,
                api_key=api_key,
                base_url=base_url,
                model=resolved_model,
                rule_thresholds=rule_thresholds,
            ): (i, lg, wp.name)
            for i, lg, wp, tr, emo, _ in tasks
        }
        for fut in as_completed(futs):
            i, lg, fn = futs[fut]
            try:
                results.append(fut.result())
            except Exception as e:
                errors.append(f"audio_{lg}/{fn}: {e}")

    results.sort(key=lambda r: (r["lang"], r["chunk"]))
    flagged = [r for r in results if r["band"] == "flag"]
    review = [r for r in results if r["band"] == "review"]
    passed = [r for r in results if r["band"] == "pass"]

    total_tokens = sum(r["usage"]["input_tokens"] for r in results)
    actual_usd = round(total_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 6)

    redo_cmds: dict[str, str] = {}
    for lg in langs:
        bad_idx = sorted({r["chunk"] for r in flagged if r["lang"] == lg})
        if bad_idx:
            cspec = ",".join(str(x) for x in bad_idx)
            redo_cmds[lg] = (
                f"python3 tools/generate_audio_gemini.py --mythology {myth_root.relative_to(PROJECT_ROOT)} "
                f"--chapter {chapter} --lang {lg} --chunks {cspec} --redo"
                if str(myth_root).startswith(str(PROJECT_ROOT))
                else f"python3 tools/generate_audio_gemini.py --mythology {myth_root} "
                     f"--chapter {chapter} --lang {lg} --chunks {cspec} --redo"
            )

    report = {
        "chapter": chapter,
        "model": resolved_model,
        "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "thresholds": rule_thresholds or AUDIO_RULE_THRESHOLDS,
        "summary": {
            "chunks_checked": len(results),
            "passed": len(passed),
            "review": len(review),
            "flagged": len(flagged),
            "missing_wavs": len(missing),
            "errors": len(errors),
            "total_audio_s": total_audio_s,
            "total_input_tokens": total_tokens,
            "est_usd": actual_usd,
        },
        "redo_commands": redo_cmds,
        "flagged": flagged,
        "review": review,
        "missing_wavs": missing,
        "errors": errors,
        "chunks": results,
    }
    out_path = ch_dir / f"audio_qa_{chapter}.json"
    write_atomic_json(out_path, report)
    report["report_file"] = str(out_path)
    return report


# --- 3. Narration Faithfulness Gate evaluator ---------------------------------

def strip_emotion_tags(text: str) -> str:
    """Strip trailing/inline `<emotion>` tags and collapse whitespace."""
    return re.sub(r"\s+", " ", _EMOTION_TAG_RE.sub(" ", str(text or ""))).strip()


def format_narration_for_decision(segments: list[dict], *, lang: str = "both") -> str:
    """Format `narration_<ch>.json` segments cleanly for Gemini Decision comparison."""
    lines: list[str] = []
    for idx, seg in enumerate(segments or [], 1):
        if not isinstance(seg, dict):
            continue
        en = strip_emotion_tags(seg.get("text_en") or "")
        hi = strip_emotion_tags(seg.get("text") or "")
        if lang == "en":
            if en:
                lines.append(f"[{idx:02d}] {en}")
        elif lang == "hi":
            if hi:
                lines.append(f"[{idx:02d}] {hi}")
        else:
            parts: list[str] = []
            if en:
                parts.append(f"EN: {en}")
            if hi:
                parts.append(f"HI: {hi}")
            if parts:
                lines.append(f"[{idx:02d}]\n  " + "\n  ".join(parts))
    return "\n\n".join(lines)


def build_narration_qa_questions(lang: str = "both") -> dict[str, dict]:
    """Return `noul` questions confirming core meaning and catching faithfulness defects."""
    qs: dict[str, dict] = {
        "core_meaning_preserved": noul_question(
            "Overall, does the generated narration accurately reflect what is in the ORIGINAL SOURCE TEXT "
            "and preserve its core meaning, main events, character actions, and intent without being "
            "significantly altered away from the source? (Answer YES if the narration faithfully reflects "
            "the original text and keeps its core meaning intact; answer NO if it significantly alters, "
            "contradicts, fabricates, or distorts what is actually in the original text.)"
        ),
        "factual_or_plot_distortion": noul_question(
            "Does the narration significantly alter, contradict, or misrepresent core facts, plot events, "
            "character identities or relationships, motivations, speeches, boons, curses, or outcomes "
            "compared to the ORIGINAL SOURCE TEXT?"
        ),
        "fabricated_events": noul_question(
            "Does the narration invent major plot events, characters, scenes, miracles, or story lore "
            "that are NOT present in the ORIGINAL SOURCE TEXT? (Normal podcast framing such as Kavya's "
            "brief welcome/outro, a brief opening 'Previously...' continuity bridge matching the prior "
            "chapter recap context, and accessible modern phrasing are EXPECTED and MUST be answered NO.)"
        ),
        "major_omission": noul_question(
            "Does the narration skip or drop a major plot beat, essential character action, or key turning "
            "point from the ORIGINAL SOURCE TEXT such that the chapter's storyline or core meaning is "
            "materially distorted or incomplete? (Concise compression of repetitive poetic epithets or "
            "long secondary lists that preserves the story beats is acceptable and MUST be answered NO.)"
        ),
        "meaning_or_tone_shift": noul_question(
            "Does the narration rewrite, reverse, or spin the moral, spiritual, or narrative meaning of "
            "the ORIGINAL SOURCE TEXT into a meaningfully different message (for example changing who is "
            "at fault, altering the point of a vow or counsel, or injecting modern commentary that "
            "contradicts the original meaning)?"
        ),
        "repetitive_or_bloated": noul_question(
            "Is the narration noticeably padded, repetitive, or bloated - with multiple segments restating "
            "the same plot beat, redundant filler openers, or throat-clearing that drags pacing?"
        ),
        "format_or_tone_break": noul_question(
            "Does the narration break single-voice podcast storytelling format (for example introducing a "
            "second speaker, Q&A dialogue, spoken structural labels like 'Question:'/'Takeaway:', or a flat "
            "mechanical summary instead of vivid narration)?"
        ),
    }
    if lang == "both":
        qs["bilingual_meaning_drift"] = noul_question(
            "Comparing the English (EN) and Hindi (HI) narration lines against each other and against "
            "the ORIGINAL SOURCE TEXT: does either language materially alter, contradict, fabricate, or "
            "drop core story facts or meaning that the other preserves?"
        )
    return qs


def evaluate_narration_faithfulness(
    source_content: str,
    narration_segments: list[dict],
    *,
    chapter: str = "",
    lang: str = "both",
    prev_recap: str = "",
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_DECISION_MODEL,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """Verify generated narration faithfully reflects original chapter text and core meaning."""
    if not str(source_content or "").strip():
        raise ValueError("source_content is empty")
    if not isinstance(narration_segments, list) or not narration_segments:
        raise ValueError("narration_segments must be a non-empty list")
    if lang not in ("en", "hi", "both"):
        raise ValueError(f"unsupported lang: {lang!r} (expected en, hi, or both)")

    narr_text = format_narration_for_decision(narration_segments, lang=lang)
    if not narr_text:
        raise ValueError(f"no non-empty narration text found for lang={lang}")

    lang_label = {
        "en": "English",
        "hi": "Hindi",
        "both": "English + Hindi bilingual",
    }[lang]
    ch_label = f" for chapter {chapter}" if chapter else ""
    recap_block = (
        f"\nPREVIOUS CHAPTER RECAP CONTEXT (allowed ONLY as a brief opening 'Previously...' "
        f"continuity bridge in the opening segment):\n{prev_recap.strip()}\n"
        if str(prev_recap or "").strip()
        else ""
    )
    prompt_text = (
        f"You are a mythology fidelity judge verifying that a podcast narration{ch_label} accurately "
        "reflects the ORIGINAL SOURCE TEXT and preserves its core meaning without significant alteration.\n"
        "ALLOWED podcast storytelling adaptation (do NOT flag): natural modern conversational Hindi/English, "
        "vivid storytelling prose, a brief podcast greeting/closing in narrator Kavya's voice, a brief opening "
        "'Previously...' bridge referencing the prior chapter recap (if provided), and concise summarizing of "
        "repetitive epithets or verse ornament that keeps all real plot beats intact.\n"
        "NOT ALLOWED (MUST flag): altering or contradicting plot events, character identities/relationships, "
        "motives, speeches, boons, curses, or outcomes; fabricating major ungrounded events/characters/lore; "
        "dropping pivotal plot beats that change the story; or shifting the chapter's core meaning.\n"
        f"{recap_block}\n"
        f"ORIGINAL SOURCE TEXT (ground truth):\n{source_content.strip()}\n\n"
        f"GENERATED PODCAST NARRATION ({lang_label}, {len(narration_segments)} segments):\n{narr_text}"
    )

    questions = build_narration_qa_questions(lang=lang)
    t0 = time.monotonic()
    resp = decide(
        input_data=[text_part(prompt_text)],
        questions=questions,
        api_key=api_key,
        base_url=base_url,
        model=model,
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    parsed = parse_noul_answers(resp)

    core_prob = float((parsed.get("core_meaning_preserved") or {}).get("prob", 0.0))
    defect_probs: dict[str, float] = {
        "core_meaning_loss": round(max(0.0, min(1.0, 1.0 - core_prob)), 4),
    }
    for qid in questions:
        if qid == "core_meaning_preserved":
            continue
        if qid in parsed:
            defect_probs[qid] = parsed[qid]["prob"]

    thresholds = dict(rule_thresholds or NARRATION_RULE_THRESHOLDS)
    verdict = classify_noul_probs(defect_probs, rule_thresholds=thresholds)
    core_rev_floor = thresholds.get("core_meaning_loss", (0.25, 0.55))[0]
    core_confirmed = bool(verdict["band"] == "pass" and core_prob >= (1.0 - core_rev_floor))
    usage = extract_usage_tokens(resp)

    return {
        "chapter": chapter,
        "lang": lang,
        "model": model,
        "segment_count": len(narration_segments),
        "band": verdict["band"],
        "core_meaning_confirmed": core_confirmed,
        "core_meaning_prob": round(core_prob, 4),
        "max_prob": verdict["max_prob"],
        "max_rule": verdict["max_rule"],
        "flagged_rules": verdict["flagged_rules"],
        "review_rules": verdict["review_rules"],
        "probs": defect_probs,
        "latency_ms": elapsed_ms,
        "usage": usage,
    }


def format_narration_decision_feedback(report: dict) -> str:
    """Build actionable critique text from a non-pass narration faithfulness verdict."""
    band = str(report.get("band") or "unknown").upper()
    core_p = float(report.get("core_meaning_prob", 0.0))
    rules = report.get("flagged_rules") or report.get("review_rules") or ([report.get("max_rule")] if report.get("max_rule") else [])
    probs = report.get("probs") or {}
    rule_hints = {
        "core_meaning_loss": "Core meaning diverged from the original source text; restore the chapter's real events, sequence, and intent.",
        "factual_or_plot_distortion": "Factual or plot distortion detected; verify every character action, identity, relationship, speech, boon/curse, and outcome against the original chapter.",
        "fabricated_events": "Fabricated or ungrounded events/lore detected; remove any scenes, characters, or claims not present in the original chapter (keep only a brief opening recap bridge if prior context was given).",
        "major_omission": "Major plot beat omission detected; restore every pivotal event and character action from the original chapter.",
        "meaning_or_tone_shift": "Meaning or moral shift detected; do not reinterpret, reverse, or spin the chapter's core message away from the original text.",
        "bilingual_meaning_drift": "English (`text_en`) and Hindi (`text`) narration drifted apart in core meaning; ensure both languages faithfully convey the exact same facts from the original text.",
        "repetitive_or_bloated": "Repetition or bloat detected; tighten pacing so each segment carries one fresh story beat without restating prior setup.",
        "format_or_tone_break": "Narration format or tone break detected; keep single-voice storytelling by Kavya with zero Q&A dialogue or spoken labels.",
    }
    lines = [
        f"GEMINI DECISION FAITHFULNESS GATE [{band}] "
        f"(model={report.get('model')}, core_meaning_preserved={core_p:.1%}, "
        f"core_meaning_confirmed={bool(report.get('core_meaning_confirmed'))}):"
    ]
    for r in rules:
        p = float(probs.get(r, 0.0))
        hint = rule_hints.get(r, "Align the narration closely with the original source text.")
        lines.append(f"- {r} (p={p:.3f}): {hint}")
    return "\n".join(lines)


def is_narration_fast_pass(
    report: dict | None,
    *,
    min_core_prob: float = 0.85,
    max_defect_prob: float = 0.20,
) -> bool:
    """Return True when Decision QA cleanly passes narration so `pro` reviewer can be skipped."""
    if not isinstance(report, dict):
        return False
    if report.get("band") != "pass" or not report.get("core_meaning_confirmed"):
        return False
    core_p = float(report.get("core_meaning_prob", 0.0))
    max_p = float(report.get("max_prob", 1.0))
    return core_p >= min_core_prob and max_p < max_defect_prob


def format_narration_fast_pass_md(report: dict) -> str:
    """Format a Decision-first narration fast-pass into standard `narration_qa_*.md` contract."""
    core_p = float(report.get("core_meaning_prob", 0.0))
    max_rule = str(report.get("max_rule") or "none")
    max_p = float(report.get("max_prob", 0.0))
    probs = report.get("probs") or {}
    probs_str = ", ".join(f"{k}={float(v):.3f}" for k, v in sorted(probs.items()))
    return "\n".join([
        "### Strengths",
        (
            f"- Decision-first fast-pass ({report.get('model', DEFAULT_DECISION_MODEL)}): "
            f"core meaning confirmed at {core_p:.1%}, max defect prob {max_rule}={max_p:.3f} "
            f"(escalated `pro` reviewer skipped)."
        ),
        f"- Rule defect probabilities: {probs_str}" if probs_str else "- All defect probabilities within clean pass bounds.",
        "",
        "### Weaknesses",
        "- None.",
        "",
        "APPROVED",
    ])


def _try_load_chapter_source(myth_root: Path, chapter: str) -> str | None:
    """Return original chapter text from `sources/`, or None if no source exists (e.g. Book_0_Introduction)."""
    import muse_client as mc
    try:
        return mc.load_chapter_content(Path(myth_root).resolve(), chapter)
    except (SystemExit, FileNotFoundError, ValueError, KeyError, json.JSONDecodeError, OSError):
        return None


def verify_chapter_narration(
    myth_root: Path,
    chapter: str,
    *,
    lang: str = "both",
    dry_run: bool = False,
    model: str | None = None,
    rule_thresholds: dict[str, tuple[float, float]] | None = None,
    write_report: bool = True,
) -> dict:
    """Audit `narration_<chapter>.json` against the original source chapter text."""
    from muse_client import assert_inside
    import podcast_stage as ps

    myth_root = Path(myth_root).resolve()
    ch_dir = assert_inside(myth_root, Path("outputs") / chapter)
    narr_path = assert_inside(myth_root, Path("outputs") / chapter / f"narration_{chapter}.json")
    if not narr_path.is_file():
        raise FileNotFoundError(f"missing narration: {narr_path}")
    segments = json.loads(narr_path.read_text(encoding="utf-8"))
    if not isinstance(segments, list) or not segments:
        raise ValueError(f"empty narration: {narr_path}")

    source_content = _try_load_chapter_source(myth_root, chapter)
    if not source_content:
        raise FileNotFoundError(f"missing original source narrative for chapter: {chapter}")

    prev_recap = ps.build_prev_recap(myth_root, chapter)
    narr_text = format_narration_for_decision(segments, lang=lang)
    if not narr_text:
        raise ValueError(f"no non-empty narration text for lang={lang} in {narr_path}")

    # Conservative char->token estimate (Hindi Devanagari is denser per token than ASCII)
    est_tokens = int((len(source_content) + len(prev_recap)) / 3.8 + len(narr_text) / 2.6 + 480)
    est_usd = round(est_tokens * DECISION_INPUT_RATE_PER_1M_USD / 1_000_000.0, 6)

    if dry_run:
        return {
            "dry_run": True,
            "chapter": chapter,
            "lang": lang,
            "model": model or os.getenv("GEMINI_DECISION_MODEL") or DEFAULT_DECISION_MODEL,
            "segments_planned": len(segments),
            "source_chars": len(source_content),
            "narration_chars": len(narr_text),
            "has_prev_recap": bool(prev_recap),
            "est_input_tokens": est_tokens,
            "est_usd": est_usd,
        }

    api_key, base_url, resolved_model = resolve_credentials(model=model)
    res = evaluate_narration_faithfulness(
        source_content,
        segments,
        chapter=chapter,
        lang=lang,
        prev_recap=prev_recap,
        api_key=api_key,
        base_url=base_url,
        model=resolved_model,
        rule_thresholds=rule_thresholds,
    )
    myth_arg = _rel_myth_arg(myth_root)
    redo_cmd = (
        f"python3 tools/podcast_stage.py --mythology {myth_arg} --chapter {chapter} --verify-narration"
        if res["band"] != "pass"
        else None
    )
    in_tok = int((res.get("usage") or {}).get("input_tokens", 0))
    actual_usd = float((res.get("usage") or {}).get("est_usd", 0.0))
    report = {
        **res,
        "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "thresholds": rule_thresholds or NARRATION_RULE_THRESHOLDS,
        "has_prev_recap": bool(prev_recap),
        "redo_command": redo_cmd,
        "summary": {
            "checked": 1,
            "passed": 1 if res["band"] == "pass" else 0,
            "review": 1 if res["band"] == "review" else 0,
            "flagged": 1 if res["band"] == "flag" else 0,
            "core_meaning_confirmed": 1 if res["core_meaning_confirmed"] else 0,
            "errors": 0,
            "total_input_tokens": in_tok,
            "est_usd": actual_usd,
        },
    }
    if write_report:
        out_path = ch_dir / f"narration_decision_qa_{chapter}.json"
        write_atomic_json(out_path, report)
        report["report_file"] = str(out_path)
    return report


# --- 4. Multi-chapter audit & consolidated report (MD + HTML + JSON) ----------

def _chapter_sort_key(name: str) -> tuple[int, int, str]:
    m_book = re.search(r"Book_(\d+)", name)
    m_ch = re.search(r"Chapter_(\d+)$", name)
    book_n = int(m_book.group(1)) if m_book else 999
    ch_n = int(m_ch.group(1)) if m_ch else (0 if "Introduction" in name else 999)
    return (book_n, ch_n, name)


def _match_chapter_filter(name: str, spec: str) -> bool:
    if not spec or spec.strip().lower() == "all":
        return True
    m_ch = re.search(r"Chapter_(\d+)$", name)
    ch_num = 0 if ("Introduction" in name or name.startswith("Book_0_")) else (int(m_ch.group(1)) if m_ch else -1)
    for part in spec.split(","):
        tok = part.strip()
        if not tok:
            continue
        m_rng = re.fullmatch(r"(\d+)\s*-\s*(\d+)", tok)
        if m_rng and ch_num >= 0:
            lo, hi = int(m_rng.group(1)), int(m_rng.group(2))
            if min(lo, hi) <= ch_num <= max(lo, hi):
                return True
        elif tok.isdigit() and ch_num >= 0:
            if int(tok) == ch_num:
                return True
        elif tok == name or tok.lower() in name.lower():
            return True
    return False


def discover_completed_chapters(
    myth_root: Path,
    *,
    chapters_spec: str = "",
    include_variations: bool = True,
    include_audio: bool = True,
    include_narration: bool = True,
) -> list[dict]:
    """Return sorted chapters under `<myth_root>/outputs` that have variations, audio, and/or narration."""
    out_dir = Path(myth_root).resolve() / "outputs"
    if not out_dir.is_dir():
        return []
    found: list[dict] = []
    for d in sorted([p for p in out_dir.iterdir() if p.is_dir()], key=lambda p: _chapter_sort_key(p.name)):
        ch = d.name
        if not _match_chapter_filter(ch, chapters_spec):
            continue
        imgs = d / "studio_images"
        has_vars = bool(
            include_variations
            and imgs.is_dir()
            and ((imgs / "variations_audit.json").is_file() or any(imgs.glob("slide_*_var_*.jpg")))
        )
        has_audio = bool(
            include_audio
            and (d / f"script_{ch}.json").is_file()
            and (
                ((d / "audio_en").is_dir() and any((d / "audio_en").glob("*.wav")))
                or ((d / "audio_hi").is_dir() and any((d / "audio_hi").glob("*.wav")))
            )
        )
        has_narr = bool(
            include_narration
            and (d / f"narration_{ch}.json").is_file()
            and (_try_load_chapter_source(myth_root, ch) is not None)
        )
        if has_vars or has_audio or has_narr:
            found.append({
                "chapter": ch,
                "chapter_dir": d,
                "has_variations": has_vars,
                "has_audio": has_audio,
                "has_narration": has_narr,
            })
    return found


def _load_transcript_map(ch_dir: Path, chapter: str) -> dict[tuple[str, int], str]:
    import generate_audio_gemini as gag
    sp = ch_dir / f"script_{chapter}.json"
    out: dict[tuple[str, int], str] = {}
    if not sp.is_file():
        return out
    try:
        segs = json.loads(sp.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return out
    if not isinstance(segs, list):
        return out
    for i, seg in enumerate(segs, 1):
        if isinstance(seg, dict):
            out[("en", i)] = gag.clean_transcript(str(seg.get("text_en") or ""))
            out[("hi", i)] = gag.clean_transcript(str(seg.get("text") or ""))
    return out


def _rel_myth_arg(myth_root: Path) -> str:
    try:
        return str(myth_root.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(myth_root.resolve())


def render_audit_report_md(summary_report: dict, myth_root: Path) -> str:
    """Render a standalone, human-scannable Markdown action report with clickable links & fix CLIs."""
    myth_arg = _rel_myth_arg(myth_root)
    out_dir = Path(myth_root).resolve() / "outputs"
    tot = summary_report["totals"]
    lines: list[str] = [
        f"# Gemini Decision QA Report ({myth_root.name})",
        "",
        f"- **Generated:** `{summary_report['generated_at']}` | **Model:** `{summary_report['model']}` | **Resolution:** `{summary_report['resolution']}`",
        f"- **Scope:** {tot['chapters']} chapters | {tot['variations_checked']} kept variations + {tot['heroes_checked']} heroes | {tot['audio_checked']} EN/HI WAVs | {tot.get('narration_checked', 0)} narrations",
        f"- **Findings:** **{tot['var_flagged']} variation flags**, **{tot['var_review']} variation reviews**, **{tot['hero_flags']} hero flags** | **{tot['audio_flagged']} audio flags**, **{tot['audio_review']} audio reviews** | **{tot.get('narration_flagged', 0)} narration flags**, **{tot.get('narration_review', 0)} narration reviews** ({tot.get('narration_confirmed', 0)}/{tot.get('narration_checked', 0)} core meaning confirmed)",
        f"- **Total API cost:** `${tot['est_usd']:.4f}` ({tot['total_input_tokens']:,} input tokens, 0 output tokens; read-only audit - no chapter files modified)",
        "",
        "## Chapter Summary",
        "",
        "| Chapter | Vars Checked | Var Flag | Var Review | Hero Flag | WAVs Checked | Audio Flag | Audio Review | Narration | Cost |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|---:|",
    ]
    clean_chapters: list[str] = []
    for c in summary_report["chapters"]:
        vs = (c.get("variations") or {}).get("summary") or {}
        as_ = (c.get("audio") or {}).get("summary") or {}
        nrep = c.get("narration") or {}
        ns = nrep.get("summary") or {}
        vf, vr, hf = vs.get("flagged", 0), vs.get("review", 0), vs.get("hero_flags", 0)
        af, ar = as_.get("flagged", 0), as_.get("review", 0)
        nf, nr = ns.get("flagged", 0), ns.get("review", 0)
        if nrep:
            nband = str(nrep.get("band") or "").upper()
            ncore = float(nrep.get("core_meaning_prob", 0.0)) * 100.0
            narr_cell = f"**{nband}** ({ncore:.0f}%)" if nband == "FLAG" else f"{nband} ({ncore:.0f}%)"
        else:
            narr_cell = "-"
        cost = float(vs.get("est_usd", 0.0)) + float(as_.get("est_usd", 0.0)) + float(ns.get("est_usd", 0.0))
        lines.append(
            f"| `{c['chapter']}` | {vs.get('variations_checked', 0)} | **{vf}** | {vr} | {hf} "
            f"| {as_.get('chunks_checked', 0)} | **{af}** | {ar} | {narr_cell} | `${cost:.4f}` |"
        )
        if (vf + vr + hf + af + ar + nf + nr) == 0:
            clean_chapters.append(c["chapter"])

    if clean_chapters:
        lines.extend(["", f"**100% clean chapters ({len(clean_chapters)}):** " + ", ".join(f"`{x}`" for x in clean_chapters)])

    lines.extend(["", "## Action Items by Chapter", ""])
    any_action = False
    for c in summary_report["chapters"]:
        ch = c["chapter"]
        ch_dir = out_dir / ch
        vrep = c.get("variations") or {}
        arep = c.get("audio") or {}
        nrep = c.get("narration") or {}
        v_flag = vrep.get("flagged") or []
        v_rev = vrep.get("review") or []
        h_flag = vrep.get("hero_flags") or []
        a_flag = arep.get("flagged") or []
        a_rev = arep.get("review") or []
        n_issue = nrep if nrep.get("band") in ("flag", "review") else None
        if not (v_flag or v_rev or h_flag or a_flag or a_rev or n_issue):
            continue
        any_action = True
        lines.append(f"### {ch}")
        lines.append("")

        if n_issue:
            lines.append("#### Narration Faithfulness Findings (vs Original Text)")
            np_path = (ch_dir / f"narration_{ch}.json").resolve()
            nrules = n_issue.get("flagged_rules") or n_issue.get("review_rules") or [n_issue.get("max_rule")]
            ncore = float(n_issue.get("core_meaning_prob", 0.0))
            nprobs_txt = ", ".join(
                f"{k}={v:.3f}" for k, v in sorted((n_issue.get("probs") or {}).items(), key=lambda kv: -kv[1])
            )
            lines.append(
                f"- **[{n_issue['band'].upper()}]** [{np_path.name}](file://{np_path}) - "
                f"`{', '.join(nrules)}` (core_meaning=`{ncore:.3f}`, max_defect=`{n_issue['max_prob']:.3f}`)"
            )
            if nprobs_txt:
                lines.append(f"  - Defect probs: `{nprobs_txt}`")
            if n_issue.get("redo_command"):
                lines.append("")
                lines.append("Copy-paste command to re-check or rebuild narration:")
                lines.append("```bash")
                lines.append(n_issue["redo_command"])
                lines.append("```")
            lines.append("")

        if h_flag:
            lines.append("#### Hero Flags (modesty / physics - redo before video)")
            for item in h_flag:
                hp = (ch_dir / "studio_images" / item["hero"]).resolve()
                hrules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule") or "hero_modesty_violation"]
                hprob = item.get("max_prob", item.get("prob", 0.0))
                lines.append(
                    f"- **[{item['band'].upper()}]** [{item['hero']}](file://{hp}) - "
                    f"`{', '.join(hrules)}` (max `p={hprob:.3f}`)"
                )
            h_flagged_only = [x for x in h_flag if x.get("band") == "flag" and x.get("slide")]
            if h_flagged_only:
                h_slides = ",".join(str(int(x["slide"])) for x in h_flagged_only)
                edits_spec = {
                    str(int(x["slide"])): {
                        "edit_from": x["hero"],
                        "edit_note": f"Fix flagged {', '.join(x.get('flagged_rules') or [x.get('max_rule') or 'physics_anomaly'])} defect while preserving exact characters, garments, and scene.",
                    }
                    for x in h_flagged_only
                }
                lines.append("")
                lines.append("Copy-paste command to redo flagged hero slides (50%-off surgical batch edit):")
                lines.append("```bash")
                lines.append(
                    f"python3 tools/gemini_image_batch.py submit --mythology {myth_arg} "
                    f"--chapter {ch} --slides {h_slides} "
                    f"--edits-json '{json.dumps(edits_spec, ensure_ascii=False)}' --live --wait"
                )
                lines.append("```")
            lines.append("")

        if v_flag or v_rev:
            lines.append("#### Variation Image Findings")
            for label, items in (("FLAG", v_flag), ("REVIEW", v_rev)):
                for item in items:
                    vp = (ch_dir / "studio_images" / item["file"]).resolve()
                    hp = (ch_dir / "studio_images" / item["hero"]).resolve()
                    rules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule")]
                    lines.append(
                        f"- **[{label}]** [{item['file']}](file://{vp}) "
                        f"(vs [{item['hero']}](file://{hp})) - "
                        f"`{', '.join(rules)}` (max `p={item['max_prob']:.3f}`)"
                    )
            if v_flag:
                fnames = ",".join(x["file"] for x in v_flag)
                lines.append("")
                lines.append("Copy-paste command to redo flagged variation tiles (50%-off Batch, preserves sibling tiles):")
                lines.append("```bash")
                lines.append(
                    f"python3 tools/gemini_image_batch.py submit "
                    f"--mythology {myth_arg} --chapter {ch} --redo-variations {fnames} --live --wait"
                )
                lines.append("```")
            lines.append("")

        if a_flag or a_rev:
            lines.append("#### Audio Findings (EN / HI)")
            tmap = _load_transcript_map(ch_dir, ch)
            for label, items in (("FLAG", a_flag), ("REVIEW", a_rev)):
                for item in items:
                    wp = (ch_dir / item["file"]).resolve()
                    rules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule")]
                    snippet = tmap.get((item["lang"], int(item["chunk"])), "")
                    if len(snippet) > 160:
                        snippet = snippet[:157].rsplit(" ", 1)[0] + "..."
                    lines.append(
                        f"- **[{label}]** [{item['file']}](file://{wp}) "
                        f"- `{', '.join(rules)}` (max `p={item['max_prob']:.3f}`)"
                        + (f" | _{snippet}_" if snippet else "")
                    )
            for lg in ("en", "hi"):
                bad_flag = sorted({int(x["chunk"]) for x in a_flag if x["lang"] == lg})
                if bad_flag:
                    cspec = ",".join(str(x) for x in bad_flag)
                    lines.append("")
                    lines.append(f"Copy-paste command to re-synthesize flagged `{lg}` audio:")
                    lines.append("```bash")
                    lines.append(
                        f"python3 tools/generate_audio_gemini.py --mythology {myth_arg} "
                        f"--chapter {ch} --lang {lg} --chunks {cspec} --redo"
                    )
                    lines.append("```")
            lines.append("")

    if not any_action:
        lines.append("No issues found across all audited chapters.")
    return "\n".join(lines) + "\n"


def render_audit_report_html(summary_report: dict, myth_root: Path) -> str:
    """Render a zero-dependency local HTML triage viewer with side-by-side images and inline WAV players."""
    myth_arg = _rel_myth_arg(myth_root)
    out_dir = Path(myth_root).resolve() / "outputs"
    tot = summary_report["totals"]
    esc = html_mod.escape

    cards_html: list[str] = []
    item_idx = 0
    for c in summary_report["chapters"]:
        ch = c["chapter"]
        ch_dir = out_dir / ch
        vrep = c.get("variations") or {}
        arep = c.get("audio") or {}
        nrep = c.get("narration") or {}
        v_items = list(vrep.get("flagged") or []) + list(vrep.get("review") or [])
        h_items = list(vrep.get("hero_flags") or [])
        a_items = list(arep.get("flagged") or []) + list(arep.get("review") or [])
        n_issue = nrep if nrep.get("band") in ("flag", "review") else None
        if not (v_items or h_items or a_items or n_issue):
            continue

        sec_parts: list[str] = [f"<section class='chapter-sec' data-chapter='{esc(ch)}'><h2>{esc(ch)}</h2>"]
        if n_issue:
            item_idx += 1
            cid = f"chk_{ch}_narr"
            nrules = n_issue.get("flagged_rules") or n_issue.get("review_rules") or [n_issue.get("max_rule")]
            ncore = float(n_issue.get("core_meaning_prob", 0.0)) * 100.0
            nprobs_txt = " | ".join(
                f"{k}: {v*100:.0f}%" for k, v in sorted((n_issue.get("probs") or {}).items(), key=lambda kv: -kv[1])
            )
            n_cmd = n_issue.get("redo_command") or (
                f"python3 tools/gemini_decision.py verify-narration --mythology {myth_arg} --chapter {ch} --live"
            )
            sec_parts.append(
                f"<div class='card kind-narration band-{esc(n_issue['band'])}' data-kind='narration' data-band='{esc(n_issue['band'])}' data-rules='{esc(','.join(nrules))}'>"
                f"<div class='card-hdr'><label><input type='checkbox' data-id='{esc(cid)}' onchange='saveCheck(this)'> "
                f"<span class='badge badge-{esc(n_issue['band'])}'>NARRATION {esc(n_issue['band'].upper())}</span> "
                f"<strong>narration_{esc(ch)}.json</strong></label>"
                f"<span class='score'>core_meaning: {ncore:.1f}% | {esc(', '.join(nrules))} ({n_issue['max_prob']*100:.1f}%)</span></div>"
                f"<div class='meta-line'>{esc(nprobs_txt)}</div>"
                f"<div class='cmd-box small'><code>{esc(n_cmd)}</code><button onclick='copyCmd(this)'>Copy</button></div>"
                f"</div>"
            )
        # Per-chapter copyable redo commands (policy: redo flagged variations, heroes, and audio rather than dropping)
        v_flag_files = [x["file"] for x in (vrep.get("flagged") or [])]
        if v_flag_files:
            cmd = (
                f"python3 tools/gemini_image_batch.py submit "
                f"--mythology {myth_arg} --chapter {ch} --redo-variations {','.join(v_flag_files)} --live --wait"
            )
            sec_parts.append(
                f"<div class='cmd-box'><code>{esc(cmd)}</code>"
                f"<button onclick='copyCmd(this)'>Copy Var Redo Cmd</button></div>"
            )
        for lg in ("en", "hi"):
            bad = sorted({int(x["chunk"]) for x in (arep.get("flagged") or []) if x["lang"] == lg})
            if bad:
                cmd = (
                    f"python3 tools/generate_audio_gemini.py --mythology {myth_arg} "
                    f"--chapter {ch} --lang {lg} --chunks {','.join(str(x) for x in bad)} --redo"
                )
                sec_parts.append(
                    f"<div class='cmd-box'><code>{esc(cmd)}</code>"
                    f"<button onclick='copyCmd(this)'>Copy {lg.upper()} Audio Redo</button></div>"
                )

        slide_prompts = _load_slide_prompt_map(ch_dir / "studio_images")
        for item in h_items:
            item_idx += 1
            cid = f"chk_{ch}_hero_{item['hero']}"
            h_rel = f"{ch}/studio_images/{item['hero']}"
            hrules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule") or "hero_modesty_violation"]
            hprob = item.get("max_prob", item.get("prob", 0.0))
            hprobs_txt = " | ".join(
                f"{k}: {v*100:.0f}%" for k, v in sorted((item.get("probs") or {"hero_modesty_violation": hprob}).items(), key=lambda kv: -kv[1])
            )
            sp_txt = slide_prompts.get(int(item.get("slide") or 0), "")
            sp_html = f"<details class='prompt-box'><summary>Scene prompt (slide {item.get('slide')})</summary><p>{esc(sp_txt)}</p></details>" if sp_txt else ""
            h_slide_num = item.get("slide")
            hero_cmd_html = ""
            if h_slide_num:
                h_cmd = (
                    f"python3 tools/gemini_image_batch.py submit --mythology {myth_arg} "
                    f"--chapter {ch} --slides {int(h_slide_num)} --edit-from {item['hero']} "
                    f'--edit-note "Fix flagged {", ".join(hrules)} defect while preserving exact characters, garments, and scene." --live --wait'
                )
                hero_cmd_html = f"<div class='cmd-box small'><code>{esc(h_cmd)}</code><button onclick='copyCmd(this)'>Copy Hero Redo</button></div>"
            sec_parts.append(
                f"<div class='card kind-hero band-{esc(item['band'])}' data-kind='hero' data-band='{esc(item['band'])}' data-rules='{esc(','.join(hrules))}'>"
                f"<div class='card-hdr'><label><input type='checkbox' data-id='{esc(cid)}' onchange='saveCheck(this)'> "
                f"<span class='badge badge-{esc(item['band'])}'>HERO {esc(item['band'].upper())}</span> "
                f"<strong>{esc(item['hero'])}</strong></label>"
                f"<span class='score'>{esc(', '.join(hrules))} ({hprob*100:.1f}%)</span></div>"
                f"<div class='img-pair'><figure><a href='{esc(h_rel)}' target='_blank'><img loading='lazy' src='{esc(h_rel)}'></a><figcaption>HERO</figcaption></figure></div>"
                f"<div class='meta-line'>{esc(hprobs_txt)}</div>"
                f"{sp_html}"
                f"{hero_cmd_html}"
                f"</div>"
            )

        for item in v_items:
            item_idx += 1
            cid = f"chk_{ch}_var_{item['file']}"
            h_rel = f"{ch}/studio_images/{item['hero']}"
            v_rel = f"{ch}/studio_images/{item['file']}"
            rules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule")]
            probs_txt = " | ".join(
                f"{k}: {v*100:.0f}%" for k, v in sorted((item.get("probs") or {}).items(), key=lambda kv: -kv[1])
            )
            sp_txt = slide_prompts.get(int(item.get("slide") or 0), "")
            sp_html = f"<details class='prompt-box'><summary>Scene prompt (slide {item.get('slide')})</summary><p>{esc(sp_txt)}</p></details>" if sp_txt else ""
            single_cmd = (
                f"python3 tools/gemini_image_batch.py submit "
                f"--mythology {myth_arg} --chapter {ch} --redo-variations {item['file']} --live --wait"
            )
            sec_parts.append(
                f"<div class='card kind-var band-{esc(item['band'])}' data-kind='var' data-band='{esc(item['band'])}' data-rules='{esc(','.join(rules))}'>"
                f"<div class='card-hdr'><label><input type='checkbox' data-id='{esc(cid)}' onchange='saveCheck(this)'> "
                f"<span class='badge badge-{esc(item['band'])}'>VAR {esc(item['band'].upper())}</span> "
                f"<strong>{esc(item['file'])}</strong></label>"
                f"<span class='score'>{esc(', '.join(rules))} ({item['max_prob']*100:.1f}%)</span></div>"
                f"<div class='img-pair'>"
                f"<figure><a href='{esc(h_rel)}' target='_blank'><img loading='lazy' src='{esc(h_rel)}'></a><figcaption>HERO ({esc(item['hero'])})</figcaption></figure>"
                f"<figure><a href='{esc(v_rel)}' target='_blank'><img loading='lazy' src='{esc(v_rel)}'></a><figcaption>VARIATION ({esc(item['file'])})</figcaption></figure>"
                f"</div>"
                f"<div class='meta-line'>{esc(probs_txt)}</div>"
                f"{sp_html}"
                f"<div class='cmd-box small'><code>{esc(single_cmd)}</code><button onclick='copyCmd(this)'>Copy Redo</button></div>"
                f"</div>"
            )

        if a_items:
            tmap = _load_transcript_map(ch_dir, ch)
            for item in a_items:
                item_idx += 1
                cid = f"chk_{ch}_aud_{item['lang']}_{item['chunk']}"
                w_rel = f"{ch}/{item['file']}"
                rules = item.get("flagged_rules") or item.get("review_rules") or [item.get("max_rule")]
                probs_txt = " | ".join(
                    f"{k}: {v*100:.0f}%" for k, v in sorted((item.get("probs") or {}).items(), key=lambda kv: -kv[1])
                )
                transcript = tmap.get((item["lang"], int(item["chunk"])), "")
                single_cmd = (
                    f"python3 tools/generate_audio_gemini.py --mythology {myth_arg} "
                    f"--chapter {ch} --lang {item['lang']} --chunks {item['chunk']} --redo"
                )
                sec_parts.append(
                    f"<div class='card kind-audio band-{esc(item['band'])}' data-kind='audio' data-band='{esc(item['band'])}'>"
                    f"<div class='card-hdr'><label><input type='checkbox' data-id='{esc(cid)}' onchange='saveCheck(this)'> "
                    f"<span class='badge badge-{esc(item['band'])}'>AUDIO {esc(item['lang'].upper())} {esc(item['band'].upper())}</span> "
                    f"<strong>{esc(item['file'])}</strong></label>"
                    f"<span class='score'>{esc(', '.join(rules))} ({item['max_prob']*100:.1f}%)</span></div>"
                    f"<audio controls preload='none' src='{esc(w_rel)}'></audio>"
                    f"<p class='transcript'>{esc(transcript)}</p>"
                    f"<div class='meta-line'>{esc(probs_txt)}</div>"
                    f"<div class='cmd-box small'><code>{esc(single_cmd)}</code><button onclick='copyCmd(this)'>Copy Redo</button></div>"
                    f"</div>"
                )

        sec_parts.append("</section>")
        cards_html.append("\n".join(sec_parts))

    body_content = "\n".join(cards_html) if cards_html else "<p class='empty'>All audited chapters passed with zero flags or review items.</p>"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>MythologyMuse Decision QA Report ({esc(myth_root.name)})</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px; background: #121318; color: #e8eaed; line-height: 1.45; }}
  h1, h2 {{ margin: 0 0 12px; }}
  .summary {{ display: flex; flex-wrap: wrap; gap: 12px; margin: 14px 0 18px; }}
  .stat {{ background: #1e2028; border: 1px solid #313440; border-radius: 8px; padding: 10px 14px; font-size: 13px; }}
  .stat strong {{ display: block; font-size: 18px; margin-top: 2px; }}
  .filters {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px; align-items: center; }}
  .filters button {{ background: #262934; color: #e8eaed; border: 1px solid #3c4050; border-radius: 6px; padding: 6px 12px; cursor: pointer; }}
  .filters button.active {{ background: #3b82f6; border-color: #3b82f6; color: #fff; }}
  .chapter-sec {{ margin-bottom: 28px; padding-top: 14px; border-top: 1px solid #2b2e3a; }}
  .card {{ background: #1a1c24; border: 1px solid #2f3240; border-radius: 10px; padding: 14px; margin: 12px 0; }}
  .card.band-flag {{ border-left: 4px solid #ef4444; }}
  .card.band-review {{ border-left: 4px solid #f59e0b; }}
  .card.done {{ opacity: 0.45; }}
  .card-hdr {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; }}
  .badge {{ padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 700; margin-right: 6px; }}
  .badge-flag {{ background: #7f1d1d; color: #fecaca; }}
  .badge-review {{ background: #78350f; color: #fde68a; }}
  .score {{ font-family: ui-monospace, SFMono-Regular, monospace; font-size: 12px; color: #cbd5e1; }}
  .img-pair {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 12px; }}
  figure {{ margin: 0; background: #0f1015; border-radius: 6px; padding: 6px; }}
  figure img {{ width: 100%; height: auto; display: block; border-radius: 4px; }}
  figcaption {{ font-size: 11px; color: #9ca3af; margin-top: 4px; text-align: center; }}
  audio {{ width: 100%; margin: 6px 0 8px; }}
  .transcript {{ background: #13151b; border: 1px solid #272a36; border-radius: 6px; padding: 8px 10px; font-size: 13px; margin: 6px 0; white-space: pre-wrap; }}
  .meta-line {{ font-family: ui-monospace, SFMono-Regular, monospace; font-size: 11px; color: #94a3b8; margin-top: 8px; }}
  .prompt-box {{ margin-top: 6px; font-size: 12px; color: #cbd5e1; background: #13151b; border: 1px solid #272a36; border-radius: 6px; padding: 6px 10px; }}
  .prompt-box summary {{ cursor: pointer; color: #93c5fd; }}
  .prompt-box p {{ margin: 6px 0 0; white-space: pre-wrap; }}
  .cmd-box {{ display: flex; gap: 8px; align-items: center; background: #11131a; border: 1px solid #2a2e3c; border-radius: 6px; padding: 8px 10px; margin: 8px 0; }}
  .cmd-box.small {{ padding: 5px 8px; margin-top: 8px; }}
  .cmd-box code {{ flex: 1; font-size: 11.5px; word-break: break-all; color: #a5f3fc; }}
  .cmd-box button {{ background: #334155; color: #f8fafc; border: none; border-radius: 5px; padding: 5px 10px; cursor: pointer; font-size: 12px; white-space: nowrap; }}
  .cmd-box button:hover {{ background: #475569; }}
  .hidden {{ display: none !important; }}
  .empty {{ padding: 20px; background: #1a241e; border-radius: 8px; color: #86efac; }}
</style>
</head>
<body>
<h1>Gemini Decision QA Report - {esc(myth_root.name)}</h1>
<div class="summary">
  <div class="stat">Chapters Audited<strong>{tot['chapters']}</strong></div>
  <div class="stat">Variations Checked<strong>{tot['variations_checked']}</strong></div>
  <div class="stat">Var Flags / Review<strong>{tot['var_flagged']} / {tot['var_review']}</strong></div>
  <div class="stat">Hero Flags<strong>{tot['hero_flags']}</strong></div>
  <div class="stat">WAVs Checked<strong>{tot['audio_checked']}</strong></div>
  <div class="stat">Audio Flags / Review<strong>{tot['audio_flagged']} / {tot['audio_review']}</strong></div>
  <div class="stat">Narrations Confirmed<strong>{tot.get('narration_confirmed', 0)} / {tot.get('narration_checked', 0)}</strong></div>
  <div class="stat">Narr Flags / Review<strong>{tot.get('narration_flagged', 0)} / {tot.get('narration_review', 0)}</strong></div>
  <div class="stat">Total API Cost<strong>${tot['est_usd']:.4f}</strong></div>
  <div class="stat">Triaged<strong id="doneCount">0 / {item_idx}</strong></div>
</div>
<div class="filters">
  <button class="active" onclick="setFilter('all', this)">All ({item_idx})</button>
  <button onclick="setFilter('flag', this)">Flags Only ({tot['var_flagged'] + tot['audio_flagged'] + tot['hero_flags'] + tot.get('narration_flagged', 0)})</button>
  <button onclick="setFilter('review', this)">Review Only ({tot['var_review'] + tot['audio_review'] + tot.get('narration_review', 0)})</button>
  <button onclick="setFilter('var', this)">Variations ({tot['var_flagged'] + tot['var_review']})</button>
  <button onclick="setFilter('physics', this)">Physics Anomalies</button>
  <button onclick="setFilter('audio', this)">Audio ({tot['audio_flagged'] + tot['audio_review']})</button>
  <button onclick="setFilter('narration', this)">Narration ({tot.get('narration_flagged', 0) + tot.get('narration_review', 0)})</button>
  <button onclick="setFilter('hero', this)">Heroes ({tot['hero_flags']})</button>
</div>
{body_content}
<script>
const KEY = "mm_decision_qa_done_v1";
function loadDone() {{ try {{ return JSON.parse(localStorage.getItem(KEY) || "{{}}"); }} catch {{ return {{}}; }} }}
function updateCount() {{
  const boxes = document.querySelectorAll("input[type=checkbox][data-id]");
  let n = 0;
  boxes.forEach(b => {{ if (b.checked) n++; }});
  const el = document.getElementById("doneCount");
  if (el) el.textContent = n + " / " + boxes.length;
}}
function saveCheck(box) {{
  const m = loadDone();
  m[box.dataset.id] = box.checked;
  localStorage.setItem(KEY, JSON.stringify(m));
  box.closest(".card").classList.toggle("done", box.checked);
  updateCount();
}}
function copyCmd(btn) {{
  const code = btn.previousElementSibling.textContent;
  navigator.clipboard.writeText(code).then(() => {{
    const prev = btn.textContent;
    btn.textContent = "Copied!";
    setTimeout(() => btn.textContent = prev, 1200);
  }});
}}
function setFilter(mode, btn) {{
  document.querySelectorAll(".filters button").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  document.querySelectorAll(".card").forEach(card => {{
    let show = true;
    if (mode === "flag") show = card.dataset.band === "flag";
    else if (mode === "review") show = card.dataset.band === "review";
    else if (mode === "var") show = card.dataset.kind === "var";
    else if (mode === "physics") show = (card.dataset.rules || "").split(",").includes("physics_anomaly");
    else if (mode === "audio") show = card.dataset.kind === "audio";
    else if (mode === "narration") show = card.dataset.kind === "narration";
    else if (mode === "hero") show = card.dataset.kind === "hero";
    card.classList.toggle("hidden", !show);
  }});
  document.querySelectorAll(".chapter-sec").forEach(sec => {{
    const visible = sec.querySelectorAll(".card:not(.hidden)").length > 0;
    sec.classList.toggle("hidden", !visible);
  }});
}}
(function init() {{
  const m = loadDone();
  document.querySelectorAll("input[type=checkbox][data-id]").forEach(box => {{
    if (m[box.dataset.id]) {{
      box.checked = true;
      box.closest(".card").classList.add("done");
    }}
  }});
  updateCount();
}})();
</script>
</body>
</html>
"""


def audit_all_chapters(
    myth_root: Path,
    *,
    chapters_spec: str = "",
    include_variations: bool = True,
    include_audio: bool = True,
    include_narration: bool = True,
    resolution: str = "medium",
    check_heroes: bool = True,
    resume: bool = True,
    redo_variations: bool = False,
    redo_narration: bool = False,
    dry_run: bool = True,
    workers: int = DEFAULT_WORKERS,
    model: str | None = None,
    out_prefix: str = "decision_qa_report",
) -> dict:
    """Audit all completed chapters read-only and write consolidated MD + HTML + JSON reports."""
    myth_root = Path(myth_root).resolve()
    targets = discover_completed_chapters(
        myth_root,
        chapters_spec=chapters_spec,
        include_variations=include_variations,
        include_audio=include_audio,
        include_narration=include_narration,
    )
    resolved_model = model or os.getenv("GEMINI_DECISION_MODEL") or DEFAULT_DECISION_MODEL

    if dry_run:
        plan_rows: list[dict] = []
        tot_vars = tot_heroes = tot_wavs = tot_narr = 0
        tot_tokens = 0
        tot_usd = 0.0
        cached_vars = cached_audio = cached_narr = 0
        for t in targets:
            ch = t["chapter"]
            ch_dir = t["chapter_dir"]
            imgs = ch_dir / "studio_images"
            row: dict = {
                "chapter": ch,
                "vars_planned": 0,
                "heroes_planned": 0,
                "wavs_planned": 0,
                "narration_planned": 0,
                "est_usd": 0.0,
            }
            if t["has_variations"]:
                v_cache = imgs / "variations_decision_qa.json"
                if resume and not redo_variations and v_cache.is_file():
                    row["vars_cached"] = True
                    cached_vars += 1
                else:
                    vd = qa_chapter_variations(
                        imgs, resolution=resolution, check_heroes=check_heroes, dry_run=True, model=resolved_model
                    )
                    row["vars_planned"] = vd["variations_planned"]
                    row["heroes_planned"] = vd["heroes_planned"]
                    row["est_usd"] = round(row["est_usd"] + vd["est_usd"], 5)
                    tot_vars += vd["variations_planned"]
                    tot_heroes += vd["heroes_planned"]
                    tot_tokens += vd["est_input_tokens"]
                    tot_usd += vd["est_usd"]
            if t["has_audio"]:
                a_cache = ch_dir / f"audio_qa_{ch}.json"
                if resume and a_cache.is_file():
                    row["audio_cached"] = True
                    cached_audio += 1
                else:
                    ad = verify_chapter_audio(myth_root, ch, lang="both", dry_run=True, model=resolved_model)
                    row["wavs_planned"] = ad["chunks_planned"]
                    row["est_usd"] = round(row["est_usd"] + ad["est_usd"], 5)
                    tot_wavs += ad["chunks_planned"]
                    tot_tokens += ad["est_input_tokens"]
                    tot_usd += ad["est_usd"]
            if t.get("has_narration"):
                n_cache = ch_dir / f"narration_decision_qa_{ch}.json"
                if resume and not redo_narration and n_cache.is_file():
                    row["narration_cached"] = True
                    cached_narr += 1
                else:
                    nd = verify_chapter_narration(myth_root, ch, lang="both", dry_run=True, model=resolved_model)
                    row["narration_planned"] = 1
                    row["est_usd"] = round(row["est_usd"] + nd["est_usd"], 5)
                    tot_narr += 1
                    tot_tokens += nd["est_input_tokens"]
                    tot_usd += nd["est_usd"]
            plan_rows.append(row)
        return {
            "dry_run": True,
            "mythology": _rel_myth_arg(myth_root),
            "model": resolved_model,
            "resolution": resolution,
            "resume": resume,
            "chapters_count": len(targets),
            "cached_variation_chapters": cached_vars,
            "cached_audio_chapters": cached_audio,
            "cached_narration_chapters": cached_narr,
            "variations_planned": tot_vars,
            "heroes_planned": tot_heroes,
            "wavs_planned": tot_wavs,
            "narration_planned": tot_narr,
            "est_input_tokens": tot_tokens,
            "est_usd": round(tot_usd, 5),
            "chapters": plan_rows,
        }

    chapter_reports: list[dict] = []
    for idx, t in enumerate(targets, 1):
        ch = t["chapter"]
        ch_dir = t["chapter_dir"]
        imgs = ch_dir / "studio_images"
        vrep = None
        arep = None
        nrep = None
        if t["has_variations"]:
            v_cache = imgs / "variations_decision_qa.json"
            if resume and not redo_variations and v_cache.is_file():
                try:
                    vrep = json.loads(v_cache.read_text(encoding="utf-8"))
                    print(f"[{idx}/{len(targets)}] {ch}: reused cached variations QA", file=sys.stderr, flush=True)
                except (json.JSONDecodeError, OSError):
                    vrep = None
            if vrep is None:
                print(f"[{idx}/{len(targets)}] {ch}: auditing variations...", file=sys.stderr, flush=True)
                vrep = qa_chapter_variations(
                    imgs,
                    resolution=resolution,
                    check_heroes=check_heroes,
                    apply_flags=False,  # strictly read-only audit!
                    dry_run=False,
                    workers=workers,
                    model=model,
                )
        if t["has_audio"]:
            a_cache = ch_dir / f"audio_qa_{ch}.json"
            if resume and a_cache.is_file():
                try:
                    arep = json.loads(a_cache.read_text(encoding="utf-8"))
                    print(f"[{idx}/{len(targets)}] {ch}: reused cached audio QA", file=sys.stderr, flush=True)
                except (json.JSONDecodeError, OSError):
                    arep = None
            if arep is None:
                print(f"[{idx}/{len(targets)}] {ch}: auditing EN+HI audio...", file=sys.stderr, flush=True)
                arep = verify_chapter_audio(
                    myth_root,
                    ch,
                    lang="both",
                    dry_run=False,
                    workers=workers,
                    model=model,
                )
        if t.get("has_narration"):
            n_cache = ch_dir / f"narration_decision_qa_{ch}.json"
            if resume and not redo_narration and n_cache.is_file():
                try:
                    nrep = json.loads(n_cache.read_text(encoding="utf-8"))
                    print(f"[{idx}/{len(targets)}] {ch}: reused cached narration QA", file=sys.stderr, flush=True)
                except (json.JSONDecodeError, OSError):
                    nrep = None
            if nrep is None:
                print(f"[{idx}/{len(targets)}] {ch}: auditing narration faithfulness...", file=sys.stderr, flush=True)
                nrep = verify_chapter_narration(
                    myth_root,
                    ch,
                    lang="both",
                    dry_run=False,
                    model=model,
                )
        # Keep report lean by omitting full per-item `all_results` / `chunks` arrays (already saved per chapter).
        chapter_reports.append({
            "chapter": ch,
            "variations": ({k: v for k, v in vrep.items() if k != "all_results"} if vrep else None),
            "audio": ({k: v for k, v in arep.items() if k != "chunks"} if arep else None),
            "narration": nrep,
        })

    def _sum_v(k: str) -> int:
        return sum(int(((c.get("variations") or {}).get("summary") or {}).get(k, 0)) for c in chapter_reports)

    def _sum_a(k: str) -> int:
        return sum(int(((c.get("audio") or {}).get("summary") or {}).get(k, 0)) for c in chapter_reports)

    def _sum_n(k: str) -> int:
        return sum(int(((c.get("narration") or {}).get("summary") or {}).get(k, 0)) for c in chapter_reports)

    total_tokens = _sum_v("total_input_tokens") + _sum_a("total_input_tokens") + _sum_n("total_input_tokens")
    total_usd = round(
        sum(float(((c.get("variations") or {}).get("summary") or {}).get("est_usd", 0.0)) for c in chapter_reports)
        + sum(float(((c.get("audio") or {}).get("summary") or {}).get("est_usd", 0.0)) for c in chapter_reports)
        + sum(float(((c.get("narration") or {}).get("summary") or {}).get("est_usd", 0.0)) for c in chapter_reports),
        6,
    )
    summary_report = {
        "mythology": _rel_myth_arg(myth_root),
        "model": resolved_model,
        "resolution": resolution,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "read_only": True,
        "totals": {
            "chapters": len(chapter_reports),
            "variations_checked": _sum_v("variations_checked"),
            "var_passed": _sum_v("passed"),
            "var_flagged": _sum_v("flagged"),
            "var_review": _sum_v("review"),
            "heroes_checked": _sum_v("heroes_checked"),
            "hero_flags": _sum_v("hero_flags"),
            "audio_checked": _sum_a("chunks_checked"),
            "audio_passed": _sum_a("passed"),
            "audio_flagged": _sum_a("flagged"),
            "audio_review": _sum_a("review"),
            "narration_checked": _sum_n("checked"),
            "narration_passed": _sum_n("passed"),
            "narration_flagged": _sum_n("flagged"),
            "narration_review": _sum_n("review"),
            "narration_confirmed": _sum_n("core_meaning_confirmed"),
            "errors": _sum_v("errors") + _sum_a("errors") + _sum_n("errors"),
            "total_input_tokens": total_tokens,
            "est_usd": total_usd,
        },
        "chapters": chapter_reports,
    }
    out_dir = myth_root / "outputs"
    json_path = out_dir / f"{out_prefix}.json"
    md_path = out_dir / f"{out_prefix}.md"
    html_path = out_dir / f"{out_prefix}.html"
    write_atomic_json(json_path, summary_report)
    write_atomic_text(md_path, render_audit_report_md(summary_report, myth_root))
    write_atomic_text(html_path, render_audit_report_html(summary_report, myth_root))
    summary_report["report_files"] = {
        "json": str(json_path),
        "markdown": str(md_path),
        "html": str(html_path),
    }
    return summary_report


# --- CLI ----------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    from muse_client import resolve_mythology_root

    ap = argparse.ArgumentParser(
        description="MythologyMuse Gemini Decisions API QA gates (variation visual QA, TTS audio QA, and narration faithfulness QA)"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_hero = sub.add_parser("qa-heroes", help="Hero-First Gemini Decision QA gate on finalized heroes (or R1-R3 --candidates) BEFORE variations")
    p_hero.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_hero.add_argument("--chapter", required=True)
    p_hero.add_argument("--slides", default=None, help="comma-separated slide numbers")
    p_hero.add_argument("--candidates", action="store_true",
                        help="pre-screen latest unfinalized slide_NN_candidate_k.jpg renders before comic-art-critique")
    p_hero.add_argument("--resolution", choices=("low", "medium", "high"), default="medium")
    p_hero.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_hero.add_argument("--model", default=None)
    p_hero.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    p_var = sub.add_parser("qa-variations", help="run Hero-First Gemini Decision visual QA on chapter heroes and unflagged variations")
    p_var.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_var.add_argument("--chapter", required=True)
    p_var.add_argument("--slides", default=None, help="comma-separated slide numbers")
    p_var.add_argument("--resolution", choices=("low", "medium", "high"), default="medium")
    p_var.add_argument("--no-hero-check", action="store_true")
    p_var.add_argument("--stop-on-hero-flags", action="store_true",
                       help="skip evaluating variations for slides whose hero is flagged (fix hero first)")
    p_var.add_argument("--apply", action="store_true",
                       help="record auto-flagged variations into variations_audit.json")
    p_var.add_argument("--apply-review", action="store_true",
                       help="with --apply, also flag `review` band items (conservative)")
    p_var.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_var.add_argument("--model", default=None)
    p_var.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    p_aud = sub.add_parser("verify-audio", help="run Gemini Decision audio QA on synthesized EN/HI WAVs")
    p_aud.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_aud.add_argument("--chapter", required=True)
    p_aud.add_argument("--lang", choices=("en", "hi", "both"), default="both")
    p_aud.add_argument("--chunks", default="", help="1-based chunk indices/ranges, e.g. '1-5,9'")
    p_aud.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_aud.add_argument("--model", default=None)
    p_aud.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    p_nar = sub.add_parser(
        "verify-narration",
        help="run Gemini Decision faithfulness QA comparing narration_<ch>.json against the original source chapter",
    )
    p_nar.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_nar.add_argument("--chapter", required=True)
    p_nar.add_argument("--lang", choices=("en", "hi", "both"), default="both")
    p_nar.add_argument("--model", default=None)
    p_nar.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    p_all = sub.add_parser("audit-all", help="read-only QA audit across all completed chapters -> consolidated MD + HTML + JSON report")
    p_all.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_all.add_argument("--chapters", default="", help="optional chapter filter, e.g. '0-16' or '1,5,10'")
    p_all.add_argument("--skip-variations", action="store_true", help="skip variation/hero image QA")
    p_all.add_argument("--skip-audio", action="store_true", help="skip EN/HI WAV audio QA")
    p_all.add_argument("--skip-narration", action="store_true", help="skip narration faithfulness QA")
    p_all.add_argument("--resolution", choices=("low", "medium", "high"), default="medium")
    p_all.add_argument("--no-hero-check", action="store_true")
    p_all.add_argument("--redo", action="store_true", help="ignore cached per-chapter QA JSONs and re-run all chapters")
    p_all.add_argument("--redo-variations", action="store_true",
                       help="re-run variation/hero image QA across all chapters while reusing cached audio/narration QA JSONs")
    p_all.add_argument("--redo-narration", action="store_true",
                       help="re-run narration faithfulness QA across all chapters while reusing cached variation/audio QA JSONs")
    p_all.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_all.add_argument("--model", default=None)
    p_all.add_argument("--out-prefix", default="decision_qa_report")
    p_all.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    args = ap.parse_args(argv)
    try:
        myth_root = resolve_mythology_root(args.mythology)
        if args.cmd == "qa-heroes":
            slide_list = None
            if args.slides:
                slide_list = [int(x.strip()) for x in args.slides.split(",") if x.strip()]
            images = myth_root / "outputs" / args.chapter / "studio_images"
            rep = qa_chapter_heroes(
                images,
                slides=slide_list,
                candidates=args.candidates,
                resolution=args.resolution,
                dry_run=not args.live,
                workers=args.workers,
                model=args.model,
            )
            compact = {k: v for k, v in rep.items() if k != "all_results"}
            print(json.dumps(compact, ensure_ascii=False, indent=2))
            if not args.live:
                return 0
            s = rep["summary"]
            return 1 if (s["flagged"] or s["review"] or s["errors"]) else 0

        if args.cmd == "qa-variations":
            slide_list = None
            if args.slides:
                slide_list = [int(x.strip()) for x in args.slides.split(",") if x.strip()]
            images = myth_root / "outputs" / args.chapter / "studio_images"
            rep = qa_chapter_variations(
                images,
                slides=slide_list,
                resolution=args.resolution,
                check_heroes=not args.no_hero_check,
                stop_on_hero_flags=args.stop_on_hero_flags,
                apply_flags=args.apply,
                include_review_in_apply=args.apply_review,
                dry_run=not args.live,
                workers=args.workers,
                model=args.model,
            )
            # Keep stdout concise: omit full `all_results` dump (written to JSON report).
            compact = {k: v for k, v in rep.items() if k != "all_results"}
            print(json.dumps(compact, ensure_ascii=False, indent=2))
            if not args.live:
                return 0
            s = rep["summary"]
            return 1 if (s["flagged"] or s["review"] or s["hero_flags"] or s["errors"]) else 0

        if args.cmd == "verify-audio":
            rep = verify_chapter_audio(
                myth_root,
                args.chapter,
                lang=args.lang,
                chunks_spec=args.chunks,
                dry_run=not args.live,
                workers=args.workers,
                model=args.model,
            )
            compact = {k: v for k, v in rep.items() if k != "chunks"}
            print(json.dumps(compact, ensure_ascii=False, indent=2))
            if not args.live:
                return 0
            s = rep["summary"]
            return 1 if (s["flagged"] or s["review"] or s["missing_wavs"] or s["errors"]) else 0

        if args.cmd == "verify-narration":
            rep = verify_chapter_narration(
                myth_root,
                args.chapter,
                lang=args.lang,
                dry_run=not args.live,
                model=args.model,
            )
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            if not args.live:
                return 0
            return 0 if rep.get("band") == "pass" else 1

        if args.cmd == "audit-all":
            rep = audit_all_chapters(
                myth_root,
                chapters_spec=args.chapters,
                include_variations=not args.skip_variations,
                include_audio=not args.skip_audio,
                include_narration=not args.skip_narration,
                resolution=args.resolution,
                check_heroes=not args.no_hero_check,
                resume=not args.redo,
                redo_variations=args.redo_variations,
                redo_narration=args.redo_narration,
                dry_run=not args.live,
                workers=args.workers,
                model=args.model,
                out_prefix=args.out_prefix,
            )
            if not args.live:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
                return 0
            compact = {k: v for k, v in rep.items() if k != "chapters"}
            print(json.dumps(compact, ensure_ascii=False, indent=2))
            t = rep["totals"]
            return 1 if (
                t["var_flagged"]
                or t["var_review"]
                or t["hero_flags"]
                or t["audio_flagged"]
                or t["audio_review"]
                or t.get("narration_flagged", 0)
                or t.get("narration_review", 0)
                or t["errors"]
            ) else 0
    except (ValueError, FileNotFoundError, DecisionKeyMissing) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except DecisionAPIError as e:
        print(f"api error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
