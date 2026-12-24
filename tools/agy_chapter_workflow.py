#!/usr/bin/env python3
"""MythologyMuse - Antigravity `run_workflow` chapter orchestrator.

Replaces Meta Muse API calls (`MUSE_API_KEY`) for all text-artifact stages
with isolated Antigravity workflow agents (`type_name="research"`, strict JSON
schemas via `finish`), while keeping 100% file/schema compatibility with
`studio/`, `generate_audio_gemini.py`, `build_video.py`, and `run_chapter.py`.

Run via Antigravity's `run_workflow` tool:
    run_workflow(
        ScriptPath="/Users/neerav/Documents/Projects/MythologyMuse/tools/agy_chapter_workflow.py",
        Args={"chapter": "Book_1_Bala_Kanda_Chapter_7"},
        Description="Generate MythologyMuse Chapter 7 artifacts via Antigravity",
    )

Key improvements over sequential API runs:
  - 3-tier model routing: `creator_model` (default "inherit", run chat at High
    thinking) on narration, reflection, entity design, storyboard, and panel
    prompts; `judge_model` (default "pro") on QA reviewers and storyboard eval
    so judges stay strict; `fast_model` (default "flash") on extraction, Hindi,
    chapter metadata copy, semantic AV-map, and Flow video direction.
  - Stage V (Storyboard Eval) runs BEFORE Stage F (Panel Prompts) and Stage H
    (Hindi Storyboard), avoiding wasted calls on rejected storyboards.
  - Stage S (Storyboard) receives ONLY this chapter's extracted entities from
    Stage E instead of the full multi-book repository.
  - Inline deterministic face-cap gate (`max_faces`) on Stage S and
    `prescan_prompt` (gore + face-negation) auto-heal on Stage F.
  - Stage F and Stage H run concurrently across parallel 5-slide chunks with
    per-chunk disk persistence for clean resume on interruption.
  - Optional `output_root` shadow mode for zero-risk A/B benchmarking.
"""

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(WORKSPACES[0]).resolve() if WORKSPACES else Path.cwd().resolve()
for _dir in (str(ROOT / "tools"), str(ROOT / "studio")):
    if _dir not in sys.path:
        sys.path.insert(0, _dir)

import agy_helpers as H  # noqa: E402
import av_map_stage as avmap  # noqa: E402
import bridge_stage as bridge  # noqa: E402
import comic_stage as comic  # noqa: E402
import finalize as finalize_mod  # noqa: E402
import flow_video_stage as flowvid  # noqa: E402
import gemini_decision as decision_qa  # noqa: E402
import metadata_stage as metadata  # noqa: E402
import muse_client as mc  # noqa: E402
import podcast_stage as podcast  # noqa: E402
import variation_plan_stage as varplan  # noqa: E402


# --- Args & configuration -----------------------------------------------------
cfg = dict(args or {})
CHAPTER = str(cfg.get("chapter") or "").strip()
if not CHAPTER:
    raise ValueError("Missing required workflow arg: `chapter` (e.g. Book_1_Bala_Kanda_Chapter_7)")

MYTHOLOGY = str(cfg.get("mythology") or "mythologies/ramayana_dutt")
OUTPUT_ROOT = str(cfg.get("output_root") or "").strip()
WITH_HINDI = bool(cfg.get("with_hindi", True))
SEMANTIC_AVMAP = bool(cfg.get("semantic_avmap", False))
WITH_FLOW_VIDEO = bool(cfg.get("with_flow_video", False))
FLOW_SEGMENTS = str(cfg.get("flow_segments") or "").strip()
WITH_VARIATION_PLAN = bool(cfg.get("with_variation_plan", False))
VARIATION_BATCH = max(1, int(cfg.get("variation_batch", 3)))
VARIATION_TIER = str(cfg.get("variation_tier") or "creator").strip().lower()
if VARIATION_TIER not in ("creator", "judge", "fast"):
    VARIATION_TIER = "creator"
VARIATION_ADAPTIVE_GRIDS = bool(cfg.get("variation_adaptive_grids", True))
VARIATION_MAX_GRIDS = max(1, min(2, int(cfg.get("variation_max_grids", 2))))
VARIATION_MIN_SHOT_S = float(cfg.get("variation_min_shot_s", varplan.DEFAULT_MIN_SHOT_S))
VARIATION_SNAP_PAUSES = bool(cfg.get("variation_snap_pauses", True))
VARIATION_REQUIRE_AUDIO = bool(cfg.get("variation_require_audio", True))
REDO_PODCAST = bool(cfg.get("redo_podcast", False))
REDO_DISCUSSION = bool(cfg.get("redo_discussion", False))
TIGHTEN_EXISTING_DISCUSSION = bool(cfg.get("tighten_existing_discussion", True))
REDO_COMIC = bool(cfg.get("redo_comic", False))
SHEETS_FIRST = bool(cfg.get("sheets_first", False))
PREV_RECAP = str(cfg.get("prev_recap") or "")
AUTO_RECAP = bool(cfg.get("auto_recap", True))
MAX_QA_LOOPS = int(cfg.get("max_qa_loops", 2))
MAX_SB_RETRIES = int(cfg.get("max_storyboard_retries", 2))
MAX_EVAL_LOOPS = int(cfg.get("max_eval_loops", 2))
MAX_FACES = int(cfg.get("max_faces", 5))
CREATOR_MODEL = str(cfg.get("creator_model") or "inherit")
JUDGE_MODEL = str(cfg.get("judge_model") or "pro")
FAST_MODEL = str(cfg.get("fast_model") or "flash")
DESIGN_BATCH = max(1, int(cfg.get("design_batch", 8)))
PANEL_BATCH = max(1, int(cfg.get("panel_batch", 5)))
HINDI_BATCH = max(1, int(cfg.get("hindi_batch", 5)))
FLOW_BATCH = max(1, int(cfg.get("flow_batch", 3)))
DECISION_NARRATION_QA = bool(cfg.get("decision_narration_qa", True))
DECISION_NARRATION_FIRST = bool(cfg.get("decision_narration_first", True))
DECISION_MODEL = str(cfg.get("decision_model") or "").strip() or None
DECISION_STRICT_REVIEW = bool(cfg.get("decision_strict_review", False))
STAGES = H.parse_stages(
    cfg.get("stages", "all"),
    with_flow_video=WITH_FLOW_VIDEO,
    with_variation_plan=WITH_VARIATION_PLAN,
)

PROMPTS_DIR = ROOT / "prompts"
SOURCE_MYTH_ROOT = mc.resolve_mythology_root(MYTHOLOGY)
if any(s in STAGES for s in ("podcast", "comic")):
    mc.parse_chapter_id(CHAPTER)

if OUTPUT_ROOT:
    WORK_ROOT = H.prepare_shadow_root(SOURCE_MYTH_ROOT, Path(OUTPUT_ROOT))
    log(f"Shadow mode active: reading sources from {SOURCE_MYTH_ROOT.name}, writing to {WORK_ROOT}")
else:
    WORK_ROOT = SOURCE_MYTH_ROOT

CHAPTER_DIR = mc.assert_inside(WORK_ROOT, Path("outputs") / CHAPTER)
CHAPTER_DIR.mkdir(parents=True, exist_ok=True)

STATS = {
    "chapter": CHAPTER,
    "work_root": str(WORK_ROOT),
    "stages_requested": STAGES,
    "stages_completed": [],
    "stages_skipped": [],
    "creator_model": CREATOR_MODEL,
    "judge_model": JUDGE_MODEL,
    "fast_model": FAST_MODEL,
    "agent_calls_creator": 0,
    "agent_calls_judge": 0,
    "agent_calls_fast": 0,
    "new_entities_designed": 0,
    "prescan_repairs": 0,
    "narration_decision": None,
    "narration_decision_fast_pass": False,
    "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
}


def _atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


async def run_agent(prompt_text: str, schema: dict, role: str, tier: str):
    """Invoke a zero-tool research workflow agent on the requested model tier."""
    if tier == "creator":
        model = CREATOR_MODEL
        STATS["agent_calls_creator"] += 1
    elif tier == "judge":
        model = JUDGE_MODEL
        STATS["agent_calls_judge"] += 1
    else:
        model = FAST_MODEL
        STATS["agent_calls_fast"] += 1
    return await agent(
        prompt_text,
        schema=schema,
        role=role,
        type_name="research",
        model=model,
    )


# ==============================================================================
# STAGE 1: PODCAST (Narration -> Decision Fast-Pass / QA A Escalation -> Reflection -> QA B)
# ==============================================================================
def _compact_narration_decision(rep: dict) -> dict:
    return {
        "band": rep.get("band"),
        "core_meaning_confirmed": bool(rep.get("core_meaning_confirmed")),
        "core_meaning_prob": rep.get("core_meaning_prob"),
        "max_rule": rep.get("max_rule"),
        "max_prob": rep.get("max_prob"),
        "flagged_rules": rep.get("flagged_rules") or [],
        "review_rules": rep.get("review_rules") or [],
        "model": rep.get("model"),
        "est_usd": float((rep.get("usage") or {}).get("est_usd", 0.0)),
        "report_file": rep.get("report_file"),
    }


