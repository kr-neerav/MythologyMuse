# MythologyMuse Runbook

Text pipeline only — no audio, no image rendering. One chapter per command;
there is deliberately NO corpus-wide batch mode in v1.

## Setup (once)

```bash
cp .env.example .env   # then set MUSE_API_KEY (never commit .env)
pip install -r requirements.txt   # stdlib only today; pyyaml reserved
```

Model: Muse Spark 1.3 (contributor), thinking `xhigh` — all env-driven
(`MUSE_MODEL`, `MUSE_THINKING_BUDGET`). Creators run at the env default;
QA judges (podcast reviewer, comic eval) run one tier down at `high`.
`MUSE_MAX_RETRIES` (default 3) bounds transient-error retries per call.
Dry runs need no key and make no network calls.

Continuity is automatic: each chapter carries a rolling brief built from
the previous chapter's approved narration (first two segments, ~500 chars).
Disable per-run with `podcast_stage.py --no-auto-recap`, override with
`--prev-recap "<text>"`. The podcast summary prints an advisory length
audit (`audit-narration` / `audit-discussion`: avg words/segment vs the
~90/~180 budgets plus outlier flags) — report only, nothing truncates.

Self-test (no key, no network — run after any tools/prompts change):

```bash
python3 tools/selftest.py
```

## Run one chapter via Antigravity (recommended, \$0 Meta text API spend)

Use the workspace skill `.agents/skills/mythology-chapter/SKILL.md` in Antigravity chat (e.g., *"Run chapter Book_1_Bala_Kanda_Chapter_7"*). It invokes `tools/agy_chapter_workflow.py` via `run_workflow`:

- **3-tier model routing**: `creator_model` (`inherit`, run chat at **High** thinking) for narration, reflection, entity design, storyboard, and panel prompts (~900-1,300 char target); `judge_model` (`pro`) for narration QA, reflection QA, and storyboard eval; `fast_model` (`flash`) for entity extraction, Stage H Hindi storyboard, Ch.7+ metadata copy (`chapter_info_<ch>.json`), optional `--semantic` AV-map, and optional Flow video director.
- **Built-in upgrades**: Stage 1 narration runs a Decision-first `gemini-decision-2` gate (`decision_narration_qa` + `decision_narration_first`, both default `true`, `~$0.0005-$0.001/ch`, writing `narration_decision_qa_<ch>.json`): clean high-confidence drafts fast-pass and skip `pro` (`reviewer.md`), while `review`/`flag`/borderline drafts escalate to `pro` with focus hints so the writer gets exact segment-level weaknesses; Stage V eval runs *before* Stage F/H; Stage S receives only this chapter's Stage E entities; Stage P enforces `$0` sheet guards (empty-handed non-warriors, no micro finger rings, no `chin-mudra`/`sandals` traps); Stage F enforces inline face-cap (`max_faces`, default 5, pass 4 for Gemini Image) and `prescan_prompt` auto-heal (gore, face-negation, seated-throne sword, solo wide bench, aerial plate, >1600 char bloat); optional `sheets_first: true` pauses before Stage F when new entities need sheets so Stage F inherits 100% locked `--facts-json` sheet facts; Stage F and Stage H run in parallel with per-chunk resume; `output_root` shadow mode for zero-risk A/B tests.
- **Compatibility**: emits the exact same artifact schemas as `tools/run_chapter.py` so `studio/`, `generate_audio_gemini.py`, `build_video.py`, and `comic-art-critique` work unchanged.

## Run one chapter via Meta API CLI (legacy; dry-run first, always)

```bash
python3 tools/run_chapter.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
```

Stages, in order: `podcast_stage.py` (Agents 1→reviewer→3→reviewer) →
`bridge_stage.py` (deterministic) → `comic_stage.py` (E/P/S/F/V/H) →
`av_map_stage.py` (deterministic script→slide map for the video builder) →
`metadata_stage.py` (deterministic YouTube + Spotify copy).
Re-run any stage alone:

```bash
python3 tools/podcast_stage.py --chapter <id> --dry-run [--dry-run-reject-first] [--no-auto-recap]
python3 tools/bridge_stage.py   --chapter <id>
python3 tools/comic_stage.py    --chapter <id> --dry-run [--redo-comic]
python3 tools/av_map_stage.py   --chapter <id> [--semantic] [--enrich-only]
python3 tools/metadata_stage.py --chapter <id>
```

