---
name: variation-video
description: Verify hero slides first, generate an audio-contextual variation plan + timed cue sheet from generated EN/HI audio, render 2x2 2K contextual variation grids from clean finalized MythologyMuse hero slides, run $0 structural + context-aware Decision triage + Flash second-opinion visual QA, and render verified EN/HI chapter videos timed to exact spoken beats at minimal token cost. Activate when the user asks to generate variation/other images from hero slides and/or build chapter video(s) from them.
---

# Variation Grids + Chapter Video (Hero-First, Audio-Contextual Plan, Decision-Triage + Option A Funnel)

Run the **hero verify -> audio-contextual variation plan -> contextual variations -> 2-stage QA -> timed video** pipeline in 6 steps. Never explore or read full pipeline source files.

## Hard Token, Ordering & Concurrency Rules

- **Hero-First Invariant (NEVER skip)**: ALWAYS verify finalized hero images (`slide_NN_final.jpg`) FIRST before generating or evaluating variations. When a hero image is clean, its variations usually come out clean; fixing a broken hero *before* slicing/evaluating variations prevents wasting paid grid and redo spend on broken parents.
- **90% Audit Pass-Rate Invariant (NEVER skip)**: At least **90%** of generated variations (`kept_count / total_variations >= 0.90` in `studio_images/variations_audit.json`) MUST pass the audit before moving on to video rendering. `submit --variations-missing --live --wait` (and `collect --wait`) enforce this automatically (`--min-audit-pass-rate 0.90`, `--max-audit-regen-rounds 2`), regenerating failing variations until `pass_rate >= 0.90` or failing closed with exit code `1`.
- **Never read full tool scripts or docs** (`tools/gemini_image_batch.py`, `tools/build_video.py`, `docs/RUNBOOK.md`, `.agents/skills/comic-art-critique/SKILL.md`) for routine runs. If you need a CLI flag, run `--help`.
- **Never run wide `ps aux` or `pgrep -fl` against `ffmpeg`**: ffmpeg commands carry ~50KB filtergraphs that bloat context. Use `pgrep -l ffmpeg` or `ps -eo pid,etime,comm`.
- **Parent never opens variation or hero images**: delegate visual inspection exclusively to ONE `research` subagent with `Model: "flash"` reading only targeted flagged image paths (or compact `~1260px` contact sheets in `$0`-API fallback). Zero image tokens enter the parent context.
- **Never poll background jobs**: launch long commands with `NotificationTimeoutSeconds: 900` and end your turn to wait for reactive wakeup.
- **Never run overlapping `build_video.py` jobs for the same chapter/language**: check `pgrep -l ffmpeg` first if unsure. `build_video.py`, `gemini_image_batch.py`, and `image_gen.py` write atomically via unique temp files.

## Defaults

- **Mythology root**: `mythologies/ramayana_dutt_agy_bench` (Antigravity outputs; pass `--mythology mythologies/ramayana_dutt_agy_bench` explicitly because CLI defaults to legacy `mythologies/ramayana_dutt`).
- **Chapter ID mapping**: "Chapter 0 / Introduction" -> `Book_0_Introduction`; "Chapter N" (Bala Kanda) -> `Book_1_Bala_Kanda_Chapter_<N>`. Check `ls mythologies/ramayana_dutt_agy_bench/outputs/` only if ambiguous.
- **Music bed**: Lyria mood beds under `assets/music/beds/` via `--music-mood auto` (attribution-free; auto-normalized to `-23.5 LUFS`, seamlessly crossfade-looped, sidechain-ducked ~5 dB under speech via FFmpeg `sidechaincompress` with gentle swell in `0.6s+` pauses, and auto-crossfaded over `4s` into `reflection_calm` when Discussion starts).

## Procedure

### 1. Hero-First Safety Gate (BEFORE Generating or Evaluating Variations)

Always run the headless `gemini-decision-2` Hero Safety Gate first (`~$0.003/chapter`, zero chat image tokens):

```bash
python3 tools/gemini_image_batch.py qa-heroes \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id>

python3 tools/gemini_image_batch.py qa-heroes \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --live
```