def run_narration_decision_gate(
    source_content: str,
    segs: list[dict],
    recap_text: str,
) -> dict | None:
    """Run Gemini Decision faithfulness gate on candidate narration segments."""
    try:
        api_key, base_url, resolved_model = decision_qa.resolve_credentials(model=DECISION_MODEL)
    except decision_qa.DecisionKeyMissing as exc:
        log(f"[podcast:narration] decision faithfulness skipped: {exc}")
        STATS["narration_decision"] = {"skipped": "missing_api_key"}
        return None
    try:
        res = decision_qa.evaluate_narration_faithfulness(
            source_content,
            segs,
            chapter=CHAPTER,
            lang="both",
            prev_recap=recap_text,
            api_key=api_key,
            base_url=base_url,
            model=resolved_model,
        )
    except (decision_qa.DecisionAPIError, ValueError) as exc:
        log(f"[podcast:narration] decision faithfulness error: {exc}")
        STATS["narration_decision"] = {"error": str(exc)}
        return None

    in_tok = int((res.get("usage") or {}).get("input_tokens", 0))
    actual_usd = float((res.get("usage") or {}).get("est_usd", 0.0))
    out_path = CHAPTER_DIR / f"narration_decision_qa_{CHAPTER}.json"
    report = {
        **res,
        "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "thresholds": decision_qa.NARRATION_RULE_THRESHOLDS,
        "has_prev_recap": bool(recap_text),
        "redo_command": (
            f"python3 tools/podcast_stage.py --mythology {MYTHOLOGY} --chapter {CHAPTER} --verify-narration"
            if res["band"] != "pass"
            else None
        ),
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
        "report_file": str(out_path),
    }
    _atomic_write_json(out_path, report)
    STATS["narration_decision"] = _compact_narration_decision(report)
    return report


async def run_podcast_phase(
    kind: str,
    gen_prompt: str,
    qa_prompt: str,
    user_context: str,
    *,
    source_content: str = "",
    recap_text: str = "",
    expected_count: int | None = None,
) -> tuple[list[dict], str, bool]:
    phase_hdr = (
        "PHASE: NARRATION - apply Rubric A only.\n\n"
        if kind == "narration"
        else "PHASE: REFLECTION - apply Rubric B only.\n\n"
    )
    critique = ""
    qa_md = ""
    segs: list[dict] = []
    attempt = 0

    while True:
        role_gen = f"Podcast {kind} writer (try {attempt + 1})"
        count_note = (
            f" Output EXACTLY {expected_count} segments in the same order and theme alignment."
            if expected_count is not None
            else ""
        )
        prompt_gen = H.wrap_prompt(
            gen_prompt,
            user_context + critique,
            extra_notes=(
                "Pass the segments array inside `{segments: [...]}` to `finish`. "
                "Every segment MUST have `character`='Kavya', `voice`='Hindi (Female)', "
                "non-empty `text` (Hindi) and `text_en` (English), both ending with the "
                "EXACT same trailing emotion tag." + count_note
            ),
        )
        res = await run_agent(prompt_gen, H.SEGMENTS_SCHEMA, role_gen, tier="creator")
        segs = res.get("segments") if isinstance(res, dict) else []
        problems = podcast.validate_segments(segs, kind, expected_count=expected_count)
        if problems:
            log(f"[podcast:{kind}] validation failed try {attempt + 1}: {problems[:4]}")
            if attempt >= MAX_QA_LOOPS:
                qa_md = "VALIDATION FAILED (no QA call):\n- " + "\n- ".join(problems)
                return segs, qa_md, False
            critique = (
                "\n\nVALIDATION FEEDBACK (fix EVERY item, keep the schema):\n- "
                + "\n- ".join(problems)
            )
            attempt += 1
            continue

        # Narration Decision-first fast-pass gate: skip `pro` reviewer when clean;
        # escalate to `pro` (`reviewer.md`) on review/flag/borderline so creator gets
        # exact segment-level weaknesses instead of generic Decision hints.
        dec_first = None
        dec_focus_note = ""
        if (
            kind == "narration"
            and DECISION_NARRATION_QA
            and DECISION_NARRATION_FIRST
            and source_content
        ):
            dec_first = run_narration_decision_gate(source_content, segs, recap_text)
            if dec_first is not None:
                log(
                    f"[podcast:narration] decision-first gate try {attempt + 1}: "
                    f"band={dec_first['band']} core_meaning={dec_first['core_meaning_prob']:.3f} "
                    f"confirmed={dec_first['core_meaning_confirmed']} "
                    f"max={dec_first['max_rule']}({dec_first['max_prob']:.3f}) "
                    f"(${dec_first['usage']['est_usd']:.5f})"
                )
                if decision_qa.is_narration_fast_pass(dec_first):
                    STATS["narration_decision_fast_pass"] = True
                    qa_md = decision_qa.format_narration_fast_pass_md(dec_first)
                    log(f"[podcast:narration] try {attempt + 1}: {len(segs)} segs -> FAST-PASS APPROVED (pro judge skipped)")
                    return segs, qa_md, True
                dec_focus_note = (
                    "\n\nDECISION PRE-SCREEN FOCUS HINTS (verify carefully against the source text; "
                    "approve if these are false positives, or cite exact segment weaknesses if real):\n"
                    + decision_qa.format_narration_decision_feedback(dec_first)
                )

        # Fresh cold-read QA agent on judge tier (`pro` by default)
        role_qa = f"Podcast {kind} QA reviewer (try {attempt + 1})"
        prompt_qa = H.wrap_prompt(
            qa_prompt,
            phase_hdr
            + user_context
            + "\n\nCANDIDATE:\n"
            + json.dumps(segs, ensure_ascii=False)
            + dec_focus_note,
            extra_notes=(
                "Return `{strengths, weaknesses, verdict}` via `finish`. "
                "`verdict` MUST be 'APPROVED' or 'REJECTED'. On APPROVED, set `weaknesses` to []."
            ),
        )
        qa_obj = await run_agent(prompt_qa, H.QA_SCHEMA, role_qa, tier="judge")
        qa_md = H.format_qa_markdown(qa_obj)
        verdict = podcast.parse_verdict(qa_md)
        log(f"[podcast:{kind}] try {attempt + 1}: {len(segs)} segs -> QA={verdict}")
        if verdict == "APPROVED":
            if kind == "narration" and DECISION_NARRATION_QA and source_content:
                dec = dec_first if dec_first is not None else run_narration_decision_gate(
                    source_content, segs, recap_text
                )
                if dec is not None:
                    if dec_first is None:
                        log(
                            f"[podcast:narration] decision faithfulness try {attempt + 1}: "
                            f"band={dec['band']} core_meaning={dec['core_meaning_prob']:.3f} "
                            f"confirmed={dec['core_meaning_confirmed']} "
                            f"max={dec['max_rule']}({dec['max_prob']:.3f}) "
                            f"(${dec['usage']['est_usd']:.5f})"
                        )
                    must_retry = dec["band"] == "flag" or (
                        DECISION_STRICT_REVIEW and dec["band"] == "review"
                    )
                    if must_retry:
                        dec_fb = decision_qa.format_narration_decision_feedback(dec)
                        qa_body = qa_md.rsplit("\n", 1)[0] if "\n" in qa_md else qa_md
                        qa_md = f"{qa_body}\n\n{dec_fb}\nREJECTED"
                        attempt += 1
                        if attempt > MAX_QA_LOOPS:
                            return segs, qa_md, False
                        critique = (
                            "\n\nPREVIOUS DRAFT (revise to faithfully match the original source text "
                            "and preserve its core meaning without inventing or altering events):\n"
                            + json.dumps(segs, ensure_ascii=False)
                            + "\n\n"
                            + dec_fb
                        )
                        continue
            return segs, qa_md, True

        attempt += 1
        if attempt > MAX_QA_LOOPS:
            return segs, qa_md, False
        critique = (
            "\n\nPREVIOUS DRAFT (revise and improve, do not drop beats):\n"
            + json.dumps(segs, ensure_ascii=False)
            + "\n\nREVIEWER FEEDBACK (address every weakness fully):\n"
            + qa_md
        )