Live (spends API calls — one chapter to start):

```bash
python3 tools/run_chapter.py --chapter Book_1_Bala_Kanda_Chapter_1
```

Resume: finished podcast (`script_*.json` present) and live-PASSed comic
(`comic_eval_*.json` verdict PASS from a live run — dry-run fixture PASSes
never count) are skipped automatically; force with
`--redo-podcast` / `--redo-comic`. Comic also resumes *per stage*: a
live-stamped `comic_progress_<ch>.json` records which of board / flow packs /
Hindi board are done, and a rerun adopts finished stages (E/S skipped when
the board is saved, F/H pick up from saved packs / partial translations),
running only what is pending. A fresh board drops stale downstream files.
A judge call that comes back empty is retried on its own and, if all
attempts miss, stops the run without rebuilding — only an explicit
verdict FAIL retries the pipeline, since only that means the board itself
is bad.
Exit codes on every stage:
`0` done/PASS · `1` QA/eval budget exhausted (best-effort files kept) ·
`2` bad invocation · (bridge only) `3` broad `text_en` parity gap.

## Output catalog (`mythologies/<name>/outputs/<chapter>/`)

| File | Stage | Contents |
|---|---|---|
| `narration_<ch>.json` / `narration_qa_<ch>.md` | podcast | Kavya story segments / reviewer verdict (Rubric A) |
| `narration_decision_qa_<ch>.json` | podcast / decision QA | `gemini-decision-2` faithfulness check vs original chapter text (`core_meaning_confirmed`, `core_meaning_prob`, defect probs) |
| `discussion_<ch>.json` / `discussion_qa_<ch>.md` | podcast | Q→A→takeaway reflection / reviewer verdict (Rubric B) |
| `script_<ch>.json` | podcast | narration + discussion combined |
| `english_narration_<ch>.txt` / `hindi_narration_<ch>.txt` | bridge | flat lines, emotion tags stripped |
| `av_mapping_<ch>.json` | av-map | one chunk per script segment (audio order) with slide numbers + `studio_images/` paths; `images_missing` flags renders not yet on disk; each chunk also carries `panels` (per-slide image prompt, title, `share`, and `start_s`/`end_s` cues per language — absolute once every chunk has a WAV, else relative) plus per-language `audio` durations; default rule is positional, `--semantic` uses the Muse judge, `--enrich-only` re-cues an existing mapping without touching its slides |
| `comic_entities_preview_<ch>.json` | comic (dry-run) | what P would append (repo untouched) |
| `comic_storyboard_<ch>.json` | comic | ordered scene/insight slides |
| `comic_muse_prompts_<ch>.json` | comic | Muse-native prompt texts (render these separately; Flow output removed) |
| `comic_render_plan_<ch>.json` | comic | render handoff: roster (sheet prompts + response-id slots) + per-slide turns (`muse_prompt`, subjects, cookbook size) |
| `comic_progress_<ch>.json` | comic | resume manifest: live flag + completed board/flow/Hindi counts + Layer-A verdict |
| `comic_hindi_partial_<ch>.json` | comic | translated `{slide, fields}` items so far (removed once H completes) |
| `upload_metadata_<ch>.json` / `upload_copy_<ch>.txt` / `upload_copy_shorts_<ch>.txt` | metadata | copy-paste upload copy: two separate YouTube uploads (`video_<ch>_en.mp4` + `video_<ch>_hi.mp4`, each with its own title, description, playlist, timestamp chapters) + EN/HI YouTube Shorts metadata for every discussion (`shorts/short_<ch>_disc_NN_<lang>.mp4`, hook title with `#Shorts`, description, tags, Shorts playlist, related long-form video) + two Spotify episodes (`hi`/`en`). Per-language durations feed timestamp chapters only when the audio manifest covers every script segment, else untimed |

## Comic failure forensics (`comic_debug_<ch>.jsonl`)

Every comic stage records its exact failing input (full text) plus reply
evidence as one JSON line per failure — read this file first when a live run
dies. Nothing is recorded on success. Partial progress also persists as it
completes: repo entries per designer chunk, storyboard right after Layer A,
muse pack per panel chunk, Hindi translations per chunk — so a later death
never discards reviewable output again. Hindi translates `{slide, fields}`
items only (on-panel text: `on_slide_text` + `question`/`answer`), merged
back onto the English slides by the driver.