It evaluates every finalized `slide_NN_final.jpg` against its `muse_prompt` for `hero_modesty_violation`, `physics_anomaly`, `text_leak`, and `anatomy_or_prop`, writing `studio_images/heroes_decision_qa.json`.

- **If `flagged` heroes exist (or any `hero_modesty_violation` in `review`):**
  1. Launch ONE `research` subagent (`Model: "flash"`, Role `"Hero Defect Verifier"`) reading ONLY those flagged `slide_NN_final.jpg` paths plus their `muse_prompt` to confirm real defects vs false positives and author an **exact anatomical/geometric `--edit-note`** (never use a generic note).
  2. Repair confirmed broken heroes via 50%-off surgical batch edit (prefix with `GEMINI_IMAGE_THINKING_LEVEL=HIGH` for anatomical limb removal or body re-orientation so the model does not echo source pixels unchanged; if an attacker/creature crowds the same side as its target, explicitly mirror/reposition it to the open side facing the target):
     ```bash
     GEMINI_IMAGE_THINKING_LEVEL=HIGH python3 tools/gemini_image_batch.py submit \
       --mythology mythologies/ramayana_dutt_agy_bench \
       --chapter <chapter_id> --slides <N> --count 2 \
       --edit-from slide_<NN>_final.jpg --edit-note "<exact visual diagnosis>" --live --wait
     ```
  3. Visually verify the repaired candidate *before* finalizing (confirm exact limb/talon counts, head-vs-legs facing the same direction, and alignment toward the intended scene target - never finalize solely on a passing Decision score). Then finalize (`python3 tools/finalize.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <chapter_id> --slide <N> --candidate <C> --verify-hero`), sync `studio_images/slide_<NN>_final.jpg` into `final_slides/slide_<NN>_final.jpg` if `final_slides/` exists, and confirm `qa-heroes --slides <N> --live` is clean.
  4. If variations already existed on disk for a repaired hero slide, regenerate that slide's grids (`--slides <N> --variations --live --wait`) before evaluating variations.
- **If `heroes_decision_qa.json` shows `0` flagged heroes** (and no modesty reviews): proceed to Step 2.

### 2. Generate Audio-Contextual Variation Plan & Timed Cue Sheet (`$0` API Spend, Requires Audio)

Once EN/HI TTS WAVs (`audio_en/chunk_*.wav` and/or `audio_hi/chunk_*.wav`) exist on disk, run the Antigravity Variation Director stage (`tools/agy_chapter_workflow.py` with `stages: "variation_plan"`):

```python
run_workflow(
    ScriptPath="/Users/neerav/Documents/Projects/MythologyMuse/tools/agy_chapter_workflow.py",
    Args={
        "mythology": "mythologies/ramayana_dutt_agy_bench",
        "chapter": "<chapter_id>",
        "stages": "variation_plan",
    },
    Description="Plan audio-contextual variation grids and timed FFmpeg cues for <chapter_id>",
)
```

This probes exact EN/HI WAV durations and acoustic speech pauses (`wave` + `numpy`), aligns spoken beats per connected `(chunks, slides)` group, and writes:
- `variation_plan_<chapter_id>.json`: contextual per-slide 2x2 grid prompts, per-slot descriptions (adaptive 1 grid for short <=22s slides, 2 grids for longer slides), `$0` discussion flashback callbacks (1-2 already-rendered narration slides intercut for 5-8s during reflection beats), and exact `start_s`/`end_s` EN + HI cue timelines snapped to WAV silence pauses.
- `variation_plan_<chapter_id>.md`: readable cue sheet to spot-check before spending image batch quota.
- `subtitles_<chapter_id>_en.srt` & `subtitles_<chapter_id>_hi.srt`: pause-snapped 1-2 line captions exported at `$0` for YouTube upload.

Useful `$0` maintenance commands:
- Validate plan: `python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <chapter_id> --validate`
- Re-sync after redoing any audio chunk (also refreshes `.srt`): `python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <chapter_id> --resync-audio`
- Add `$0` discussion flashback callbacks to an existing plan: `python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <chapter_id> --inject-flashbacks`
- Export `.srt` captions standalone: `python3 tools/variation_plan_stage.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <chapter_id> --export-srt`

### 3. Generate Contextual 2x2 2K Variation Grids (50%-Off Batch + `$0` Structural/Seam Gate + >=90% Auto-Regen)

