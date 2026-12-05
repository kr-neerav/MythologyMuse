---
name: flow-loop-prompts
description: >-
  Generate 8-second start=end seamless loop prompts and a 1-click HTML copy
  sheet for Google Flow (Frames to Video) by visually inspecting every
  finalized slide image in one or more MythologyMuse chapters. Activate when
  the user asks for Google Flow loop prompts, animated slide prompts, or
  cinemagraph prompts for a chapter or batch of chapters.
---

# Google Flow Seamless Loop Prompts

Produce copy-paste Google Flow (`Frames to Video`, Start Frame = End Frame)
prompts and an interactive HTML copy sheet for one or more finalized
MythologyMuse chapters. One clip set per chapter loops automatically to drive
both English and Hindi audio builds.

## Hard Rules

1. **Inspect every slide image directly.** Read every `studio_images/slide_*_final.jpg`
   with `read_file` in batches of 4-5 images before writing its prompt. Never
   write a prompt from `muse_prompt` or `comic_storyboard` alone: renders often
   swap left/right hands, drop secondary props, or change framing.
2. **One clip per unique slide.** When `av_mapping_<chapter>.json` reuses the
   same slide across multiple chunks, generate ONE loop prompt for that unique
   slide and use its total chapter hold duration to choose the motion tier.
3. **Isolate multi-chapter batches.**
   - **1 chapter:** Run directly in the current conversation.
   - **2+ chapters:** Launch one `self` subagent per chapter in parallel so
     image reads stay isolated per chapter and do not bloat the parent chat.
     Give each subagent the exact chapter directory and instruct it to follow
     this `SKILL.md` through the `render` validation step.
4. **Flag embedded text.** If any inspected slide contains visible on-image
   text (title card, banner, Q&A box), add `- **Text Risk:** Yes - <what text appears>`
   so the HTML sheet flags it as a Veo text-warping risk before credits are spent.

## Standardized Google Flow Settings

- **Mode:** `Video -> Frames to Video` (First Frame + Last Frame)
- **Start Frame AND End Frame:** Same `studio_images/slide_XX_final.jpg` in both slots
- **Duration:** `8s` (single-pass maximum; do not use Flow `Extend`, which breaks Frame-0 loop lock)
- **Aspect Ratio:** `16:9` widescreen
- **Audio:** Ignore or mute Flow-generated audio (replaced by Gemini TTS WAVs + music bed)
- **Export Naming:** `studio_videos/slide_XX.mp4` under the chapter directory

## Execution Steps

### 1. Inspect chapter timing and unique slides

Run the helper script [flow_loop_tools.py](./scripts/flow_loop_tools.py):

```bash
python3 .agents/skills/flow-loop-prompts/scripts/flow_loop_tools.py inspect \
  --chapter <canonical_chapter_id> \
  [--mythology mythologies/ramayana_dutt_agy_bench]
```

Check the JSON output:
- Confirm `missing_images` is empty (stop and report if finalized slides are missing).
- Note each slide's `en_hold_s`, `hi_hold_s`, `en_loops`, `hi_loops`, `motion_tier`, `emotions`, and `narration_summary_en`.

### 2. View every finalized slide image