## Rendering images (Gemini 50%-off Batch across ALL rounds, or legacy Muse Image)

Set these keys in the repo-root `.env` (see `.env.example`; separate keys isolate TTS audio from image billing):

```bash
GEMINI_TTS_API_KEY=...
GEMINI_IMAGE_API_KEY=...
IMAGE_PROVIDER=gemini
GEMINI_IMAGE_MODEL=gemini-nano-banana-3
GEMINI_IMAGE_SIZE=1K
GEMINI_IMAGE_THINKING_LEVEL=MINIMAL
```

Recommended all-batch workflow (50% Batch discount on EVERY round: Round 1 initial AND Round 2-3 post-QA fixes):

```bash
# 1. Round 1 missing sheets at 50% off (dry-run prescan first, then live)
python3 tools/gemini_image_batch.py submit --chapter <id> --sheets-missing --count 2
python3 tools/gemini_image_batch.py submit --chapter <id> --sheets-missing --count 2 --live --wait

# 2. QA critique sheets -> finalize PASSes (`finalize.py --sheet <ref> --candidate <k>`),
#    edit prompts for ALL FAIL sheets, then submit Round 2 batch for remaining unfinalized sheets
python3 tools/gemini_image_batch.py submit --chapter <id> --sheets-missing --count 1 --live --wait

# 3. Once all sheets are finalized, submit Round 1 panels at 50% off
#    (--smart-count allocates 2 candidates on complex 3+ char R1 panels, 1 on simpler panels)
python3 tools/gemini_image_batch.py submit --chapter <id> --all-slides --smart-count
python3 tools/gemini_image_batch.py submit --chapter <id> --all-slides --smart-count --live --wait

# 4. QA critique ALL Round 1 panels -> crop mattes (`check_frame.py`), finalize PASSes,
#    apply source fixes to ALL FAIL panels (both prompt copies + storyboard/plan/Hindi),
#    then submit Round 2 batch for all remaining unfinalized slides at 50% off
python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --count 1
python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --count 1 --live --wait

# 4b. Surgical 1-defect repair on a near-pass candidate (50% off Batch image-to-image edit):
python3 tools/gemini_image_batch.py submit --chapter <id> --slides <N> \
  --edit-from slide_<NN>_candidate_<k>.jpg --edit-note "<targeted fix>" --live --wait

# 5. QA critique Round 2 candidates -> finalize PASSes (`finalize.py --slide <N> --latest`),
#    apply any remaining FAIL fixes, then submit Round 3 batch if needed (max 3 paid rounds).
#    For >=90%-passing candidates with 1-2 localized defects (stray prop, missing sky motif),
#    use surgical 50%-off editing via `--edit-from` + `--edit-note` (1 target) or
#    `--edits-json <path_or_json>` (mixed full re-rolls + per-slide surgical edits in one batch):
python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --count 1 --live --wait
python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --edits-json '{"13":{"edit_from":"slide_13_candidate_2.jpg","edit_note":"..."}}' --live --wait

# 5b. Hero-First Decision Safety Gate (MANDATORY before generating variations, ~$0.003/ch;
#     also available per-slide via `finalize.py --slide <N> --latest --verify-hero` or R1 candidate
#     pre-screen via `qa-heroes --candidates --live`):
python3 tools/gemini_image_batch.py qa-heroes --mythology mythologies/ramayana_dutt_agy_bench --chapter <id>         # dry-run ($0)
python3 tools/gemini_image_batch.py qa-heroes --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --live  # verify ALL finalized heroes first

# 6. Once all hero slides (`slide_NN_final.jpg`) pass critique + `qa-heroes`, generate 2x `2K` `2x2`
#    multi-angle variation grids per slide at 50% off -> 8 sliced angles (`slide_NN_var_01..08.jpg`)
#    + 1 hero = 9 total images per slide (auto-sliced + outer-border trimmed + $0 seam/distinctness audited
#    + automatic >=90% audit pass-rate regeneration via `--min-audit-pass-rate 0.90 --max-audit-regen-rounds 2`).
#    In Antigravity chat, use workspace skill `.agents/skills/variation-video/SKILL.md`.
python3 tools/gemini_image_batch.py submit --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --variations-missing
python3 tools/gemini_image_batch.py submit --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --variations-missing --live --wait
# Re-slice, verify >=90% $0 structural/seam/distinctness audit (or regenerate audit failures standalone), then run 2-stage Variation QA:
# (a) headless Gemini Decision triage (~$0.01-$0.02/ch; pass --stop-on-hero-flags if skipping step 5b)
# (b) Option A Flash second-opinion filter on `flagged` tiles BEFORE paying for single-tile redos
python3 tools/gemini_image_batch.py slice --mythology mythologies/ramayana_dutt_agy_bench --chapter <id>
python3 tools/gemini_image_batch.py audit-variations --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --enforce-pass-rate
python3 tools/gemini_image_batch.py submit --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --variations-redo-audit-failed --live --wait
python3 tools/gemini_image_batch.py qa-variations --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --no-hero-check         # dry-run ($0)
python3 tools/gemini_image_batch.py qa-variations --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --no-hero-check --live  # triage report
# Redo ONLY Flash-confirmed bad variations as single 1K 16:9 tiles (50%-off Batch, preserves sibling tiles):
python3 tools/gemini_image_batch.py submit --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --redo-variations slide_04_var_02.jpg --live --wait
# Read-only batch audit across all completed chapters (variations + prompt-aware physics + EN/HI audio + narration faithfulness -> decision_qa_report.{md,html,json}):
python3 tools/gemini_decision.py verify-narration --mythology mythologies/ramayana_dutt_agy_bench --chapter <id>              # dry-run ($0)
python3 tools/gemini_decision.py verify-narration --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --live       # live (~$0.001/ch)
python3 tools/gemini_decision.py audit-all --mythology mythologies/ramayana_dutt_agy_bench                                   # dry-run ($0)
python3 tools/gemini_decision.py audit-all --mythology mythologies/ramayana_dutt_agy_bench --live                            # read-only full report
python3 tools/gemini_decision.py audit-all --mythology mythologies/ramayana_dutt_agy_bench --redo-variations --live          # re-run images only (reuses cached audio)
python3 tools/gemini_image_batch.py variation-sheets --mythology mythologies/ramayana_dutt_agy_bench --chapter <id>
# Manual skip override only (default workflow redoes flagged items rather than dropping them):
python3 tools/gemini_image_batch.py flag-variations --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --files slide_04_var_02.jpg --reason "visual_qa: manual skip"
# Build EN + HI videos + vertical 9:16 discussion YouTube Shorts from hero + variations (pass --no-video-clips if studio_videos/ Flow loops exist; pass --shorts-only to render only Shorts, or --no-shorts to skip):
python3 tools/build_video.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --lang both --motion cinematic --transition xfade --fps 30 --no-video-clips --music-mood auto
python3 tools/build_video.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <id> --lang both --motion cinematic --transition xfade --fps 30 --no-video-clips --music-mood auto --shorts-only
```