Run a `$0` dry-run first (confirm `"variation_plan_used": true` in JSON output), then submit live with `--wait` (use `--variations-all` instead of `--variations-missing` when replacing old generic variations on an existing chapter):

```bash
python3 tools/gemini_image_batch.py submit \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --variations-missing

python3 tools/gemini_image_batch.py submit \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --variations-missing --live --wait --poll-s 15
```

`gemini_image_batch.py` automatically loads contextual 2x2 prompts, adaptive per-slide grid counts, and single-tile redo descriptions from `variation_plan_<chapter_id>.json` (pass `--ignore-variation-plan` to revert to generic Pack A/B prompts). Collect automatically:
- Slices `2K` grids per clean finalized hero into `slide_NN_var_01..04/08.jpg` (trimming center dividers and thin black outer borders).
- Runs the `$0` structural + perceptual distinctness gate into `studio_images/variations_audit.json`, auto-flagging:
  - `layout_missing_divider` (grid lacked vertical/horizontal center divider)
  - `bad_aspect` (slice outside `1.60..1.95` ratio)
  - `dark_border` (surviving >=3px solid-black outer strip)
  - `interior_divider` (surviving full-span solid-black interior gutter bar)
  - `near_duplicate` (`struct_ncc >= 0.78` or shift-tolerant signed-gradient `edge_ncc >= 0.45` against hero or earlier kept slice)
- **Automatic >=90% Audit Pass-Rate Gate (`--min-audit-pass-rate 0.90`, `--max-audit-regen-rounds 2`):**
  - If `kept_count / total_variations < 0.90`, `submit --live --wait` (and `collect --wait`) automatically regenerates failing variations in up to 2 batch rounds:
    - `layout_missing_divider` grids are re-rolled as `2K` `variation_grid`s (fixing the grid + all 4 slices in 1 request; falls back to 1K tiles if the grid hits `--max-rounds`).
    - Individual audit failures (`near_duplicate`, `dark_border`, `interior_divider`, `bad_aspect`, `visual_qa`) are regenerated as targeted `1K` 16:9 `variation_tile`s with explicit distinctness/geometry repair prompts (rotating camera angle on attempt 2+) while preserving passing sibling tiles.
  - Exits `1` (fail closed) if `pass_rate < 0.90` after automatic regeneration rounds. To trigger audit-failure regeneration standalone (e.g. after manual edits or async collection):
    ```bash
    python3 tools/gemini_image_batch.py audit-variations \
      --mythology mythologies/ramayana_dutt_agy_bench \
      --chapter <chapter_id> --enforce-pass-rate

    python3 tools/gemini_image_batch.py submit \
      --mythology mythologies/ramayana_dutt_agy_bench \
      --chapter <chapter_id> --variations-redo-audit-failed --live --wait --poll-s 15
    ```

### 4. Variation Visual QA (2-Stage Funnel: Context-Aware Decision Triage -> Option A Flash Second-Opinion -> Paid Redo)

**Redo-First Policy:** Confirmed bad variations are **redone** as single 1K 16:9 tiles using their contextual slot prompt from `variation_plan_<chapter_id>.json`, NOT silently dropped.
- **Midway character crops are allowed in variations:** A character partially or midway cropped at the frame border in a tight camera-angle variation is normal and must NOT be flagged or redone. Only redo genuine P0 defects (text leaks, unmistakable multi-panel grid split bars/slivers, major character/garment/headgear drift, gross anatomy/prop errors, prompt-unjustified `physics_anomaly`, or real modesty violations).

#### Stage 4a: Headless `gemini-decision-2` Triage (`~$0.01-$0.02/ch`, auto-passes clean ~70%)

`qa-variations` automatically loads per-slot contextual roles and `is_detail_or_broll` flags from `variation_plan_<chapter_id>.json` so intentional contextual detail/environmental inserts are not falsely flagged as character drift.

Run dry-run first, then `--live` without `--apply` (pass `--no-hero-check` when Step 1 already verified heroes; if running standalone without Step 1, omit `--no-hero-check` and pass `--stop-on-hero-flags` so heroes are ALWAYS evaluated first and any flagged hero halts its variations):

