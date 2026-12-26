---
name: publish-chapter
description: >-
  Publish a finalized MythologyMuse chapter to YouTube (full EN + HI episodes,
  thumbnails, SRT captions, playlists, and discussion Shorts via
  tools/upload_youtube.py) and Spotify for Creators (1080p video episodes using
  the hybrid workflow: agent navigates to the Select a file screen, user picks
  the original 1080p MP4 manually, and agent fills metadata and publishes).
  Activate whenever the user asks to upload or publish a chapter to YouTube,
  YouTube Shorts, or Spotify.
---

# Publish Chapter (YouTube + Spotify for Creators)

Publish finalized MythologyMuse chapter videos (`video_<chapter>_en.mp4`,
`video_<chapter>_hi.mp4`, and `shorts/`) to the **Katha & Clarity** YouTube
channel and both **Spotify for Creators** video podcast feeds.

## Metadata Source of Truth

Always refresh and read from:
`mythologies/ramayana_dutt_agy_bench/outputs/<chapter>/upload_metadata_<chapter>.json`

Never invent titles, descriptions, season numbers, or episode numbers. If
`upload_metadata_<chapter>.json` predates recent channel branding updates,
refresh it first via `tools/upload_youtube.py --refresh-metadata --dry-run`.

---

## 1. YouTube Upload Workflow (`tools/upload_youtube.py`)

Use `tools/upload_youtube.py` (locked to channel `UCJmC5m3zhsBT4eBXbGbM9MA`).

1. **Refresh metadata & preview plan:**
   ```bash
   .venv/bin/python3 tools/upload_youtube.py \
     --mythology mythologies/ramayana_dutt_agy_bench \
     --chapter <chapter> --refresh-metadata --privacy public --dry-run
   ```
2. **Upload full EN + HI episodes first** (attaches `slide_01_final.jpg`, EN/HI
   `.srt` captions, and playlists `PLExCge33_5EE` / `PLDKEEuwF4ywE`):
   ```bash
   .venv/bin/python3 tools/upload_youtube.py \
     --mythology mythologies/ramayana_dutt_agy_bench \
     --chapter <chapter> --privacy public
   ```
3. **Upload Shorts second** (only if requested; skips SRTs since Shorts already
   have burned-in captions, saves 400 quota units per Short, and auto-appends
   the live `Watch full episode: https://youtu.be/...` link):
   ```bash
   .venv/bin/python3 tools/upload_youtube.py \
     --mythology mythologies/ramayana_dutt_agy_bench \
     --chapter <chapter> --shorts-only --no-captions --privacy public
   ```
4. **Verify** `outputs/<chapter>/youtube_uploads_<chapter>.json` and run
   `.venv/bin/python3 tools/upload_youtube.py --list-playlists`.

---

## 2. Spotify for Creators Workflow (Manual 1080p Upload + Agent Metadata)

### Hard Rules

1. **Never re-encode, compress, or downscale `.mp4` files for Spotify.** The
   browser subagent has a 50 MB upload cap, whereas the chapter files are full
   quality 1920x1080 (~400-700 MB). The user always selects and uploads the
   original 1080p `.mp4` manually.
2. **Your job before each upload is to land on the "Select a file" screen.**
   Use the `browser` subagent (`Model: "flash"`) to navigate to the show's new
   episode wizard where the **"Select a file"** button is visible on screen,
   then stop without triggering the OS file picker.
3. **Never reload or navigate away while a video is uploading.** Wait on the
   episode wizard until upload reaches 100% ("Preview ready!") and the episode
   is confirmed `Published` before moving to the next show.
4. **Reuse the same browser subagent** via `send_message` across EN -> HI steps
   so it stays on the active logged-in tab. Do not kill the browser subagent
   between handoffs.

### Show URLs

- **English (`Katha & Clarity (English)`):**
  - Dashboard: `https://creators.spotify.com/home/show/2qUuwefSSxEKBKS0CiKAEl`
  - Upload wizard: `https://creators.spotify.com/pod/show/2qUuwefSSxEKBKS0CiKAEl/episode/wizard`
- **Hindi (`Katha & Clarity (हिंदी)`):**
  - Dashboard: `https://creators.spotify.com/home/show/3QkjOXMwNR3otDS2POu7UD`
  - Upload wizard: `https://creators.spotify.com/pod/show/3QkjOXMwNR3otDS2POu7UD/episode/wizard`

### Step-by-Step Handoff

1. **Refresh & read Spotify metadata** from `upload_metadata_<chapter>.json`
   (`data["spotify"]["episodes"]["en"]` and `["hi"]`).
2. **Bring the user to the English "Select a file" screen:**
   - Delegate to the `browser` subagent to open `2qUuwefSSxEKBKS0CiKAEl`, click
     **New episode** (or open `.../episode/wizard`), confirm the **"Select a
     file"** button is visible, and stop without clicking the file picker.
   - Reply with a clickable `file://` link to
     `video_<chapter>_en.mp4` and ask the user to select it and reply once
     upload starts.
3. **Fill & publish English, then park on Hindi "Select a file":**
   - Once the user confirms ("done"), send a message to the same browser
     subagent to fill all English fields verbatim on the open wizard tab:
     - **Title** and **Description** (verbatim from JSON)
     - **Season number** and **Episode number** (from JSON)
     - **Episode type:** `Full`
     - **18+ audience:** `No`, **Explicit content:** `No`, **Promotional content:** `No`
     - Keep show-level cover art and **Publish date:** `Now`
   - Click **Next**, wait until upload reaches 100% / "Preview ready!", click
     **Publish**, and confirm `Published` in the modal / Episodes list.
   - Only after English is confirmed `Published`, navigate to
     `https://creators.spotify.com/home/show/3QkjOXMwNR3otDS2POu7UD`, click
     **New episode**, confirm the Hindi **"Select a file"** button is visible,
     and stop without clicking the file picker.
   - Reply with the published English episode ID/URL and a clickable `file://`
     link to `video_<chapter>_hi.mp4`.
4. **Fill & publish Hindi:**
   - Once the user confirms ("done"), send a message to the same browser
     subagent to fill all Hindi fields verbatim on the open wizard tab, wait
     for 100% / "Preview ready!", click **Publish**, and verify `Published`.
   - Report both published episode IDs, durations, and Spotify details URLs.
