---
name: mythology-chapter
description: >-
  Generate all MythologyMuse text artifacts for one chapter (podcast narration &
  reflection, bridge, comic entities/storyboard/eval/panel-prompts/Hindi
  storyboard, AV-map, upload metadata, and optional Google Flow video prompts)
  using Antigravity's `run_workflow` quota instead of Meta Muse API keys.
  Activate when the user asks to run, generate, redo, or shadow-test a chapter
  or specific text stages.
---

# MythologyMuse Chapter Workflow (Antigravity Quota)

Execute chapter text artifact generation via `run_workflow` using
[agy_chapter_workflow.py](file:///Users/neerav/Documents/Projects/MythologyMuse/tools/agy_chapter_workflow.py).
This spends **\$0 on `MUSE_API_KEY`** and keeps the parent conversation clean.

## Context Hygiene & Spend Boundary (Hard Rules)

1. **NEVER read chapter narratives, `script_*.json`, `comic_storyboard_*.json`, or `entity_repository.json` into the parent chat.**
2. All file reads, prompt loading, deterministic validation, and JSON writing happen inside `tools/agy_chapter_workflow.py`.
3. **Strict Folder Isolation (No Legacy Entity Sync):** Never copy or sync `entities/entity_repository.json`, `outputs/sheet_verdicts.json`, or `studio_images/` from a legacy mythology folder (e.g., `mythologies/ramayana_dutt`) into a new or benchmark folder (e.g., `mythologies/ramayana_dutt_agy_bench` or `output_root`). Every new mythology folder starts with an empty `entity_repository.json`, creates all characters and scenes fresh inside that folder, and reuses only entities and finalized sheets created within that same folder.
4. **Paid Spend Boundary:** This skill generates **Stage 1 text artifacts (`$0` on paid API keys) only**. Always stop after `agy_chapter_workflow.py` finishes and print the next explicit CLI commands for audio, image batch, and video. Never run `generate_audio_gemini.py`, `gemini_image_batch.py --live`, `studio_loop.py --live`, or `build_video.py` unless the user explicitly names `audio`, `images`/`panels`, or `video` in their request (if the user asks for an `"end to end workflow"` without explicitly naming paid media stages, pause after Stage 1 and ask for confirmation before spending TTS or image batch quota).
5. Only if the user gives an ambiguous chapter reference (e.g., "chapter 7" without a book name), check the canonical ID with:
   `python3 tools/muse_client.py --list | grep -i "Chapter_7"` (single targeted lookup).

## Execution Steps

1. Map the user's request to `Args` for `run_workflow`:
   - `chapter` (required): canonical ID like `Book_1_Bala_Kanda_Chapter_7`.
   - `mythology` (optional, default `"mythologies/ramayana_dutt"`).
   - `stages` (optional, default `"all"` = `podcast,bridge,comic,avmap,metadata`; or comma-separated subset like `"comic,avmap,metadata"`, `"flow_video"`, or post-audio `"variation_plan"`).
   - `with_hindi` (optional, default `true` - Stage H Hindi storyboard runs by default).
   - `semantic_avmap` (optional, default `false` - set `true` to pair script segments to slides by meaning on `flash`).
   - `with_flow_video` (optional, default `false` - set `true` to also generate Google Flow Veo clip prompts).
   - `flow_segments` (optional, e.g. `"1-3"` when `with_flow_video: true`).
   - `with_variation_plan` (optional, default `false` - post-audio stage; or pass `stages: "variation_plan"` once `audio_en/`/`audio_hi/` WAVs exist to generate `variation_plan_<chapter>.json` + `.md` with audio-contextual 2x2 variation prompts and exact FFmpeg `start_s`/`end_s` cue timings).
   - `variation_tier` (optional, default `"creator"` - model tier for `variation_plan`; set `"fast"` for Flash).
   - `variation_adaptive_grids` (optional boolean, default `true` - 1 grid for short <=22s slides, 2 grids for longer slides).
   - `redo_podcast` / `redo_comic` (optional booleans, default `false`; resume skips completed live stages automatically).
   - `redo_discussion` (optional boolean, default `false` - keeps existing `narration_<ch>.json`, narration audio, and comic slides locked, regenerates ONLY `discussion_<ch>.json` + `script_<ch>.json`, refreshes `bridge`, preserves `av_mapping` via `enrich_only` when chunk count matches, and prints the exact `--chunks <disc_range> --two-host` TTS command).
   - `tighten_existing_discussion` (optional boolean, default `true` with `redo_discussion: true` - tightens existing `N` reflections in-place to 90-130 Hindi words + optional mid-passage `?` handoffs, preserving 1:1 count and theme alignment with finalized insight slides; set `false` for fresh reflection themes/count).
   - `sheets_first` (optional boolean, default `false`; set `true` on chapters that introduce new entities to pause cleanly right before Stage F once Stage V/H pass and preliminary `comic_render_plan` is written. Render & finalize the missing sheets with `--facts-json`, then re-run the workflow so Stage F generates panel prompts with 100% locked sheet facts).
   - `max_faces` (optional integer, default `5`; pass `4` when targeting Gemini 3.1 Flash Image).
   - `creator_model` (optional, default `"inherit"` - run chat UI at **High** thinking; used for narration, reflection, entity design, storyboard, panel prompts).
   - `judge_model` (optional, default `"pro"` - used for narration QA, reflection QA, and storyboard eval so judges stay strict).
   - `fast_model` (optional, default `"flash"` - used for entity extractor, Stage H Hindi storyboard, chapter metadata copy, semantic AV-map, Flow video director).
   - `decision_narration_qa` (optional boolean, default `true` - runs `gemini-decision-2` via `tools/gemini_decision.py` writing `narration_decision_qa_<ch>.json`, `~$0.0005-$0.001/ch`; skips cleanly if no Gemini key is set; pass `decision_strict_review: true` to also retry on `review`).
   - `decision_narration_first` (optional boolean, default `true` when `decision_narration_qa` is enabled - runs `gemini-decision-2` FIRST as a fast-pass gate after deterministic `validate_segments`; clean high-confidence passes skip `judge_model` (`pro`) completely, while `review`/`flag`/borderline drafts escalate to `pro` (`reviewer.md`) with focus hints so the creator receives exact segment-level weaknesses; set `false` to always run `pro` first).
   - `output_root` (optional absolute path - enables shadow mode so real `mythologies/` files and `entity_repository.json` stay untouched during A/B tests; initializes a fresh empty `entity_repository.json` without copying legacy entities).

2. Call `run_workflow`:
   ```python
   run_workflow(
       ScriptPath="/Users/neerav/Documents/Projects/MythologyMuse/tools/agy_chapter_workflow.py",
       Args={
           "chapter": "<canonical_chapter_id>",
           # include only non-default overrides requested by the user
       },
       Description="Generate MythologyMuse <chapter> text artifacts via Antigravity",
   )
   ```

3. Stop calling tools and wait for the workflow completion notification.

4. On completion, report concisely from the workflow's printed JSON summary:
   - Completed / skipped stages and file count.
   - Creator, judge, and fast agent call counts, new entities added, and any inline prescan repairs.
   - Next explicit commands (audio TTS via `tools/generate_audio_gemini.py` — pass `--two-host` or `--discussion-voice Puck` for 4-turn two-host discussion banter, all-batch 50%-off hero art loop via `tools/pretrim.py` + `tools/gemini_image_batch.py` on `gemini-nano-banana-3` + `comic-art-critique`, mandatory Hero-First Decision safety gate via `tools/gemini_image_batch.py qa-heroes --chapter <id> --live` BEFORE generating variations, then post-audio `variation_plan` stage via `agy_chapter_workflow.py` (`stages: "variation_plan"`) with `$0` discussion flashback callbacks + pause-snapped `.srt` captions -> `variation-video` contextual `2K` `2x2` grids + context-aware Decision triage + Option A Flash filter + timed EN/HI chapter video + vertical 9:16 discussion YouTube Shorts (`shorts/short_<ch>_disc_NN_<lang>.mp4` + `.srt`) + YouTube chapters and Shorts upload copy (`upload_copy_shorts_<ch>.txt`) via `tools/build_video.py`).