```bash
python3 tools/gemini_image_batch.py qa-variations \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --no-hero-check

python3 tools/gemini_image_batch.py qa-variations \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --no-hero-check --live
```

#### Stage 4b: Option A Flash Second-Opinion Filter (REQUIRED Before Paid Redos)

Do **NOT** pipe `variations_decision_qa.json` `flagged` tiles directly into `--variations-redo-flagged` without filtering: 20-chapter empirical calibration showed ~37% false positives in the Decision `flag` band (mostly tight edge crops and harmless framing shifts).

If `flagged` is non-empty (or if any `modesty_or_body_crop` appears in `review`):
- Launch **ONE `research` subagent** with `Model: "flash"` and Role `"Variation Second-Opinion QA"` reading ONLY the `HERO + VARIATION` image pairs for `flagged` tiles (plus any `modesty_or_body_crop` review tiles) listed in `studio_images/variations_decision_qa.json`.
- Brief the subagent to classify EVERY candidate pair into one of:
  - `CONFIRM_REDO: slide_NN_var_XX.jpg (<short exact defect>)` - unmistakable P0 defect (text leak, black divider bar / adjacent panel sliver, wrong character/garment/headgear, extra/detached limb or floating prop, real modesty violation)
  - `FALSE_POSITIVE: slide_NN_var_XX.jpg (<why clean>)` - clean tile (including normal midway edge crops, shadows, or harmless B-roll variation) -> keep, spend `$0`
  - `BORDERLINE: slide_NN_var_XX.jpg (<tradeoff>)` - minor visual nit -> surface in final summary (do not auto-spend unless slide has <4 kept tiles)

#### Stage 4c: Targeted 50%-Off Single-Tile Redo (Confirmed Defects Only)

Submit single-tile 1K redos ONLY for `CONFIRM_REDO` filenames (preserves sibling tiles in the same 2x2 grid):

```bash
python3 tools/gemini_image_batch.py submit \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> \
  --redo-variations slide_04_var_02.jpg,slide_07_var_04.jpg

python3 tools/gemini_image_batch.py submit \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> \
  --redo-variations slide_04_var_02.jpg,slide_07_var_04.jpg --live --wait --poll-s 15
```

Re-run `qa-variations --slides <touched_slides> --no-hero-check --live` to verify repaired tiles.
- **If `audio` chunks are flagged (`verify-audio` / `--verify-only`):** Redo those exact chunks via `generate_audio_gemini.py --mythology mythologies/ramayana_dutt_agy_bench --chapter <chapter_id> --lang <en|hi> --chunks <list> --redo`, then re-verify.
- Only use `flag-variations` for explicit manual skips or `$0` structural-duplicate exclusions (not as the default response to confirmed visual defects).

#### `$0`-API Fallback (No Gemini Decision Key Configured)

Build compact `~1260px` contact sheets (`Hero` + sliced `var_01..08`, already-flagged tiles dimmed and tagged `[SKIP:...]`) at `$0`:

```bash
python3 tools/gemini_image_batch.py variation-sheets \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id>
```

Launch ONE `research` subagent (`Model: "flash"`, Role `"Hero + Variation Visual QA"`) using this Hero-First brief:

> Read ONLY the contact sheet JPEG paths listed below (`studio_images/_qa_sheets/qa_sheet_*.jpg`).
> **Step 1 (Heroes first):** Inspect EVERY row's HERO tile on the left for gross anatomy/physics errors (#4) and modesty (#5) BEFORE looking at variations. Prefix any failing hero as `HERO_FLAG: slide_NN (<exact visual diagnosis>)`.
> **Step 2 (Variations):** For each slide row whose hero passed, compare every UNFLAGGED tile (ignore `[SKIP:...]`) against its HERO. Flag ONLY clear P0 defects (midway character crops at frame borders are normal and MUST NOT be flagged):
> 1. On-image text, panel numbers, letters, labels, or speech bubbles
> 2. Unmistakable 2x2 grid split bar or sliver of an adjacent panel (ignore normal midway edge crops)
> 3. Major character/garment/headgear/cast-count drift vs hero (including crowned exile Rama)
> 4. Gross anatomy, prop, or prompt-unjustified physics anomaly (extra/detached/dangling limbs, clipping through solids, floating mundane weapons/vessels)
> 5. Modesty violation (nudity/obscenity on any character; female wardrobe malfunction, revealing/sexualized attire, suggestive pose, or objectifying crop on cleavage/bare midriff/hips/buttocks/lap; normal modest clothed hands/prop inserts and traditional bare-torso male attire pass)
>
> Reply strictly with `ALL PASS` or compact lines: `HERO_FLAG: ...` first, then `FLAG: slide_NN_var_XX.jpg (<short reason>); ...`