Omit `--wait` to submit asynchronously and collect later via `python3 tools/gemini_image_batch.py collect --chapter <id> --wait`. Both `tools/loop_batch.py` and `tools/studio_loop.py` also default to 50%-off Gemini Batch API; pass `--realtime` only as an explicit full-price synchronous escape hatch.

Legacy Muse Image (`IMAGE_PROVIDER=meta`, model `muse-image-1.0`, Responses API, reads key from `museimages/.env`):

1. Render one sheet per roster subject from its `image_prompt`; record each
   response id into that subject's `sheet_response_id`.
2. Render each panel chained from its subjects' ids (`previous_response_id`)
   with the slide `muse_prompt` as input, at the slide `size`.
| `comic_storyboard_hindi_<ch>.json` | comic | Hindi on-panel text, structure verbatim |
| `comic_eval_<ch>.json` | comic | verdict + Layer A verdicts + counts |
| `video_<ch>_<lang>.mp4` | video | assembled video: Ken Burns stills cut to the TTS track |
| `shorts/short_<ch>_disc_<NN>_<lang>.mp4` / `.srt` | video (shorts) | vertical 9:16 (`1080x1920`) YouTube Shorts built from every discussion chunk (blurred backdrop + animated art window + hook header + burned-in pause-snapped captions + ducked `reflection_calm` music bed + standalone `.srt`) |
| `video_manifest_<ch>.json` | video | per-lang segments, motion, durations, ffmpeg command (`videos` + `shorts`); every segment/shot is a cue-sheet row (`slide`, `start_s`/`end_s`, `muse_prompt`, `title`) |

