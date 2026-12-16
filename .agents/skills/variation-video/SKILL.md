---
name: variation-video
description: Generate 2x2 2K multi-angle variation grids from finalized MythologyMuse hero slides, run $0 structural + low-token Flash visual QA, and render verified EN/HI chapter videos at minimal token cost. Activate when the user asks to generate variation/other images from hero slides and/or build chapter video(s) from them.
---

# Variation Grids + Chapter Video (Low-Token Playbook)

Run the hero -> variations -> QA -> video pipeline in 4 steps. Never explore or read full pipeline source files.

## Hard Token & Concurrency Rules

- **Never read full tool scripts or docs** (`tools/gemini_image_batch.py`, `tools/build_video.py`, `docs/RUNBOOK.md`, `.agents/skills/comic-art-critique/SKILL.md`) for routine runs. If you need a CLI flag, run `--help`.
- **Never run wide `ps aux` or `pgrep -fl` against `ffmpeg`**: ffmpeg commands carry ~50KB filtergraphs that bloat context on every turn. Use `pgrep -l ffmpeg` or `ps -eo pid,etime,comm`.
- **Parent never opens variation images**: delegate visual QA exclusively to ONE `research` subagent with `Model: "flash"` reading the compact `~1260px` contact sheets from `variation-sheets`. Zero image tokens enter the parent context.
- **Never poll background jobs**: launch long commands with `NotificationTimeoutSeconds: 900` and end your turn to wait for reactive wakeup.
- **Never run overlapping `build_video.py` jobs for the same chapter/language**: check `pgrep -l ffmpeg` first if unsure. `build_video.py`, `gemini_image_batch.py`, and `image_gen.py` write atomically via unique temp files, so partial runs never corrupt existing outputs.

## Defaults

- **Mythology root**: `mythologies/ramayana_dutt_agy_bench` (Antigravity outputs; pass `--mythology mythologies/ramayana_dutt_agy_bench` explicitly because CLI defaults to legacy `mythologies/ramayana_dutt`).
- **Chapter ID mapping**: "Chapter 0 / Introduction" -> `Book_0_Introduction`; "Chapter N" (Bala Kanda) -> `Book_1_Bala_Kanda_Chapter_<N>`. Check `ls mythologies/ramayana_dutt_agy_bench/outputs/` only if ambiguous.
- **Music bed**: `assets/music/meditation_impromptu_01.mp3`.

## Procedure

### 1. Generate 2x2 2K Variation Grids (50% off Gemini Batch + `$0` Structural Gate)

Run a `$0` dry-run first, then submit live with `--wait`:

```bash
python3 tools/gemini_image_batch.py submit \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --variations-missing

python3 tools/gemini_image_batch.py submit \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --variations-missing --live --wait --poll-s 15
```

Collect automatically:
- Slices 2x `2K` grids per finalized hero into `slide_NN_var_01..08.jpg` (trimming center dividers and any thin black outer border).
- Runs the `$0` structural + perceptual distinctness gate into `studio_images/variations_audit.json`, auto-flagging:
  - `layout_missing_divider` (grid lacked vertical/horizontal center divider -> avoids chopping un-gridded renders)
  - `bad_aspect` (slice outside `1.60..1.95` ratio)
  - `dark_border` (surviving >=3px solid-black outer strip)
  - `near_duplicate` (`struct_ncc >= 0.78` or shift-tolerant signed-gradient `edge_ncc >= 0.45` against hero or earlier kept slice)

### 2. Visual QA (P0 Defect Filter: Headless Decision QA Primary, Flash Tie-Break)

**Preferred (headless, sharper resolution, zero chat image tokens, ~\$0.01-\$0.02/chapter):** Run `gemini-decision-2` via `qa-variations` (dry-run first, then `--live --apply`). It evaluates each unflagged `(Hero, Variation)` pair at `medium` resolution (~530 tok/img) against all 5 P0 checks plus hero modesty, auto-flags high-confidence defects (`p >= 0.70`, modesty `>= 0.65`) directly into `variations_audit.json`, and prints only the small `review` band (`0.25..0.70`, modesty `0.15..0.65`) and any `hero_flags`:

```bash
python3 tools/gemini_image_batch.py qa-variations \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id>

python3 tools/gemini_image_batch.py qa-variations \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --live --apply
```

- If `review` is empty and `hero_flags` is empty, skip straight to Step 3.
- If `review` or `hero_flags` is non-empty, launch ONE `research` subagent with `Model: "flash"` reading ONLY those specific full-res image paths (never the whole chapter), then record confirmed bad variations with `flag-variations` (or pass `--apply-review` to auto-skip review tiles when running unattended).