If any `HERO_FLAG` is reported, repair and re-finalize the hero + regenerate its variations BEFORE redoing individual variation tiles with `--redo-variations`.

### 5. Render EN + HI Videos + Discussion YouTube Shorts from Hero + Timed Contextual Variations

First confirm the chapter meets the >=90% audit gate (`audit-variations --enforce-pass-rate` exits `0`). Never render a new chapter video while `variations_audit.json` `pass_rate < 0.90`: run `--variations-redo-audit-failed --live --wait` first.

`build_video.py` automatically loads `variation_plan_<chapter_id>.json`, plays each planned hero/variation/flashback cue across its exact EN/HI `start_s`/`end_s` window (reconciled to the live probed WAV duration with 0.000s drift, falling back cleanly if a planned tile is flagged/missing), honors per-cue `camera_move` hints, sidechain-ducks the music bed under speech and crossfades into `reflection_calm` when Discussion starts, exports `subtitles_<chapter_id>_<lang>.srt`, renders **vertical 9:16 (`1080x1920`) YouTube Shorts from every discussion chunk** (`shorts/short_<chapter_id>_disc_<NN>_<lang>.mp4` + `.srt`, blurred backdrop + animated art window + hook header + burned-in synced captions + ducked `reflection_calm` bed), and refreshes `upload_metadata_<chapter_id>.json`, `upload_copy_<chapter_id>.txt`, and `upload_copy_shorts_<chapter_id>.txt` with clickable YouTube chapter markers and Shorts upload metadata. Pass `--no-variation-plan` only if you explicitly want legacy uniform cycling.

Always pass `--no-video-clips` when building from variation stills so any existing `studio_videos/slide_NN.mp4` Flow loops do not shadow the variations:

```bash
python3 tools/build_video.py \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --lang both \
  --motion cinematic --transition xfade --fps 30 \
  --no-video-clips \
  --music-mood auto
```

- Use `--lang en` or `--lang hi` only if the user asks for one language.
- Use `--shorts-only` to build ONLY the discussion YouTube Shorts + Shorts metadata on an already-rendered chapter (or `--no-shorts` to skip Shorts).
- Run as one background command with `NotificationTimeoutSeconds: 900` and wait for completion.

### 6. Verify Full Chapter MP4s + All Discussion YouTube Shorts in One Compact Command

Run `ffprobe` + full-stream decode check (`ffmpeg -v error -f null -`) on every rendered chapter MP4 and every discussion Short MP4 before reporting done:

```bash
python3 - <<'EOF'
import json, pathlib, subprocess
d = pathlib.Path("mythologies/ramayana_dutt_agy_bench/outputs/<chapter_id>")
targets = [d / f"video_<chapter_id>_{lang}.mp4" for lang in ("en", "hi")]
sdir = d / "shorts"
if sdir.is_dir():
    targets += sorted(sdir.glob("short_<chapter_id>_disc_*.mp4"))
for mp4 in targets:
    if not mp4.is_file():
        continue
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(mp4)
    ], text=True))
    vs = next(s for s in info["streams"] if s["codec_type"] == "video")
    aus = next(s for s in info["streams"] if s["codec_type"] == "audio")
    dec = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-f", "null", "-"], capture_output=True, text=True)
    errs = [l for l in dec.stderr.splitlines() if l.strip()]
    print(f"{mp4.relative_to(d)}: {mp4.stat().st_size/1048576:.1f} MB | {vs['width']}x{vs['height']}@{vs['r_frame_rate']} {vs['codec_name']}/{aus['codec_name']} | {float(info['format']['duration']):.2f}s | decode_rc={dec.returncode} errs={len(errs)}")
EOF
```

Done only when every requested MP4 prints `decode_rc=0 errs=0`.