The per-mythology `entities/entity_repository.json` grows live chapter by
chapter (E dedups, P appends with `first_seen`). Dry runs never mutate it.

## Audio narration (separate step, Gemini TTS — explicit trigger only)

Not part of `run_chapter.py`. Synthesizes one WAV per script segment per
language from `script_<ch>.json` (`text_en` for English, `text` for Hindi),
for later video assembly:

```bash
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang en   # English only (50%-off Batch API)
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang both # default (50%-off Batch API)
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --no-wait   # submit async batch & exit
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --collect   # poll & collect pending batch
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --chunks 9,15 --redo
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --realtime  # opt out of Batch API
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --verify-only --dry-run  # $0 audio QA plan
python3 tools/generate_audio_gemini.py --chapter Book_1_Bala_Kanda_Chapter_1 --verify-only            # live audio QA (~$0.005/ch)
```

Add `--verify-audio` during synthesis (or run `--verify-only` standalone) to audit every EN/HI WAV against its script transcript using `gemini-decision-2` (`tools/gemini_decision.py`), writing `audio_qa_<ch>.json` and printing exact `--chunks ... --redo` commands for skipped phrases, mispronounced Sanskrit names, glitches, cutoffs, or leaked tags.

Model & transport: `gemini-3.8-flash-tts` is the default for all narration and
2-host discussion chunks (override with `GEMINI_TTS_MODEL` /
`GEMINI_TTS_DISCUSSION_MODEL`). Live runs default to the **50%-off Gemini Batch
API** (`POST /v1beta/models/{model}:batchGenerateContent` via a Files API JSONL
upload), tracking jobs in `audio_batches_<ch>.json`, polling until completion
(`--poll-s`, default 15s), and downloading/decoding every WAV atomically. Pass
`--no-wait` to submit and exit immediately, then `--collect` (or
`--collect <batch_name>`) to resume and collect without re-paying; pass
`--realtime` to fall back to sequential synchronous `/interactions` calls.
Needs `GEMINI_TTS_API_KEY` or `GEMINI_API_KEY` in `.env` (live runs only; dry
runs write silent WAVs + manifest, no key, no network). Same voice both
languages (`--voice`, default `Leda`) keeps the video narrator consistent,
while script emotion tags (`<sad>`, `<happy>`, `<formal>`, etc.) map into
subtle `speechMetadata.style` cues (`--no-emotion-styles` for flat style).
Newly synthesized WAVs get validated in memory, inspected for clipping or short
endings, and padded to at least `--min-trail-silence` (default 0.35s) so chunk
joins breathe cleanly. Outputs land in `audio_en/` + `audio_hi/` with an
atomically flushed `audio_manifest_<ch>.json` chunk map (file, duration,
source, per-slot content hash). Reruns resume per slot: `--lang en` then
`--lang hi` merge cleanly, script/style edits re-synthesize only changed chunks,
`--dry-run` never downgrades live manifests, and `--chunks` targets specific
1-based indices or ranges.

Realtime fallback pacing (`--realtime` only; Tier 1 quota 10 RPM / 10k TPM / 100 RPD per TTS model):
calls go out sequentially with wall-clock `--delay-s` (default 7s between call
starts, `GEMINI_TTS_DELAY_S`) - at most ~8.5 RPM - and 429s honor server
`Retry-After` / `RetryInfo.retryDelay`, stopping early on daily RPD exhaustion.
`--realtime` refuses to run past `--daily-budget` (default 100,
`GEMINI_TTS_DAILY_BUDGET`) unless given `--ignore-budget`.

## Video assembly (explicit trigger only, needs ffmpeg on PATH)

Not part of `run_chapter.py`. Cuts one MP4 per language from the AV mapping
plus the TTS WAVs — each audio chunk sets the hold duration, and a chunk
carrying several images splits its time by the mapping's panel shares
(even split in v1) so every mapped slide stays on screen. The manifest
records per-slide `start_s`/`end_s` cues plus each still's `muse_prompt`:

```bash
python3 tools/build_video.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run   # plan only, no ffmpeg
python3 tools/build_video.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang en    # one MP4
python3 tools/build_video.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang both  # default: en + hi
```

Motion (calm by default, headroom-safe BT.709 framing):
`--motion kenburns` (default) drifts narration scenes with cosine-eased
pull-outs (1.15 -> 1.0) and low pans with tapered sway via ffmpeg `zoompan`
from a 4K plate (no default temporal grain; pass `--grain 2` to opt in). Holds
longer than 10s renew into ~8s shots; discussion shots hold still under
kenburns without redundant splitting. `--motion cinematic` adds headroom-safe
eased multi-camera framing, ~4.5s wide location B-roll on new scenes, and a
fast looped golden dust overlay. `--motion static` holds everything.
`--transition xfade` (default) dissolves 0.5s between shots (`--xfade-s` to
change, locally compensated per transition so chunk boundaries stay locked to
audio); `--transition cut` is a hard cut. Audio is leveled with EBU R128
loudnorm (`--no-loudnorm` to skip), resampled to 48 kHz stereo, and peak-limited
when mixed with `--music`. Outputs land next to the audio
as `video_<ch>_<lang>.mp4` with a `video_manifest_<ch>.json` timing record
(segments, motion, durations, exact ffmpeg command). Missing audio or
unrendered images fail loud (rc=2, names listed); `--skip-missing` shows a
chunk's rendered images only instead of failing.

Separate videos per language (default): `build_video.py --chapter <id> --lang both`
cuts one MP4 per narration track — `video_<ch>_en.mp4` timed to the English
WAVs, `video_<ch>_hi.mp4` timed to the Hindi WAVs — each with the music bed
when `--music` is given. Legacy single-file mode: `--dual` cuts the picture
once to the longer track and muxes both as labeled tracks into
`video_<ch>_dual.mp4` (kept for archival chapters; new uploads use separate
videos).

Background music: `--music-mood auto` (or a specific preset under
`assets/music/beds/`, attribution-free Lyria beds) loops a quiet bed
(default `--music-db -14`, auto-normalized to `-23.5 LUFS` reference and
seamlessly crossfade-looped for short clips) under the narration in every
mode, faded in/out at the ends — it carries the tail where the shorter
narration has already ended. Works with `--lang` singles and `--dual` alike.
Legacy `--music assets/music/meditation_impromptu_01.mp3` (Kevin MacLeod,
CC-BY 4.0 — credit required, see `assets/music/CREDITS.md`) remains supported
and `metadata_stage.py` adds the CC-BY credit only when that file is used.

## Chapter art loop (token-efficient, all-batch; comic-art-critique skill governs verdicts)

The skill judges; this is the cheap execution shape. Parent never views
full-res renders - workers view thumbnails and return verdicts only. Every
generation round (Round 1 AND post-QA Round 2-3) submits via the 50%-off
Gemini Batch API (`:batchGenerateContent`), never live single-image calls.

0. Pre-trim gate ($0): `python3 tools/pretrim.py --chapter <id>`. Any flagged
   slide gets its apex-beat trim (storyboard + Hindi + subjects + prompt in
   both copies) before its first paid round. Entry count is a proxy: slides
   already resolved with background hints (backs/blur, no staged faces)
   need no trim.
1. Prescan batch ($0): `python3 tools/gemini_image_batch.py submit --chapter <id> --sheets-missing`
   (or `--all-slides` / `--slides-missing` / `--slides 1,2,...`; `loop_batch.py`
   runs the same prescan). Any rc=1 is a prompt rewrite, prompt-sync fix, or
   ref-sheet finalize at the source, no spend.
2. Generate Round 1 batch (50% off): same command with `--live --wait` (or
   `--live` then `collect --wait`). Sheets run and finalize first, then panels
   (pass `--smart-count` on Round 1 panels to allocate 2 candidates for 3+ char
   panels and 1 for simpler panels).
3. Frame gate without viewing: `python3 tools/check_frame.py <candidate>`
   (exit 1 = matte/border/letterbox). Crop fixes need no re-render:
   `check_frame.py <candidate> --crop-out <candidate_N+1>` then re-gate the crop.