Call `read_file` on each `studio_images/slide_XX_final.jpg` in batches of 4-5
slides. For each image, record only what is actually visible:
- Lighting and time of day (dusk diyas, morning sunbeams, starry sky, twilight pond).
- Natural cyclic motion anchors already in the frame (diya flames, water ripples, drifting mist, swaying foliage/vines, fluttering scarf/hair, rising teacup steam, dust motes, twinkling stars, drifting clouds, fire/smoke).
- Exact character pose, gaze direction, and which hand (character's left vs right) holds each prop.
- Whether any embedded text appears on the image.

### 3. Write `flow_loop_prompts_<chapter>.md`

Create `<chapter_dir>/flow_loop_prompts_<chapter>.md` with a brief settings
header, an overview table, and one section per unique slide in `av_mapping`
order using this exact section contract (parsed by `flow_loop_tools.py render`):

```markdown
## Slide 01 - <Slide Title>
- **Image (Start & End Frame):** `studio_images/slide_01_final.jpg`
- **Save Output As:** `studio_videos/slide_01.mp4`
- **Duration:** `8s` (EN 28.5s / HI 32.4s -> ~3.6-4.0 loops)
- **Narration Mood:** `<emotion>` <short mood/beat note>
- **Text Risk:** No
```text
<single-paragraph 80-130 word Google Flow prompt>
```
```

(For `ultra-calm` slides, append `*(Discussion - Ultra-Calm)*` or `*(Long Hold - Ultra-Calm)*` to the heading and use `Discussion Mood:` when the slide is a discussion insight.)

#### Motion Writing Rules

- **Explicit image anchor + key animation phrase:** Always start with `Animate this image as a lively, seamless 8-second loop using this exact image as both the first and last frame on a steady locked-off camera.` (`ambient`) or `Animate this image as a calm, lifelike 8-second loop using this exact image as both the first and last frame on a steady locked-off camera.` (`ultra-calm`). Zero pan, tilt, or zoom.
- **Avoid Veo freeze phrases:** Never put `ultra-calm`, `deeply still`, `almost imperceptibly`, `whisper-light`, or `zero gestures` inside the prompt text itself; those stack with Start=End Frame locking and make Veo produce near-static output.
- **Describe ONLY the motion (no scene re-description):** Do not re-describe architecture, clothing, or art style from scratch (which triggers Text-to-Video regeneration in Google Flow). Keep prompts focused (~85-115 words) on what moves and how it returns cleanly.
- **`ambient` tier (narration, hold <= 45s, ~2-5 loops):** Clearly visible environmental physics (dancing flames, flowing rivers, rushing waterfalls, fluttering flags/garlands, swaying foliage, drifting petals/embers) plus natural, returnable character micro-actions (gentle head nods, slight gaze shifts, slight hand/weapon/prop adjustment that glides smoothly back to Frame 0).
- **`ultra-calm` tier (`discussion`/`insight` or total hold > 45s, ~6-10 loops):** Calm, lifelike cinemagraph pacing. Give environmental elements clear continuous motion (flickering diya light, flowing water ripples, rising steam, swaying vines, shifting dappled light) and give characters warm, understated returnable presence (natural breathing, soft blinks, subtle thoughtful head tilt or tiny pen/palm micro-motion that glides smoothly back without big jarring gestures).
- **Silent lip-sync guardrail:** Always specify closed mouths with no talking lip-sync (voiceover plays separately in EN and HI).
- **Clean loop ending:** End every prompt by returning smoothly to the exact first frame.
- **No placeholders or ungrounded props:** Never include `TODO`, `<...>`, or objects/fires not present in the inspected JPEG.

### 4. Validate and render the 1-click HTML sheet

Run:

```bash
python3 .agents/skills/flow-loop-prompts/scripts/flow_loop_tools.py render \
  --chapter <canonical_chapter_id> \
  [--mythology mythologies/ramayana_dutt_agy_bench]
```

Exit code `0` confirms:
- Every unique slide in `av_mapping_<chapter>.json` has a matching section and prompt.
- No duplicate slides, no missing image files on disk, no placeholder tokens.
- `<chapter_dir>/flow_loop_sheet_<chapter>.html` is generated with thumbnails, exact paths, badges, 1-click Copy buttons, and a live `generated` progress counter.

If `render` exits `1`, fix the reported validation errors in `flow_loop_prompts_<chapter>.md` and re-run until it exits `0`.

## Standalone CLI Alternative

For terminal-driven generation outside chat (using Gemini vision directly on
every `slide_XX_final.jpg`), run:

```bash
python3 tools/flow_loop_prompts.py --list
python3 tools/flow_loop_prompts.py --chapter 1
python3 tools/flow_loop_prompts.py --chapter 1-3
python3 tools/flow_loop_prompts.py --chapter 0 --render-only
```

## Final Report

Return clickable `file://` links to:
- `flow_loop_sheet_<chapter>.html`
- `flow_loop_prompts_<chapter>.md`

Include a compact summary: unique slide count, ambient vs ultra-calm split, any slides flagged for `Text Risk`, and expected `studio_videos/slide_XX.mp4` save paths.