if "podcast" in STAGES:
    phase("Stage 1: Podcast (Narration & Reflection)")
    script_path = CHAPTER_DIR / f"script_{CHAPTER}.json"
    if script_path.is_file() and not REDO_PODCAST and not REDO_DISCUSSION:
        log(f"[podcast] {script_path.name} exists, skipping (set redo_podcast=true or redo_discussion=true to rebuild)")
        STATS["stages_skipped"].append("podcast")
    else:
        source_content = mc.load_chapter_content(WORK_ROOT, CHAPTER)
        agent1_prompt = podcast.load_prompt(PROMPTS_DIR, "agent1_narration.md")
        reviewer_prompt = podcast.load_prompt(PROMPTS_DIR, "reviewer.md")
        agent3_prompt = podcast.load_prompt(PROMPTS_DIR, "agent3_reflection.md")

        recap_text = PREV_RECAP
        if not recap_text and AUTO_RECAP:
            recap_text = (
                podcast.build_prev_recap(WORK_ROOT, CHAPTER)
                or podcast.build_prev_recap(SOURCE_MYTH_ROOT, CHAPTER)
            )
        log(f"[podcast] prev recap: {len(recap_text)} chars")
        recap_hdr = f"PREVIOUS CHAPTER recap:\n{recap_text}\n\n" if recap_text else ""
        narr_ctx = (
            f"{recap_hdr}MYTHOLOGY CHAPTER (source of truth - narrate ONLY this):\n"
            f"{source_content}"
        )

        if REDO_DISCUSSION and not REDO_PODCAST:
            narr_path = CHAPTER_DIR / f"narration_{CHAPTER}.json"
            if not narr_path.is_file():
                raise RuntimeError(
                    f"redo_discussion requires existing {narr_path.name} (run full podcast stage first)"
                )
            narration = json.loads(narr_path.read_text(encoding="utf-8"))
            narr_probs = podcast.validate_segments(narration, "narration")
            if narr_probs:
                raise RuntimeError(
                    f"redo_discussion: existing {narr_path.name} failed validation: {narr_probs[0]}"
                )
            qa1_path = CHAPTER_DIR / f"narration_qa_{CHAPTER}.md"
            qa1 = qa1_path.read_text(encoding="utf-8") if qa1_path.is_file() else "APPROVED"
            ok1 = True
            log(f"[podcast] redo_discussion: locked existing narration ({len(narration)} segs untouched)")
        else:
            adopted_narr = (
                None if REDO_PODCAST else H.podcast_narration_approved(CHAPTER_DIR, CHAPTER)
            )
            if adopted_narr is not None:
                narration = adopted_narr
                qa1 = (CHAPTER_DIR / f"narration_qa_{CHAPTER}.md").read_text(encoding="utf-8")
                ok1 = True
                log(f"[podcast] adopted saved approved narration ({len(narration)} segs)")
                if DECISION_NARRATION_QA:
                    dec_path = CHAPTER_DIR / f"narration_decision_qa_{CHAPTER}.json"
                    if dec_path.is_file():
                        try:
                            STATS["narration_decision"] = _compact_narration_decision(
                                json.loads(dec_path.read_text(encoding="utf-8"))
                            )
                        except (json.JSONDecodeError, OSError):
                            pass
                    else:
                        dec = run_narration_decision_gate(source_content, narration, recap_text)
                        if dec is not None:
                            log(
                                f"[podcast:narration] adopted decision faithfulness: "
                                f"band={dec['band']} core_meaning={dec['core_meaning_prob']:.3f} "
                                f"confirmed={dec['core_meaning_confirmed']}"
                            )
            else:
                narration, qa1, ok1 = await run_podcast_phase(
                    "narration",
                    agent1_prompt,
                    reviewer_prompt,
                    narr_ctx,
                    source_content=source_content,
                    recap_text=recap_text,
                )
                _atomic_write_json(CHAPTER_DIR / f"narration_{CHAPTER}.json", narration)
                _atomic_write_text(CHAPTER_DIR / f"narration_qa_{CHAPTER}.md", qa1 + "\n")

        disc_ctx = (
            "ORIGINAL CHAPTER (for grounding):\n"
            + source_content
            + "\n\nNARRATION SCRIPT (reflect on THIS story):\n"
            + json.dumps(narration, ensure_ascii=False)
        )
        expected_disc_count = None
        old_disc_count = 0
        old_disc_avg = 0.0
        existing_disc_path = CHAPTER_DIR / f"discussion_{CHAPTER}.json"
        if REDO_DISCUSSION and existing_disc_path.is_file():
            try:
                existing_disc = json.loads(existing_disc_path.read_text(encoding="utf-8"))
                if isinstance(existing_disc, list) and existing_disc:
                    old_disc_count = len(existing_disc)
                    old_w = [podcast.count_words(s.get("text", "")) for s in existing_disc]
                    old_disc_avg = round(sum(old_w) / len(old_w), 1) if old_w else 0.0
                    if TIGHTEN_EXISTING_DISCUSSION:
                        expected_disc_count = old_disc_count
                        themes = podcast.load_insight_slide_themes(CHAPTER_DIR, CHAPTER)
                        disc_ctx += podcast.build_discussion_tighten_context(existing_disc, themes)
                        log(
                            f"[podcast:reflection] tightening {expected_disc_count} existing passages "
                            f"in-place (was avg {old_disc_avg}w HI -> target 90-130w HI)"
                        )
            except (json.JSONDecodeError, OSError):
                expected_disc_count = None

        discussion, qa2, ok2 = await run_podcast_phase(
            "reflection",
            agent3_prompt,
            reviewer_prompt,
            disc_ctx,
            expected_count=expected_disc_count,
        )
        _atomic_write_json(CHAPTER_DIR / f"discussion_{CHAPTER}.json", discussion)
        _atomic_write_text(CHAPTER_DIR / f"discussion_qa_{CHAPTER}.md", qa2 + "\n")

        script = (narration or []) + (discussion or [])
        _atomic_write_json(script_path, script)
        pruned_wavs = podcast.prune_stale_audio_chunks(CHAPTER_DIR, len(script)) if REDO_DISCUSSION else []

        n_words = [podcast.count_words(s.get("text", "")) for s in (narration or [])]
        d_words = [podcast.count_words(s.get("text", "")) for s in (discussion or [])]
        n_avg = round(sum(n_words) / len(n_words), 1) if n_words else 0
        d_avg = round(sum(d_words) / len(d_words), 1) if d_words else 0
        if REDO_DISCUSSION:
            next_tts = podcast.discussion_tts_command(
                MYTHOLOGY, CHAPTER, len(narration or []), len(script), two_host=True
            )
            STATS["redo_discussion"] = {
                "tighten_in_place": bool(expected_disc_count is not None),
                "old_count": old_disc_count,
                "new_count": len(discussion or []),
                "old_avg_words_hi": old_disc_avg,
                "new_avg_words_hi": d_avg,
                "pruned_wavs": pruned_wavs,
                "next_tts_command": next_tts,
            }
        log(
            f"[podcast] done: narration={len(narration)} segs (avg {n_avg}w HI), "
            f"discussion={len(discussion)} segs (avg {d_avg}w HI), total={len(script)}"
        )
        if not (ok1 and ok2):
            raise RuntimeError(
                f"Podcast stage did not reach APPROVED within budget "
                f"(narration={ok1}, reflection={ok2}); best-effort files written."
            )
        STATS["stages_completed"].append("podcast")


# ==============================================================================
# STAGE 2: BRIDGE (Deterministic) + AUTO CHAPTER_INFO (for Ch.7+)
# ==============================================================================
if "bridge" in STAGES:
    phase("Stage 2: Bridge (Deterministic)")
    rc = bridge.bridge(WORK_ROOT, CHAPTER)
    if rc != 0:
        raise RuntimeError(f"bridge_stage failed with rc={rc}")
    STATS["stages_completed"].append("bridge")

    info_path = CHAPTER_DIR / f"chapter_info_{CHAPTER}.json"
    if CHAPTER not in metadata.CHAPTER_INFO and not info_path.is_file():
        en_text = (CHAPTER_DIR / f"english_narration_{CHAPTER}.txt").read_text(encoding="utf-8")
        info_obj = await run_agent(
            H.build_chapter_info_prompt(CHAPTER, en_text),
            H.CHAPTER_INFO_SCHEMA,
            role="Chapter metadata copywriter",
            tier="fast",
        )
        _atomic_write_json(info_path, info_obj)
        log(f"[metadata] generated {info_path.name}: {info_obj.get('topic_en')}")