4. Packets: `python3 tools/critique_packet.py --chapter <id> --slide <N>`
   (auto-picks the latest candidate, or pass `--candidate <path>`) writes
   `/tmp/critique_<ch>_<target>.json` plus a 768px thumbnail. The packet holds
   spec, Hindi text, both prompt copies, staged roster rows, finalized
   `staged_sheet_facts`, `staged_character_thumbnails`, and ledger standing -
   everything a worker needs, nothing more.
5. Fan out viewing: one worker per unfinalized slide/sheet (parallel,
   read-only checkout each), each viewing only its thumbnail + packet. Worker
   brief template:
   "Critique this one render under the comic-art-critique skill. Inputs are in
   <packet>. View the thumbnail for staging/frame/face checks; open the
   full-res candidate ONLY to zoom prop-support zones (hands, hips, ground
   contact). Return verdict PASS, or FAIL with one line per finding (severity
   P0/P1/P2, rule broken, what is seen, exact source-layer fix). Do not re-render."
6. Finalize PASSes + batch ALL FAIL fixes (Round 2-3 at 50% off):
   - Finalize every PASS immediately with
     `python3 tools/finalize.py --chapter <id> --slide <N> --latest`
     (or `--sheet <ref> --latest`, which also refreshes `sheet_verdicts.json`).
   - Frame gate caveat: smooth vertical architectural pillars at left/right frame
     edges can trigger `check_frame.py` false positives (Ch7 Slide 17 R3 precedent);
     verify visually before cropping edge pillars.
   - Apply the cited source-layer fixes for EVERY failing slide/sheet first
     (both prompt copies + storyboard/Hindi when staging changes). For a single
     localized P0/P1 defect on an otherwise passing candidate (missing scarf,
     stray dome, missing rear banner, stray staff), prefer surgical 50%-off
     image-to-image repair over a full reroll (single slide via `--edit-from` /
     `--edit-note`, or mixed with rerolls in one job via `--edits-json`):
     `python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --edits-json edits.json --live --wait`.
   - Submit ONE second Gemini Batch job for all remaining unfinalized targets:
     `python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --count 1 --live --wait`
     (or `--sheets-missing --count 1 --live --wait` for sheets).
   - Repeat steps 3-6 for Round 2 (and Round 3 if needed, max 3 paid rounds per
     image). Real-time single-image generation (`--realtime`) is opt-in only.
6b. Hero-First Decision Safety Gate (BEFORE variations, `~$0.003/ch`):
   - Once all chapter heroes are finalized (`slide_NN_final.jpg`), run
     `python3 tools/gemini_image_batch.py qa-heroes --chapter <id> --live`
     (or pass `--verify-hero` to `finalize.py` per slide). Diagnose any flagged
     hero via `comic-art-critique` / Flash vision to write an exact `--edit-note`,
     repair via 50%-off `--edit-from`, re-finalize, and confirm `0` hero flags
     before generating variations.
7. Multi-angle video variations (50% off Batch, 2x `2K` `2x2` grids -> 9 images/slide; ONLY after heroes pass step 6b):
   - Dry-run ($0): `python3 tools/gemini_image_batch.py submit --chapter <id> --variations-missing`
   - Live + auto-slice: `python3 tools/gemini_image_batch.py submit --chapter <id> --variations-missing --live --wait`
   - Each finalized hero spawns Grid 1 (Pack A tight/character: head-and-shoulders CU, tight OTS / 90° profile CU, opposite-side counter-angle CU, macro detail insert -> `slide_NN_var_01..04.jpg`) and Grid 2 (Pack B dynamic/spatial: close heroic low-angle medium, steep 50° overhead high-corner, 90° lateral profile medium, tight 85mm environmental B-roll insert -> `slide_NN_var_05..08.jpg`). `collect` and `slice` automatically run the `$0` structural/seam/distinctness gate (`variations_audit.json`, catching `layout_missing_divider`, `bad_aspect`, `dark_border`, `interior_divider`, and duplicates with `struct_ncc >= 0.78` or `edge_ncc >= 0.45`). `submit --live --wait` and `collect --wait` enforce `--min-audit-pass-rate 0.90` by default (up to `--max-audit-regen-rounds 2` automatic regeneration batches: re-rolling `layout_missing_divider` grids at 2K and regenerating individual audit-failed tiles at 1K with distinctness/geometry repair prompts, failing closed if `<90%` persists; standalone trigger: `--variations-redo-audit-failed --live --wait`, check via `audit-variations --enforce-pass-rate`). Follow with `qa-variations --no-hero-check --live` triage + Option A Flash second-opinion filter on `flagged` tiles BEFORE running `--redo-variations`. Use `--variations-under N` (e.g. `--variations-under 5`) to re-roll only weak grids on low-yield slides. `build_video.py` automatically skips flagged clones and interleaves wide/tight shots (`Hero -> var_01 -> var_05 -> var_02 -> var_06 -> var_03 -> var_07 -> var_04 -> var_08`; override with `--no-variations`, `--include-flagged-variations`, or `--min-variation-s`).