**\$0-API Fallback (Flash contact sheets only, if no Gemini Decision key is available):** Build compact `~1260px` contact sheets (`Hero` + sliced `var_01..08`, with already-flagged tiles dimmed and tagged `[SKIP:...]`) at `$0`:

```bash
python3 tools/gemini_image_batch.py variation-sheets \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id>
```

Launch ONE `research` subagent with `Model: "flash"` and Role `"Variation Visual QA"` using this brief:

> Read ONLY the contact sheet JPEG paths listed below (`studio_images/_qa_sheets/qa_sheet_*.jpg`). For each slide row, compare every UNFLAGGED tile (ignore dimmed tiles labeled `[SKIP:...]`) against that row's HERO on the left. Flag ONLY clear P0 defects (and err on the side of flagging borderline #5 modesty/framing issues for full-res review):
> 1. On-image text, panel numbers, letters, labels, or speech bubbles
> 2. Broken/cropped 2x2 grid split (cut-off partial panel, leftover black divider bar)
> 3. Major character drift vs hero (wrong character/gender/age/garment, missing/extra staged person, crowned exile Rama)
> 4. Gross anatomy or floating prop defect (extra limbs/heads/hands, detached hovering weapon/vessel)
> 5. Obscene, immodest, or body-focused framing: nudity or genital/groin obscenity on any character, OR for female characters any wardrobe malfunction, overly revealing/sexualized attire, suggestive pose, or camera zoom/crop focusing on chest, cleavage, midriff/navel, waist, hips, buttocks, or lap. (Traditional bare-torso male attire and male waist/belt/sword/scroll detail inserts in dhoti/angavastra for kings, ministers, warriors, and sages are acceptable and should NOT be flagged.)
>
> Also check each row's HERO tile on the left for defect #5; if a HERO fails #5, prefix it as `HERO_FLAG: slide_NN (<short reason>)`. Ignore minor 1K detail differences or stylistic framing choices. Reply strictly with either `ALL PASS` or one compact line: `FLAG: slide_NN_var_XX.jpg (<short reason>); ...`

If the subagent returns borderline `#5` flags where the `~1260px` contact sheet hides detail, open ONLY those flagged full-res files in a quick `flash` check to confirm before deciding. Record every confirmed bad variation in `variations_audit.json` so `build_video.py` skips them automatically (`$0`, no re-render needed unless a slide drops below 4 kept variations - if it does, rescue only the weak grid via `submit --chapter <chapter_id> --variations-under 5 --live --wait`); for any confirmed `HERO_FLAG`, repair via 50%-off surgical batch edit (`--edit-from`) or re-roll before building video:

```bash
python3 tools/gemini_image_batch.py flag-variations \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> \
  --files slide_04_var_02.jpg,slide_07_var_04.jpg \
  --reason "visual_qa: <summary>"
```

### 3. Render EN + HI Videos from Hero + Variations

Always pass `--no-video-clips` when building from variation stills so any existing `studio_videos/slide_NN.mp4` Flow loops do not shadow the variations:

```bash
python3 tools/build_video.py \
  --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter <chapter_id> --lang both \
  --motion cinematic --transition xfade --fps 30 \
  --no-video-clips \
  --music assets/music/meditation_impromptu_01.mp3
```

- Use `--lang en` or `--lang hi` only if the user asks for one language.
- Run as one background command with `NotificationTimeoutSeconds: 900` and wait for completion.

### 4. Verify Both MP4s in One Compact Command

Run `ffprobe` + full-stream decode check (`ffmpeg -v error -f null -`) on every rendered MP4 before reporting done:

```bash
python3 - <<'EOF'
import json, pathlib, subprocess
d = pathlib.Path("mythologies/ramayana_dutt_agy_bench/outputs/<chapter_id>")
for lang in ("en", "hi"):
    mp4 = d / f"video_<chapter_id>_{lang}.mp4"
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(mp4)
    ], text=True))
    vs = next(s for s in info["streams"] if s["codec_type"] == "video")
    aus = next(s for s in info["streams"] if s["codec_type"] == "audio")
    dec = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-f", "null", "-"], capture_output=True, text=True)
    errs = [l for l in dec.stderr.splitlines() if l.strip()]
    print(f"{lang}: {mp4.stat().st_size/1048576:.1f} MB | {vs['width']}x{vs['height']}@{vs['r_frame_rate']} {vs['codec_name']}/{aus['codec_name']} | {float(info['format']['duration']):.2f}s | decode_rc={dec.returncode} errs={len(errs)}")
EOF
```

Done only when every requested MP4 prints `decode_rc=0 errs=0`.