# ==============================================================================
# STAGE 3: COMIC (E -> P -> S -> LayerA+FaceCap -> V -> Parallel(F, H))
# ==============================================================================
if "comic" in STAGES:
    phase("Stage 3: Comic (Entities, Storyboard, Eval, Panels, Hindi)")
    eval_path = CHAPTER_DIR / f"comic_eval_{CHAPTER}.json"
    already_pass = False
    if eval_path.is_file() and not REDO_COMIC:
        try:
            already_pass = comic.is_live_pass(json.loads(eval_path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            already_pass = False

    if already_pass:
        log(f"[comic] {CHAPTER} already live PASS, skipping (set redo_comic=true to rebuild)")
        STATS["stages_skipped"].append("comic")
    else:
        en_path = CHAPTER_DIR / f"english_narration_{CHAPTER}.txt"
        if not en_path.is_file():
            raise RuntimeError(f"Missing {en_path.name} (run podcast + bridge first)")
        narration_text = en_path.read_text(encoding="utf-8")
        narration_lines = [ln for ln in narration_text.splitlines() if ln.strip()]
        corpus = WORK_ROOT.name

        repo, repo_path = comic.load_repo(WORK_ROOT)
        repo_snap = json.dumps(repo, sort_keys=True)
        new_entities: list[dict] = []

        resume = None if REDO_COMIC else comic._load_progress(CHAPTER_DIR, CHAPTER)
        adopted_slides, adopted_la = (
            comic._adopt_board(CHAPTER_DIR, CHAPTER, resume) if resume else (None, None)
        )
        board_eval_cached = bool(resume and resume.get("board_eval_passed"))

        slides: list[dict] = []
        sb_a: dict = {}
        judge: dict = {}

        if adopted_slides is not None and board_eval_cached:
            slides = adopted_slides
            sb_a = adopted_la
            judge = {"verdict": "PASS", "strengths": ["Adopted eval-passed board"], "weaknesses": []}
            log(f"[comic] resuming from eval-passed board ({len(slides)} slides; E/P/S/V skipped)")
        else:
            # --- Stage E: Entity Extraction (fast_model) ----------------------
            extractor_prompt = comic.load_prompt(PROMPTS_DIR, "entity_extractor.md")
            known_block = comic._known_entities_block(repo)
            ext_user = "ENGLISH NARRATION:\n" + narration_text
            if known_block:
                ext_user += (
                    "\n\nKNOWN ENTITIES (already designed - their prompts are locked "
                    "and will NOT be regenerated). Reuse exact canonical names when the "
                    "narration refers to any of them; only coin names for genuinely new "
                    "staged entities:\n" + known_block
                )
            extracted = None
            for ext_try in range(1, 4):
                try:
                    ext_res = await run_agent(
                        H.wrap_prompt(extractor_prompt, ext_user),
                        H.EXTRACTION_SCHEMA,
                        role=f"Entity extractor (try {ext_try})",
                        tier="fast",
                    )
                    if isinstance(ext_res, dict) and isinstance(ext_res.get("characters"), list) \
                            and isinstance(ext_res.get("scenes"), list):
                        extracted = ext_res
                        break
                except Exception as exc:
                    log(f"[comic:E] attempt {ext_try} error: {exc}")
            if extracted is None:
                raise RuntimeError("Stage E entity extraction failed after 3 attempts")
            _atomic_write_json(CHAPTER_DIR / f"comic_entities_{CHAPTER}.json", extracted)

            # --- Deterministic Dedup + Stage P: Parallel Entity Design --------
            index, taken = comic.repo_index(repo)
            pending: list[tuple[str, dict, str]] = []
            for section in ("characters", "scenes"):
                for item in extracted.get(section, []):
                    if not isinstance(item, dict) or not comic._nonempty_str(item.get("canonical_name")):
                        continue
                    name = item["canonical_name"].strip()
                    if comic.norm_key(name) in index:
                        continue
                    pending.append((section, item, name))

            log(
                f"[comic:E/P] extracted {len(extracted['characters'])} chars / "
                f"{len(extracted['scenes'])} scenes -> {len(pending)} new to design"
            )

            if pending:
                designer_prompt = comic.load_prompt(PROMPTS_DIR, "entity_designer.md")
                design_chunks = [
                    pending[i:i + DESIGN_BATCH]
                    for i in range(0, len(pending), DESIGN_BATCH)
                ]

                async def _design_chunk(chunk_idx: int):
                    chunk = design_chunks[chunk_idx]
                    payload = [
                        {
                            "entity_type": sec[:-1],
                            "canonical_name": name,
                            "chapter_role": item.get("description", ""),
                        }
                        for sec, item, name in chunk
                    ]
                    extra = (
                        "Return `{entities: [...]}` via `finish` in the exact input order. "
                        "Keep `image_prompt` full model-sheet detail, and keep `muse_prompt` "
                        "a concise 1-2 sentence visual anchor (complexion, hair/crown, key attire, "
                        "signature attribute) so it complements attached reference sheets. "
                        "HARD SHEET GATES: (1) Keep ALL non-warrior standing model-sheets (sages, "
                        "rishis, priests, counselors, ministers, scholars, youths, musicians) "
                        "completely empty-handed (omit staffs/dandas, kamandalus, scrolls, codices, "
                        "styluses, batons, ladles, tablets, vinas); stage props in panels instead. "
                        "(2) Omit tiny finger rings / signet rings on 1K full-body sheets (keep "
                        "fingers bare and unadorned) so paired hands never drift. "
                        "(3) Never write 'chin-mudra' (triggers literal chin-touching) or 'sandals' "
                        "(triggers modern V-strap thongs); default barefoot for sages/counselors "
                        "and put single-row arm bead cords in their own sentence separate from "
                        "multi-loop necklaces."
                    )
                    feedback = ""
                    for try_n in range(1, 4):
                        try:
                            res = await run_agent(
                                H.wrap_prompt(
                                    designer_prompt,
                                    "ENTITIES:\n" + json.dumps(payload, ensure_ascii=False) + feedback,
                                    extra_notes=extra,
                                ),
                                H.DESIGN_BATCH_SCHEMA,
                                role=f"Entity designer batch {chunk_idx + 1}/{len(design_chunks)} (try {try_n})",
                                tier="creator",
                            )
                            got, probs = H.validate_design_chunk(
                                res.get("entities") if isinstance(res, dict) else None,
                                chunk,
                            )
                            if got is not None:
                                return got
                            feedback = "\n\nFIX THESE ISSUES:\n- " + "\n- ".join(probs)
                        except Exception as exc:
                            log(f"[comic:P] batch {chunk_idx + 1} try {try_n} error: {exc}")
                    names = [n for _, _, n in chunk]
                    raise RuntimeError(f"Stage P entity design failed for batch {names}")

                batch_designs = await parallel(
                    list(range(len(design_chunks))),
                    _design_chunk,
                )
                for chunk, designs_map in zip(design_chunks, batch_designs):
                    for sec, item, name in chunk:
                        nk = comic.norm_key(name)
                        design = designs_map[nk]
                        repo[sec][nk] = {
                            "type": sec[:-1],
                            "canonical_name": name,
                            "aliases": item.get("aliases", []) or [],
                            "description": design.get("description") or item.get("description", ""),
                            "flow_ref": comic.flow_ref_for(name, taken),
                            "image_prompt": design["image_prompt"],
                            "muse_prompt": design["muse_prompt"],
                            "first_seen": CHAPTER,
                        }
                        index[nk] = (sec, nk)
                        new_entities.append(repo[sec][nk])

                repo_snap = comic._bank_repo(repo_path, repo_snap, repo, False, len(new_entities))
                STATS["new_entities_designed"] = len(new_entities)

            # --- Chapter-scoped entity list for Stage S -----------------------
            chap_chars, chap_scenes = H.chapter_entity_names(extracted, repo)
            if not chap_chars:
                chap_chars = [e.get("canonical_name", k) for k, e in repo.get("characters", {}).items()]
            if not chap_scenes:
                chap_scenes = [e.get("canonical_name", k) for k, e in repo.get("scenes", {}).items()]
            entity_list_str = (
                "CHARACTERS (use these exact canonical names only, plus Kavya on insight slides): "
                + ", ".join(chap_chars)
                + "\nSCENES (use these exact canonical names only): "
                + ", ".join(chap_scenes)
            )
            log(f"[comic:S] chapter-scoped entities: {len(chap_chars)} chars, {len(chap_scenes)} scenes")

            # --- Stage S (Storyboard) + LayerA/FaceCap + Stage V (Eval BEFORE F/H!) ---
            board_prompt = comic.load_prompt(PROMPTS_DIR, "storyboard.md")
            eval_prompt = comic.load_prompt(PROMPTS_DIR, "storyboard_eval.md")
            sb_context = entity_list_str + "\n\nENGLISH NARRATION:\n" + "\n".join(narration_lines)
            eval_feedback = ""
            eval_passed = False

            for ev_loop in range(1, MAX_EVAL_LOOPS + 1):
                sb_critique = eval_feedback
                sb_ok = False
                for sb_try in range(MAX_SB_RETRIES + 1):
                    sb_extra = (
                        f"Return `{{slides: [...]}}` via `finish`. "
                        f"STRICT FACE CAP: every slide MUST list at most {MAX_FACES} characters. "
                        f"Use ONLY canonical names from CHARACTERS / SCENES above (insight slides: "
                        f"characters=['Kavya'], location='', text_mode='', speaker=''). "
                        f"For scene slides omit `question` and `answer` (or set to ''). "
                        f"ALL scene slides MUST come before ALL insight slides."
                    )
                    sb_res = await run_agent(
                        H.wrap_prompt(board_prompt, sb_context + sb_critique, extra_notes=sb_extra),
                        H.STORYBOARD_SCHEMA,
                        role=f"Storyboard writer (loop {ev_loop}, try {sb_try + 1})",
                        tier="creator",
                    )
                    slides = H.normalize_storyboard_slides(
                        sb_res.get("slides") if isinstance(sb_res, dict) else None,
                        repo,
                    )
                    sb_a = H.check_storyboard_gates(
                        slides, chap_chars, chap_scenes, max_faces=MAX_FACES
                    )
                    if sb_a["verdict"] == "PASS":
                        sb_ok = True
                        break
                    log(
                        f"[comic:S] LayerA/FaceCap FAIL (loop {ev_loop} try {sb_try + 1}): "
                        f"{len(sb_a['issues'])} issues"
                    )
                    sb_critique = (
                        "\n\nLAYER-A / FACE-CAP FAILURES (fix EVERY item, keep full coverage):\n"
                        + json.dumps(sb_a["issues"], ensure_ascii=False)
                    )

                if not sb_ok:
                    eval_rec = comic._eval_record(
                        CHAPTER, corpus, "FAIL", repo, slides, sb_a,
                        {"verdict": "FAIL", "strengths": [], "weaknesses": ["Storyboard Layer A failed"]},
                        new_entities, dry_run=False,
                    )
                    eval_rec["model"] = f"antigravity:{CREATOR_MODEL}/{JUDGE_MODEL}/{FAST_MODEL}"
                    comic._write_outputs(CHAPTER_DIR, CHAPTER, None, slides, None, None, None, eval_rec)
                    comic._save_progress(CHAPTER_DIR, CHAPTER, True, eval="FAIL")
                    raise RuntimeError(f"Storyboard failed deterministic gates: {sb_a['issues'][:5]}")

                # Run Stage V BEFORE Stage F & Stage H!
                eval_user = (
                    entity_list_str
                    + "\n\nENGLISH NARRATION:\n"
                    + "\n".join(narration_lines)
                    + "\n\nSTORYBOARD:\n"
                    + json.dumps(slides, ensure_ascii=False)
                )
                judge = await run_agent(
                    H.wrap_prompt(eval_prompt, eval_user),
                    H.EVAL_SCHEMA,
                    role=f"Storyboard eval judge (loop {ev_loop})",
                    tier="judge",
                )
                log(
                    f"[comic:V] loop {ev_loop}: {len(slides)} slides -> "
                    f"verdict={judge.get('verdict')} weaknesses={judge.get('weaknesses', [])}"
                )
                if judge.get("verdict") == "PASS":
                    eval_passed = True
                    break
                eval_feedback = (
                    "\n\nPREVIOUS STORYBOARD FAILED EVAL. Address EVERY weakness below:\n"
                    + json.dumps(judge.get("weaknesses") or [], ensure_ascii=False)
                )

            if not eval_passed:
                eval_rec = comic._eval_record(
                    CHAPTER, corpus, "FAIL", repo, slides, sb_a, judge, new_entities, dry_run=False
                )
                eval_rec["model"] = f"antigravity:{CREATOR_MODEL}/{JUDGE_MODEL}/{FAST_MODEL}"
                comic._write_outputs(CHAPTER_DIR, CHAPTER, None, slides, None, None, None, eval_rec)
                comic._save_progress(CHAPTER_DIR, CHAPTER, True, eval="FAIL")
                raise RuntimeError(f"Storyboard eval FAIL after {MAX_EVAL_LOOPS} loops: {judge.get('weaknesses')}")

            # Persist eval-approved storyboard immediately and invalidate stale downstream
            _atomic_write_json(CHAPTER_DIR / f"comic_storyboard_{CHAPTER}.json", slides)
            comic._reset_downstream(CHAPTER_DIR, CHAPTER)
            comic._save_progress(
                CHAPTER_DIR, CHAPTER, True,
                board_slides=len(slides),
                layer_a=sb_a,
                board_eval_passed=True,
                flow_slides=0,
                hindi_slides=0,
                eval=None,
            )

        # --- Stage F (Panels + Prescan Auto-Heal) & Stage H (Hindi) IN PARALLEL ---
        have_flow, missing_flow = (
            ([], slides) if REDO_COMIC else comic._adopt_flow(CHAPTER_DIR, CHAPTER, slides)
        )
        flow_by_slide: dict[int, dict] = {r["slide"]: r for r in have_flow}

        hindi_ready = (
            None
            if (REDO_COMIC or not WITH_HINDI)
            else comic._adopt_hindi(CHAPTER_DIR, CHAPTER, slides)
        )
        hindi_part = (
            {}
            if (REDO_COMIC or not WITH_HINDI or hindi_ready is not None)
            else comic._adopt_hindi_partial(CHAPTER_DIR, CHAPTER, slides)
        )

        async def _run_stage_f() -> list[dict]:
            if not missing_flow:
                log(f"[comic:F] reusing {len(have_flow)} saved panel prompts")
                return sorted(have_flow, key=lambda r: r["slide"])
            panel_prompt = comic.load_prompt(PROMPTS_DIR, "panel_prompts.md")
            sheet_facts = H.load_sheet_facts(WORK_ROOT, repo)
            prelim_plan = comic._render_plan(slides, [], repo)
            chapter_refs = [
                str(r.get("flow_ref") or "").strip()
                for r in (prelim_plan.get("roster") or [])
                if isinstance(r, dict) and r.get("flow_ref")
            ]
            fact_audit = finalize_mod.audit_all_sheet_facts(WORK_ROOT, only_refs=chapter_refs)
            if fact_audit.get("mismatches"):
                for mw in fact_audit["mismatches"]:
                    log(f"[comic:F] SHEET-FACT PALETTE WARNING: {mw}")
                STATS["sheet_fact_warnings"] = fact_audit["mismatches"]
            f_chunks = [
                missing_flow[i:i + PANEL_BATCH]
                for i in range(0, len(missing_flow), PANEL_BATCH)
            ]
            log(f"[comic:F] generating {len(missing_flow)} panel prompts in {len(f_chunks)} parallel chunks")

            async def _panel_chunk(cidx: int):
                chunk = f_chunks[cidx]
                slim_chunk = [H.slim_slide_for_panels(s) for s in chunk]
                seen: list[str] = []
                for s in chunk:
                    for name in (s.get("characters") or []) + ([s.get("location")] if s.get("location") else []):
                        if name not in seen:
                            seen.append(name)
                ent_ctx = []
                for name in seen:
                    hit = comic._find_entity(repo, name)
                    if hit:
                        _, ent = hit
                        ref = str(ent.get("flow_ref") or "").strip()
                        cname = str(ent.get("canonical_name") or "").strip()
                        line = f"- {cname}: {ent.get('muse_prompt', '')}"
                        fact = sheet_facts.get(ref) or sheet_facts.get(comic.norm_key(cname))
                        if fact:
                            line += f" [LOCKED SHEET FACTS: {fact}]"
                        exile_ref = f"{ref}Exile"
                        if exile_ref in sheet_facts:
                            line += f" [EXILE SHEET ({exile_ref}) FACTS: {sheet_facts[exile_ref]}]"
                        seated_ref = f"{ref}Seated"
                        if seated_ref in sheet_facts:
                            line += f" [SEATED SHEET ({seated_ref}) FACTS: {sheet_facts[seated_ref]}]"
                        ent_ctx.append(line)

                base_user = (
                    "SLIDES:\n"
                    + json.dumps(slim_chunk, ensure_ascii=False)
                    + "\n\nENTITY IDENTITIES:\n"
                    + ("\n".join(ent_ctx) if ent_ctx else "(none)")
                )
                extra = (
                    "Return `{panels: [{slide, muse_prompt}, ...]}` via `finish`. "
                    "ADDITIONAL HARD GATES: "
                    "(1) Target 3-5 dense visual sentences (~900-1,300 characters) per `muse_prompt` - "
                    "front-load staging, action, camera framing, and light without redundant padding so "
                    "the image model honors every tail detail. "
                    "(2) Honor each `[LOCKED SHEET FACTS]` weapon hand and camera elevation: for aerial "
                    "city plates (`camera=aerial_city_plate`), stage ANY foreground characters, human-scale "
                    "props (baskets, jars, paddy, basins, instruments, scrolls), livestock, warhorses, "
                    "elephants, theatres, or civic gatherings (even when `characters` is empty) ON an "
                    "elevated close-foreground terrace (`From a wide, open elevated close-foreground "
                    "terrace..., bare paving to bottom border, single continuous waist-high rear balustrade`) "
                    "overlooking the skyline - never lead with `high aerial vantage overlooking a terrace` "
                    "and never place featured animals/props `below the terrace`. Frame unnamed foreground "
                    "people facing squarely away from camera (seated on mats/steps when playing instruments); "
                    "stage `characters: []` horses/elephants riderless (capped <= 6 per terrace row with "
                    "explicit relative height, open paving gap, high-contrast ink detail, and per-animal "
                    "facing). When caption calls for night/moon/storm over a daylight place sheet, "
                    "quadrant-anchor the sky motif explicitly (`High in the open upper-right twilight sky...`). "
                    "(3) Every physical prop (bow, weapon, vessel, staff, lamp, cloth) MUST name an "
                    "explicit physical support verb (held in hand, slung on back, resting flat on ground) "
                    "and NEVER use unsupported upright wording (`grounded upright`, `resting upright`, "
                    "`standing upright`). In peaceful terrace/balustrade scenes AND seated throne/court "
                    "scenes (no combat), never rest a hand on a sword pommel and omit sword/scabbard "
                    "wording completely (rest both empty hands on rail, on throne armrests, or in anjali). "
                    "(4) A seated or meditating sage carries NO staff at all (omit staff/danda completely); "
                    "never write `chin-mudra` (use `open palm-outward gesture` instead); "
                    "when on-slide text names a seating surface (kusha grass, reed mat) over a bare floor, "
                    "describe it visibly peeking out directly beneath the seated folds. "
                    "(5) Zero gore words (blood/slay/slaughter/corpse/severed), zero face-negation words "
                    "(faceless/featureless/blank face/no face), and zero negated headgear/quantity nouns "
                    "(`no crown`, `no mukuta`, `no second ...`); use positive hair-only wording "
                    "(`bare-headed with exposed <color> hair in a topknot`) and always include explicit "
                    "`dark-brown hair` with `golden-cord topknot`. "
                    f"(6) When a slide already lists >= {MAX_FACES} characters, omit background crowd nouns "
                    "(`citizens`, `townsfolk`, `crowd`) so no unscripted extra face appears. "
                    "(7) When on-slide text says an object or distraction is switched off or left elsewhere "
                    "(e.g. phone switched off elsewhere), OMIT that object and its pouch completely and "
                    "describe the bare space positively. For solo Kavya insight slides (1 staged face), "
                    "seat her in a single-seat chair/armchair at a compact table (never a wide/cushioned "
                    "bench, which can duplicate her), explicitly state her pleated saffron-gold scarf "
                    "draped over her left shoulder, constrain any open window view positively to "
                    "leafy courtyard treetops or clear sky (never open city skylines that spawn domes), "
                    "and keep all desk paper/notebook props strictly unlabelled (plain horizontal ink "
                    "strokes, never `plan sheet`, `checklist`, `numbered check points`, `chart`, or `diagram`). "
                    "(8) Keep the place lock to 1-2 tight sentences matching `[LOCKED SHEET FACTS]` "
                    "(do not re-enumerate 15 background props already in the attached place sheet); "
                    "bound any highlighted place-sheet feature strictly inside its architectural rim "
                    "beside the adjacent unchanged surface (e.g. blooming lotuses strictly inside the "
                    "carved stone pool rim beside dry stone courtyard paving, never `across the pool`); "
                    "stage interacting characters on ONE clear side of central obstacles (fire altar), "
                    "use explicit asymmetric left/right spatial slots around an open center in 3-4 "
                    "character symmetrical throne halls (all counselors angled inward toward the king, "
                    "omitting forehead `tilak`/`tripundra` marks on angled-inward or bowing figures so "
                    "they never turn square to camera); for a camera-facing seated figure (like a king on "
                    "a throne), match anatomical hands to viewer sides (recipient on viewer-right is on "
                    "the king's LEFT, so rest his empty right hand on the viewer-left armrest, turn his "
                    "gaze right, and gesture with his empty left hand toward viewer-right; mirror for "
                    "viewer-left); "
                    "keep BOTH hands physically on active stringed instruments (`vina`, never one-hand "
                    "hip hold + gesturing hand), use at most 2-3 centered blurred foreground listener "
                    "backs, and open twin scenes with an explicit positive count (`Exactly two twin brothers...`)."
                )
                feedback = ""
                for try_n in range(1, 4):
                    res = await run_agent(
                        H.wrap_prompt(panel_prompt, base_user + feedback, extra_notes=extra),
                        H.PANEL_BATCH_SCHEMA,
                        role=f"Panel prompt writer {cidx + 1}/{len(f_chunks)} (try {try_n})",
                        tier="creator",
                    )
                    got, probs = H.validate_panel_chunk(
                        res.get("panels") if isinstance(res, dict) else None,
                        chunk,
                        max_faces=MAX_FACES,
                        sheet_facts=sheet_facts,
                    )
                    if got is not None:
                        for s in chunk:
                            flow_by_slide[s["slide"]] = {
                                "slide": s["slide"],
                                "slide_label": s["slide_label"],
                                "muse_prompt": got[s["slide"]],
                            }
                        ordered_so_far = sorted(flow_by_slide.values(), key=lambda r: r["slide"])
                        _atomic_write_json(
                            CHAPTER_DIR / f"comic_muse_prompts_{CHAPTER}.json",
                            ordered_so_far,
                        )
                        return got
                    STATS["prescan_repairs"] += 1
                    log(f"[comic:F] chunk {cidx + 1} try {try_n} prescan/shape retry: {probs[:3]}")
                    feedback = (
                        "\n\nPRE-SCAN / VALIDATION FAILURES (rewrite failing prompts cleanly):\n- "
                        + "\n- ".join(probs)
                    )
                nos = [s["slide"] for s in chunk]
                raise RuntimeError(f"Stage F panel prompts failed for slides {nos}")

            await parallel(list(range(len(f_chunks))), _panel_chunk)
            return sorted(flow_by_slide.values(), key=lambda r: r["slide"])

        async def _run_stage_h() -> list[dict] | None:
            if not WITH_HINDI:
                return None
            if hindi_ready is not None:
                log("[comic:H] reusing saved Hindi storyboard")
                return hindi_ready
            need = comic._hindi_need(slides)
            done_hi: dict[int, dict] = {}
            want_keys = {item["slide"]: set(item["fields"]) for item in need}
            for num, fields in hindi_part.items():
                try:
                    num_i = int(num)
                except (TypeError, ValueError):
                    continue
                if num_i in want_keys and isinstance(fields, dict) \
                        and all(comic._nonempty_str(fields.get(k)) for k in want_keys[num_i]):
                    done_hi[num_i] = {k: fields[k] for k in want_keys[num_i]}
            todo = [item for item in need if item["slide"] not in done_hi]
            if todo:
                hi_prompt = comic.load_prompt(PROMPTS_DIR, "hindi_storyboard.md")
                h_chunks = [todo[i:i + HINDI_BATCH] for i in range(0, len(todo), HINDI_BATCH)]
                log(f"[comic:H] translating {len(todo)} slides to Hindi in {len(h_chunks)} parallel chunks")

                async def _hindi_chunk(hidx: int):
                    chunk = h_chunks[hidx]
                    extra = (
                        "Return `{translations: [{slide, on_slide_text, question?, answer?}, ...]}` "
                        "via `finish`. Include `question` and `answer` whenever present in the input "
                        "slide's `fields`. Write pure modern Hindi Devanagari with zero English words."
                    )
                    feedback = ""
                    for try_n in range(1, 4):
                        res = await run_agent(
                            H.wrap_prompt(
                                hi_prompt,
                                json.dumps(chunk, ensure_ascii=False) + feedback,
                                extra_notes=extra,
                            ),
                            H.HINDI_BATCH_SCHEMA,
                            role=f"Hindi storyboard translator {hidx + 1}/{len(h_chunks)} (try {try_n})",
                            tier="fast",
                        )
                        got, probs = H.validate_hindi_chunk(
                            res.get("translations") if isinstance(res, dict) else None,
                            chunk,
                        )
                        if got is not None:
                            done_hi.update(got)
                            partial_list = [
                                {"slide": it["slide"], "fields": done_hi[it["slide"]]}
                                for it in need
                                if it["slide"] in done_hi
                            ]
                            _atomic_write_json(
                                CHAPTER_DIR / f"comic_hindi_partial_{CHAPTER}.json",
                                partial_list,
                            )
                            return got
                        log(f"[comic:H] chunk {hidx + 1} try {try_n} retry: {probs[:3]}")
                        feedback = "\n\nFIX THESE TRANSLATION ISSUES:\n- " + "\n- ".join(probs)
                    nos = [it["slide"] for it in chunk]
                    raise RuntimeError(f"Stage H Hindi translation failed for slides {nos}")

                await parallel(list(range(len(h_chunks))), _hindi_chunk)

            merged = []
            for s in slides:
                c = dict(s)
                if s["slide"] in done_hi:
                    c.update(done_hi[s["slide"]])
                merged.append(c)
            _atomic_write_json(CHAPTER_DIR / f"comic_storyboard_hindi_{CHAPTER}.json", merged)
            try:
                (CHAPTER_DIR / f"comic_hindi_partial_{CHAPTER}.json").unlink()
            except OSError:
                pass
            return merged

        # --- Optional sheets-first pause BEFORE Stage F -----------------------
        missing_sheets = (
            H.missing_roster_sheets(WORK_ROOT, CHAPTER, slides, repo)
            if (SHEETS_FIRST and missing_flow)
            else []
        )
        if missing_sheets:
            hindi_slides = await _run_stage_h() if WITH_HINDI else None
            prelim_plan = comic._render_plan(slides, [], repo)
            H.auto_tag_sheet_variants(prelim_plan, repo, WORK_ROOT)
            _atomic_write_json(CHAPTER_DIR / f"comic_render_plan_{CHAPTER}.json", prelim_plan)
            comic._save_progress(
                CHAPTER_DIR, CHAPTER, True,
                board_slides=len(slides),
                layer_a=sb_a,
                board_eval_passed=True,
                flow_slides=0,
                hindi_slides=len(hindi_slides) if hindi_slides else 0,
                eval=None,
            )
            STATS["paused_for_sheets"] = missing_sheets
            log(
                f"[comic] sheets_first pause before Stage F: {len(missing_sheets)} unfinalized "
                f"roster sheets ({', '.join(missing_sheets)}). Render & finalize them with "
                f"`--facts-json`, then re-run this workflow to generate panel prompts with "
                f"100% locked sheet facts."
            )
            STAGES = [
                s for s in STAGES
                if s not in ("avmap", "metadata", "flow_video", "variation_plan")
            ]
        else:
            async def _dispatch_fh(tag: str):
                return await (_run_stage_f() if tag == "F" else _run_stage_h())

            fh_tasks = ["F", "H"] if WITH_HINDI else ["F"]
            fh_results = await parallel(fh_tasks, _dispatch_fh)
            flow_records = fh_results[0]
            hindi_slides = fh_results[1] if WITH_HINDI else None

            # Write canonical comic artifacts + render plan + live PASS eval
            _atomic_write_json(CHAPTER_DIR / f"comic_muse_prompts_{CHAPTER}.json", flow_records)
            render_plan = comic._render_plan(slides, flow_records, repo)
            tag_stats = H.auto_tag_sheet_variants(render_plan, repo, WORK_ROOT)
            if tag_stats["tagged_slots"] or tag_stats["variants_added_to_roster"]:
                log(
                    f"[comic:render_plan] auto-tagged {tag_stats['tagged_slots']} variant slots; "
                    f"added variants={tag_stats['variants_added_to_roster']}"
                )
            _atomic_write_json(CHAPTER_DIR / f"comic_render_plan_{CHAPTER}.json", render_plan)

            eval_rec = comic._eval_record(
                CHAPTER, corpus, "PASS", repo, slides, sb_a, judge, new_entities, dry_run=False
            )
            eval_rec["model"] = f"antigravity:{CREATOR_MODEL}/{JUDGE_MODEL}/{FAST_MODEL}"
            _atomic_write_json(eval_path, eval_rec)
            comic._save_progress(
                CHAPTER_DIR, CHAPTER, True,
                board_slides=len(slides),
                layer_a=sb_a,
                board_eval_passed=True,
                flow_slides=len(flow_records),
                hindi_slides=len(hindi_slides) if hindi_slides else 0,
                eval="PASS",
            )
            log(
                f"[comic] PASS: {len(slides)} slides, {len(flow_records)} panel prompts, "
                f"hindi={'yes' if hindi_slides else 'no'}, +{len(new_entities)} new entities, "
                f"roster={len(render_plan['roster'])}"
            )
            STATS["stages_completed"].append("comic")


# ==============================================================================
# STAGE 4: AV-MAP (Deterministic positional, or fast-tier semantic)
# ==============================================================================
if "avmap" in STAGES:
    phase("Stage 4: AV Mapping")
    _av_existing_p = CHAPTER_DIR / f"av_mapping_{CHAPTER}.json"
    _sc_p_av = CHAPTER_DIR / f"script_{CHAPTER}.json"
    _use_enrich_only = False
    if REDO_DISCUSSION and _av_existing_p.is_file() and _sc_p_av.is_file():
        try:
            _old_av = json.loads(_av_existing_p.read_text(encoding="utf-8"))
            _cur_sc = json.loads(_sc_p_av.read_text(encoding="utf-8"))
            if isinstance(_old_av, dict) and len(_old_av.get("chunks") or []) == len(_cur_sc):
                _use_enrich_only = True
        except (json.JSONDecodeError, OSError):
            _use_enrich_only = False
    if _use_enrich_only:
        rc = avmap.av_map(WORK_ROOT, CHAPTER, enrich_only=True, prompts_dir=PROMPTS_DIR)
        if rc != 0:
            raise RuntimeError(f"av_map_stage --enrich-only failed with rc={rc}")
        log("[avmap] preserved existing slide assignments via enrich_only (redo_discussion)")
    elif not SEMANTIC_AVMAP:
        rc = avmap.av_map(WORK_ROOT, CHAPTER, semantic=False, prompts_dir=PROMPTS_DIR)
        if rc != 0:
            raise RuntimeError(f"av_map_stage failed with rc={rc}")
    else:
        script, board, narr_count = avmap.load_inputs(CHAPTER_DIR, CHAPTER)
        if not script or not board:
            raise RuntimeError("av-map semantic: missing script or comic_storyboard JSON")
        narr_idx, disc_idx = avmap.split_script(script, narr_count)
        kinds = ["narration"] * len(script)
        for i in disc_idx:
            kinds[i] = "discussion"
        slide_nums = [s["slide"] for s in board]
        slide_kinds = {
            s["slide"]: ("insight" if s.get("type") == "insight" else "scene")
            for s in board
        }
        payload = avmap.judge_payload(script, board, narr_idx, disc_idx)
        av_prompt = avmap.load_judge_prompt(PROMPTS_DIR)
        raw_map = None
        for try_n in range(1, 4):
            res = await run_agent(
                H.wrap_prompt(
                    av_prompt,
                    "SCRIPT SEGMENTS + SLIDES (JSON):\n" + json.dumps(payload, ensure_ascii=False),
                    extra_notes="Return `{mapping: [{script_index, slides}, ...]}` via `finish`.",
                ),
                H.AV_SEMANTIC_SCHEMA,
                role=f"AV semantic mapper (try {try_n})",
                tier="fast",
            )
            cand = res.get("mapping") if isinstance(res, dict) else None
            if avmap.mapping_usable(cand, len(script), slide_nums):
                raw_map = cand
                break
        if raw_map is None:
            log("[avmap] semantic mapper unusable; falling back to positional rule")
            chunks, err = avmap.build_mapping(script, board, narr_count)
            if chunks is None:
                raise RuntimeError(f"av-map fallback failed: {err}")
            strategy = avmap.STRATEGY + "; antigravity semantic fallback"
        else:
            problems = avmap.validate_mapping(raw_map, len(script), slide_nums)
            chunks = avmap.repair_mapping(raw_map, kinds, slide_nums, slide_kinds)
            chunks.sort(key=lambda c: c["script_index"])
            for n, c in enumerate(chunks, 1):
                c["chunk"] = n
            note = "clean" if not problems else f"repaired {len(problems)}"
            strategy = f"antigravity-semantic-v1 ({note})"
        for c in chunks:
            found, missing = avmap.resolve_images(CHAPTER_DIR, c["slides"])
            c["images"] = found
            c["images_missing"] = missing
        prompts_map, prompt_source = avmap.load_slide_prompts(CHAPTER_DIR, CHAPTER)
        timing = avmap.enrich_chunks(
            chunks, board, prompts_map, avmap.probe_audio_durations(CHAPTER_DIR, len(chunks))
        )
        out = {
            "chapter": CHAPTER,
            "strategy": strategy,
            "script_segments": len(script),
            "slides": len(board),
            "prompts_source": prompt_source,
            **timing,
            "chunks": chunks,
        }
        _atomic_write_json(CHAPTER_DIR / f"av_mapping_{CHAPTER}.json", out)
        log(f"[avmap] semantic map written: {len(chunks)} chunks ({strategy})")
    STATS["stages_completed"].append("avmap")


# ==============================================================================
# STAGE 5: METADATA (Deterministic YouTube + YouTube Shorts + Spotify copy)
# ==============================================================================
if "metadata" in STAGES:
    phase("Stage 5: Upload Metadata (Deterministic)")
    rc, meta_path = metadata.write_metadata(WORK_ROOT, CHAPTER)
    if rc != 0:
        log(f"[metadata] warning: limits check flagged in {meta_path.name} (file kept)")
    try:
        _meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
        STATS["youtube_shorts_per_lang"] = int(
            ((_meta_obj.get("youtube") or {}).get("shorts") or {}).get("count_per_lang") or 0
        )
    except (json.JSONDecodeError, OSError):
        pass
    STATS["stages_completed"].append("metadata")


# ==============================================================================
# STAGE 6 (Optional): FLOW VIDEO DIRECTOR (Sequential batches for continuity)
# ==============================================================================
if "flow_video" in STAGES:
    phase("Stage 6: Google Flow Video Director")
    av_path = CHAPTER_DIR / f"av_mapping_{CHAPTER}.json"
    sc_path = CHAPTER_DIR / f"script_{CHAPTER}.json"
    bd_path = CHAPTER_DIR / f"comic_storyboard_{CHAPTER}.json"
    if not (av_path.is_file() and sc_path.is_file()):
        raise RuntimeError("flow_video requires av_mapping and script JSONs")
    av_data = json.loads(av_path.read_text(encoding="utf-8"))
    script_data = json.loads(sc_path.read_text(encoding="utf-8"))
    board_data = json.loads(bd_path.read_text(encoding="utf-8")) if bd_path.is_file() else []
    all_metas = flowvid.prepare_segment_metadata(av_data, script_data, board_data)
    wanted = set(flowvid.parse_segment_filter(FLOW_SEGMENTS, len(all_metas)))
    selected_metas = [m for m in all_metas if m["chunk"] in wanted]
    dir_prompt = comic.load_prompt(PROMPTS_DIR, "flow_video_director.md")

    directed_segments: list[dict] = []
    prev_tail: dict | None = None
    batches = [
        selected_metas[i:i + FLOW_BATCH]
        for i in range(0, len(selected_metas), FLOW_BATCH)
    ]
    for bidx, batch in enumerate(batches, 1):
        payload = {
            "previous_segment_last_clip": (
                {
                    "slide": prev_tail.get("slide"),
                    "image": prev_tail.get("image"),
                    "view": prev_tail.get("view"),
                    "camera_motion": prev_tail.get("camera_motion"),
                }
                if prev_tail
                else None
            ),
            "segments": [
                {
                    "chunk": m["chunk"],
                    "kind": m["kind"],
                    "emotion": m["emotion"],
                    "duration_s": m["duration_s"],
                    "clip_count": m["clip_count"],
                    "text_en": m["text_en"],
                    "suggested_narration_splits_en": m["en_parts"],
                    "panels": m["panels"],
                }
                for m in batch
            ],
        }
        raw_segs = None
        for try_n in range(1, 3):
            try:
                res = await run_agent(
                    H.wrap_prompt(
                        dir_prompt,
                        "SEGMENTS TO DIRECT (JSON):\n" + json.dumps(payload, ensure_ascii=False),
                        extra_notes="Return `{segments: [{chunk, clips: [...]}, ...]}` via `finish`.",
                    ),
                    H.FLOW_VIDEO_BATCH_SCHEMA,
                    role=f"Flow video director batch {bidx}/{len(batches)} (try {try_n})",
                    tier="fast",
                )
                if isinstance(res, dict) and isinstance(res.get("segments"), list):
                    raw_segs = res["segments"]
                    break
            except Exception as exc:
                log(f"[flow_video] batch {bidx} try {try_n} error: {exc}")
        by_chunk = {
            s.get("chunk"): s
            for s in (raw_segs or [])
            if isinstance(s, dict) and s.get("chunk") is not None
        }
        for m in batch:
            seg_out, _ = flowvid.validate_and_repair_segment(by_chunk.get(m["chunk"]), m)
            directed_segments.append(seg_out)
            if seg_out.get("clips"):
                prev_tail = seg_out["clips"][-1]

    total_clips = flowvid.stamp_chapter_timeline(directed_segments)
    plan = {
        "chapter": CHAPTER,
        "strategy": f"antigravity-flow-director-v1 ({FAST_MODEL})",
        "lang_timing_source": "en",
        "clip_target_s": flowvid.DEFAULT_CLIP_S,
        "total_chapter_segments": len(all_metas),
        "directed_segments_count": len(directed_segments),
        "total_clips": total_clips,
        "segments": directed_segments,
    }
    _atomic_write_json(CHAPTER_DIR / f"flow_video_plan_{CHAPTER}.json", plan)
    _atomic_write_text(CHAPTER_DIR / f"flow_video_prompts_{CHAPTER}.md", flowvid.render_markdown(plan))
    _atomic_write_text(CHAPTER_DIR / f"flow_video_sheet_{CHAPTER}.html", flowvid.render_html(plan))
    log(f"[flow_video] wrote {len(directed_segments)} segments -> {total_clips} clips")
    STATS["stages_completed"].append("flow_video")


# ==============================================================================
# STAGE 7 (Post-Audio): AUDIO-CONTEXTUAL VARIATION DIRECTOR + TIMED CUE SHEET
# ==============================================================================
if "variation_plan" in STAGES:
    phase("Stage 7: Audio-Contextual Variation Director")
    av_path = CHAPTER_DIR / f"av_mapping_{CHAPTER}.json"
    sc_path = CHAPTER_DIR / f"script_{CHAPTER}.json"
    if not (av_path.is_file() and sc_path.is_file()):
        raise RuntimeError("variation_plan requires av_mapping and script JSONs")
    av_data = json.loads(av_path.read_text(encoding="utf-8"))
    script_data = json.loads(sc_path.read_text(encoding="utf-8"))
    slide_meta_map = varplan.load_slide_metadata(CHAPTER_DIR, CHAPTER)
    groups, audio_info = varplan.build_planning_groups(
        av_data,
        script_data,
        slide_meta_map,
        CHAPTER_DIR,
        adaptive_grids=VARIATION_ADAPTIVE_GRIDS,
        max_grids=VARIATION_MAX_GRIDS,
        require_audio=VARIATION_REQUIRE_AUDIO,
    )
    dir_prompt = comic.load_prompt(PROMPTS_DIR, "variation_director.md")
    batches = [
        groups[i:i + VARIATION_BATCH]
        for i in range(0, len(groups), VARIATION_BATCH)
    ]

    async def _direct_variation_batch(batch_pair):
        bidx, batch_groups = batch_pair
        payload = varplan.group_agent_payload(batch_groups)
        fb_note = (
            " For any discussion chunk >= 30s, intercut 1-2 already-rendered narration slides "
            "from `flashback_candidates` (`is_flashback: true`, 5-8s each) during the exact "
            "spoken sentences referencing those earlier events, opening and closing on Kavya's "
            "assigned insight slide."
            if payload.get("flashback_candidates")
            else ""
        )
        raw_groups = None
        for try_n in range(1, 3):
            try:
                res = await run_agent(
                    H.wrap_prompt(
                        dir_prompt,
                        "PLANNING GROUPS TO DIRECT (JSON):\n"
                        + json.dumps(payload, ensure_ascii=False),
                        extra_notes=(
                            "Return `{groups: [{group_id, slides: [...], chunks: [...]}, ...]}` "
                            "via `finish`. Preserve every group_id, slide number, and chunk number."
                            + fb_note
                        ),
                    ),
                    H.VARIATION_PLAN_BATCH_SCHEMA,
                    role=f"Variation director batch {bidx}/{len(batches)} (try {try_n})",
                    tier=VARIATION_TIER,
                )
                if isinstance(res, dict) and isinstance(res.get("groups"), list):
                    raw_groups = res["groups"]
                    break
            except Exception as exc:
                log(f"[variation_plan] batch {bidx} try {try_n} error: {exc}")
        by_gid = {
            g.get("group_id"): g
            for g in (raw_groups or [])
            if isinstance(g, dict) and g.get("group_id") is not None
        }
        out_pairs = []
        for gm in batch_groups:
            repaired, warns = varplan.validate_and_repair_group(
                by_gid.get(gm["group_id"]),
                gm,
                min_shot_s=VARIATION_MIN_SHOT_S,
                snap_pauses=VARIATION_SNAP_PAUSES,
            )
            out_pairs.append((repaired, warns))
        return out_pairs

    batch_results = await parallel(
        list(enumerate(batches, 1)), _direct_variation_batch
    )
    directed_groups: list[dict] = []
    all_var_warnings: list[str] = []
    for pair_list in batch_results:
        for grp_out, g_warns in pair_list:
            directed_groups.append(grp_out)
            all_var_warnings.extend(g_warns)

    tier_model = (
        CREATOR_MODEL if VARIATION_TIER == "creator"
        else JUDGE_MODEL if VARIATION_TIER == "judge"
        else FAST_MODEL
    )
    vplan = varplan.assemble_chapter_plan(
        CHAPTER,
        f"antigravity-variation-director-v1 ({VARIATION_TIER}:{tier_model})",
        directed_groups,
        audio_info,
        warnings=all_var_warnings,
    )
    vp_json, vp_md = varplan.write_variation_plan(CHAPTER_DIR, CHAPTER, vplan)
    srt_res = varplan.export_chapter_subtitles(CHAPTER_DIR, CHAPTER)
    try:
        metadata.write_metadata(WORK_ROOT, CHAPTER)
    except SystemExit:
        pass
    STATS["variation_plan"] = {
        "json": vp_json.name,
        "markdown": vp_md.name,
        **vplan["summary"],
        "en_wavs_probed": audio_info["en_wavs_probed"],
        "hi_wavs_probed": audio_info["hi_wavs_probed"],
        "subtitles": srt_res,
    }
    srt_note = ", ".join(
        f"{lg}={v.get('cues', 0)} cues"
        for lg, v in srt_res.items()
        if int(v.get("cues") or 0) > 0
    )
    log(
        f"[variation_plan] wrote {vp_json.name} + {vp_md.name}: "
        f"{vplan['summary']['slides_planned']} slides, {vplan['summary']['total_grids']} grids "
        f"({vplan['summary']['total_variation_slots']} slots), {vplan['summary']['total_cues']} timed cues "
        f"(flashbacks={vplan['summary'].get('flashback_cues', 0)}), "
        f"srt=[{srt_note or 'none'}], warnings={vplan['summary']['warnings_count']}"
    )
    STATS["stages_completed"].append("variation_plan")


# ==============================================================================
# SUMMARY
# ==============================================================================
produced = sorted(p.name for p in CHAPTER_DIR.iterdir() if p.is_file())
STATS["files_count"] = len(produced)
STATS["files"] = produced
STATS["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

log(
    f"WORKFLOW COMPLETE: {CHAPTER} | completed={STATS['stages_completed']} | "
    f"skipped={STATS['stages_skipped']} | calls(creator={STATS['agent_calls_creator']}, "
    f"judge={STATS['agent_calls_judge']}, fast={STATS['agent_calls_fast']}) | "
    f"new_entities={STATS['new_entities_designed']} | "
    f"prescan_repairs={STATS['prescan_repairs']} | files={len(produced)}"
)
print(json.dumps(STATS, ensure_ascii=False, indent=2))