Text (English + Hindi) is immutable throughout.

## Specialized Gemini Tools (Multi-Speaker TTS, Lyria Mood Beds, Multimodal Embeddings)

- **Multi-speaker Q&A reflection TTS (`tools/generate_audio_gemini.py`)**: Pass `--discussion-voice Puck` (or set `GEMINI_TTS_DISCUSSION_VOICE=Puck`) to synthesize `discussion_<ch>.json` chunks as a 2-host dialogue (`Questioner` + `Kavya`) via `gemini-3.8-flash-tts` while keeping story narration on single-speaker `Leda` with unchanged cache hashes.
- **Lyria mood-bed library (`tools/generate_music_lyria.py` + `build_video.py --music-mood`)**: Generate 5 voiceover-safe Indian classical instrumental beds (`devotional_yajna`, `court_solemn`, `forest_exile`, `battle_tension`, `reflection_calm`) into `assets/music/beds/` (`--dry-run` first), optionally conditioned on a hero slide via `--image`. Render with `python3 tools/build_video.py --chapter <id> --music-mood auto` (or a specific mood preset).
- **Multimodal embeddings (`tools/gemini_embeddings.py`, `gemini-embedding-2`)**:
  - Cross-chapter quiz synthesis pairs: `python3 quizzes/quiz_cli.py synthesis --build --top 5` (writes `quizzes/insight_embeddings.json`; `--dry-run` for cost plan).
  - Cross-modal text+image AV-map alignment: `python3 tools/av_map_stage.py --chapter <id> --embed [--dry-run]`.
  - *(Legacy/optional)* Embedding variation audit: `python3 tools/gemini_embeddings.py check-variations --chapter <id> [--dry-run]` (superseded for routine runs by `$0` `audit-variations` + `gemini-decision-2` + Option A Flash filter).

## Prompts (`prompts/`)

One reviewer template (`reviewer.md`, rubrics A+B) serves both QA phases —
`agent2_narration_qa.md` / `agent4_reflection_qa.md` were merged into it and
removed. Per-prompt history in `PROMPT_CHANGELOG.md` (+ `_COMIC` suffix file
for comic stages).

## Add a new mythology

1. `cp -r mythologies/ramayana_dutt mythologies/<new_name>/`
2. Replace `sources/` with the new corpus (`Book_*_narrative.json` shape +
   chapter ids `Book_N_..._Chapter_M`), edit `mythology.yaml`, reset
   `entities/entity_repository.json` to `{"corpus": "<new_name>",
   "characters": {}, "scenes": {}}`, clear `outputs/`.
3. `python3 tools/run_chapter.py --mythology mythologies/<new_name> --chapter <FirstChapter> --dry-run`

No shared-code changes; no cross-mythology reads/writes (enforced by the
isolation gate in `muse_client.assert_inside`).

## Troubleshooting

- Bridge rc=3 (parity gap): podcast dropped `text_en` — re-run podcast; the
  gap fraction is tunable via `BRIDGE_MAX_MISSING_FRAC` (default 0.34).
- Stage rc=1: read the `*_qa_*.md` / `comic_eval_*.json` weaknesses, adjust
  the prompt in `prompts/`, re-run with `--redo-*`.
- Live request-shape errors: only `call_muse()` in `tools/muse_client.py`
  touches the wire — fix there, stages are untouched.
- Slow/hung xhigh calls: per-stage token ceilings in each stage module bound
  output+reasoning; QA/eval run at `high` effort by default.
