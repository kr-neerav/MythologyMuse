# Katha & Clarity - Multi-Platform Channel & Podcast Setup Guide

Paste-ready launch pack for **YouTube**, **YouTube Music**, **Spotify**, **Amazon Music (+ Audible)**, and **Apple Podcasts** using the **Separate Feed** architecture (two monolingual podcast shows under one Spotify for Creators login; one bilingual YouTube channel with separate Podcast Playlists).

---

## 1. Brand Identity

- **Channel / Umbrella Name:** `Katha & Clarity`
- **Handle:** `@KathaAndClarity` (claimed: `https://www.youtube.com/@KathaAndClarity`)
- **YouTube Channel URL:** `https://www.youtube.com/channel/UCJmC5m3zhsBT4eBXbGbM9MA` (Brand Account under `kr.neerav@gmail.com`)
- **Tagline (EN):** `Ancient epics, modern truth. Chapter-by-chapter mythology narrated by Kavya, paired with reflections for everyday life.`
- **Tagline (HI):** `पौराणिक कथाएँ और आज का सच। काव्या की आवाज़ में अध्याय-दर-अध्याय महाकाव्य और आज के जीवन से जुड़ा चिंतन।`
- **Narrator / Author:** `Kavya` (or `Katha & Clarity`)
- **Primary Category:** `Education` (YouTube) / `Society & Culture` or `Education` (Podcast apps; works across Ramayana plus future mythologies)
- **Audience / Rating:** General, not made for kids (`explicit: false`)

### Brand Artwork (Under `assets/show_art/`)
- **YouTube Profile Picture (800x800+):** `assets/show_art/youtube_channel_avatar.jpg` (existing mythology-agnostic diya + scroll icon)
- **YouTube Channel Banner (2560x1440):** `assets/show_art/katha_and_clarity_youtube_banner_2560x1440.jpg`
- **Podcast Cover - English Feed (3000x3000, ~755 KB progressive RGB JPEG):** `assets/show_art/katha_and_clarity_cover_en_3000.jpg`
- **Podcast Cover - Hindi Feed (3000x3000, ~750 KB progressive RGB JPEG):** `assets/show_art/katha_and_clarity_cover_hi_3000.jpg`

---

## 2. Distribution Flow (2 Uploads Per Chapter -> 6+ Platforms)

```text
Chapter outputs (video_<ch>_en.mp4, video_<ch>_hi.mp4, .srt)
  |
  +---> 1. YouTube Studio (upload EN & HI .mp4 natively)
  |        -> Add to official YouTube "Podcast" Playlists (EN and HI)
  |        -> Surfaces with full video on YouTube + YouTube Music
  |
  +---> 2. Spotify for Creators (FREE host; one login, TWO shows)
           -> Show 1: Katha & Clarity (English) -> upload video_<ch>_en.mp4
           -> Show 2: Katha & Clarity (हिंदी)   -> upload video_<ch>_hi.mp4
           -> Spotify serves full video + background audio
           -> Auto-generated RSS feeds (one per show) sync audio to:
                - Amazon Music + Audible (submit both RSS URLs once)
                - Apple Podcasts + Pocket Casts + Overcast (submit both RSS URLs once)
```

**Important rules:**
1. **Do NOT connect your RSS feed to YouTube Studio.** YouTube RSS ingestion converts episodes into static cover-art videos instead of your animated `.mp4` chapters.
2. **Upload `.mp4` directly to Spotify for Creators** (not `.wav`). Spotify displays video natively and extracts the audio track into your RSS feed automatically for Amazon Music and Apple Podcasts.
3. **Use a dedicated public contact email** (e.g. `kathaandclarity@gmail.com`) in Spotify RSS settings. Amazon Music and Apple Podcasts send ownership verification codes there.

---

## 3. YouTube Channel Setup (`studio.youtube.com`)

1. Create a **YouTube Brand Account** named `Katha & Clarity`.
2. Open **YouTube Studio -> Customization -> Profile**:
   - **Name:** `Katha & Clarity`
   - **Handle:** `@KathaAndClarity`
   - **Picture:** upload `assets/show_art/youtube_channel_avatar.jpg`
   - **Banner image:** upload `assets/show_art/katha_and_clarity_youtube_banner_2560x1440.jpg`
   - **Description (997/1000 chars - published verbatim):**

```text
Ancient epics, told chapter by chapter and connected to today's decisions, relationships, and work.

Welcome to Katha & Clarity - Mythic Tales & Today's Truth. Narrated by Kavya, every episode has two parts:
1. The Tale: Faithful chapter-by-chapter storytelling from classical texts, simplified for modern listeners.
2. The Reflection: Grounded questions connecting the chapter's choices to everyday life.

Every chapter is published in English and Hindi in separate playlists, plus one-minute daily reflection Shorts.

Starting Series: Valmiki's Ramayana (Manmatha Nath Dutt's prose translation), with more Indian and world mythologies to follow.

---

Katha & Clarity में आपका स्वागत है - पौराणिक कथाएँ और आज का सच।
काव्या की आवाज़ में हर कड़ी दो भागों में है: पहले मूल ग्रंथों पर आधारित सरल हिंदी में कथा, फिर चिंतन-प्रश्न जो कहानी को आज के निर्णयों, रिश्तों और जीवन से जोड़ते हैं।
रामायण पहली श्रृंखला है; आगे अन्य महाकाव्य व कथाएँ भी जुड़ेंगी। अंग्रेज़ी व हिंदी कड़ियाँ अलग प्लेलिस्ट में हैं।
```

3. Open **Settings -> Channel -> Basic info -> Keywords** and paste:
```text
katha and clarity, mythology podcast, ramayana, valmiki ramayana, indian mythology, hindu mythology, dharma, storytelling, ramayan katha, hindi mythology podcast, english mythology podcast, ancient epics, life lessons, kavya narration
```

4. **2 Ramayana Playlists** (created Public; verify phone number in Settings -> Channel -> Feature eligibility -> Intermediate features, then click `... -> Set as podcast` on each to surface on **YouTube Music**):
   - `Ramayana - Katha & Clarity (English)` (`https://www.youtube.com/playlist?list=PLExCge33_5EE`, cover: `assets/show_art/katha_and_clarity_cover_en_3000.jpg`)
   - `रामायण - Katha & Clarity (हिंदी)` (`https://www.youtube.com/playlist?list=PLDKEEuwF4ywE`, cover: `assets/show_art/katha_and_clarity_cover_hi_3000.jpg`)
5. **2 Regular Playlists** for Shorts (created Public):
   - `Ramayana Shorts - Katha & Clarity (English)` (`https://www.youtube.com/playlist?list=PLEPnfFFR7kOs`)
   - `रामायण शॉर्ट्स - Katha & Clarity (हिंदी)` (`https://www.youtube.com/playlist?list=PLFSZ-JJEMwoI`)

---

## 4. Spotify for Creators Setup (`creators.spotify.com`)

Sign in with one account and create **two separate shows**.

### Show 1: English Feed (Live + RSS Active)
- **Dashboard URL:** `https://creators.spotify.com/home/show/2qUuwefSSxEKBKS0CiKAEl`
- **Public Spotify URL:** `https://open.spotify.com/show/2qUuwefSSxEKBKS0CiKAEl`
- **RSS Feed URL (`RSS_EN`):** `https://anchor.fm/s/11bdfab44/podcast/rss`
- **RSS Contact Email:** `kr.neerav@gmail.com` (enabled in RSS for Amazon/Apple verification)
- **Episode 0 Live:** `Introduction - Beginning the Ramayana Journey` (Video, 07:41, ID `7kYrgQDab00zqCom1uqa6i`)
- **Podcast Name:** `Katha & Clarity (English)`
- **Author:** `Katha & Clarity (Narrated by Kavya)`
- **Language:** `English`
- **Primary Category:** `Education` (or `Society & Culture` -> `Philosophy`)
- **Explicit Content:** `No`
- **Cover Art:** `assets/show_art/katha_and_clarity_cover_en_3000.jpg`
- **Show Description (paste verbatim):**

```text
Katha & Clarity brings classical epics to life chapter by chapter, narrated by Kavya.

Each episode has two parts: first, a clear and faithful telling of the story; second, practical reflections that connect ancient dilemmas to modern decisions, leadership, and relationships.

We begin with Valmiki's Ramayana (adapted from Manmatha Nath Dutt's prose translation with structure and sequence preserved in clear modern English), with additional mythologies joining in future seasons.

Looking for the Hindi edition? Search "Katha & Clarity (हिंदी)" on this platform.
```

- **First Episode Upload:** Upload `video_Book_0_Introduction_en.mp4` (or `video_Book_1_Bala_Kanda_Chapter_1_en.mp4`) using the `SPOTIFY — ENGLISH` block in `upload_copy_<chapter>.txt`.
- **Enable RSS:** Go to **Settings -> Availability**, enable the **RSS feed**, enter your public contact email, and copy `RSS_EN`.

### Show 2: Hindi Feed (Live + RSS Active)
- **Dashboard URL:** `https://creators.spotify.com/home/show/3QkjOXMwNR3otDS2POu7UD`
- **Public Spotify URL:** `https://open.spotify.com/show/3QkjOXMwNR3otDS2POu7UD`
- **RSS Feed URL (`RSS_HI`):** `https://anchor.fm/s/11bdfb058/podcast/rss`
- **RSS Contact Email:** `kr.neerav@gmail.com` (enabled in RSS for Amazon/Apple verification)
- **Episode 0 Live:** `परिचय - रामायण यात्रा का शुभारंभ` (Video, 08:13, ID `7ENbbCZPUKRXoySo9r5GGq`)
- **Podcast Name:** `Katha & Clarity (हिंदी)`
- **Author:** `Katha & Clarity (कथा: काव्या)`
- **Language:** `Hindi`
- **Primary Category:** `Education` (or `Society & Culture` -> `Philosophy`)
- **Explicit Content:** `No`
- **Cover Art:** `assets/show_art/katha_and_clarity_cover_hi_3000.jpg`
- **Show Description (paste verbatim):**

```text
Katha & Clarity (हिंदी): पौराणिक कथाएँ और आज का सच - काव्या की आवाज़ में अध्याय-दर-अध्याय महाकाव्य और जीवन-चिंतन।

हर कड़ी दो भागों में है: पहले मूल ग्रंथ के क्रम और संरचना के साथ सरल-आधुनिक हिंदी में कथा, और फिर ऐसे चिंतन-प्रश्न जो उस अध्याय को आज के निर्णयों, संबंधों और कार्यक्षेत्र से जोड़ते हैं।

हमारी पहली श्रृंखला वाल्मीकि रामायण (मनमथा नाथ दत्त के गद्य-अनुवाद पर आधारित) है, जिसके बाद अन्य पौराणिक ग्रंथ और महाकाव्य जुड़ेंगे।

अंग्रेज़ी संस्करण के लिए इसी प्लेटफ़ॉर्म पर "Katha & Clarity (English)" खोजें।
```

- **First Episode Upload:** Upload `video_Book_0_Introduction_hi.mp4` (or `video_Book_1_Bala_Kanda_Chapter_1_hi.mp4`) using the `SPOTIFY — HINDI` block in `upload_copy_<chapter>.txt`.
- **Enable RSS:** Go to **Settings -> Availability**, enable the **RSS feed**, enter your public contact email, and copy `RSS_HI`.

### Per-Chapter 1080p Upload Workflow (Manual File Pick + Agent Metadata)
Do **not** re-encode or compress chapter `.mp4` files to fit browser upload size caps. Upload the original full-quality 1920x1080 `.mp4` files directly using this handoff:

1. **Agent opens EN Select a file screen:** Navigate to `https://creators.spotify.com/home/show/2qUuwefSSxEKBKS0CiKAEl` -> **New episode** (`.../pod/show/2qUuwefSSxEKBKS0CiKAEl/episode/wizard`) and stop on the **Select a file** screen without triggering the OS file picker.
2. **User picks EN 1080p file manually:** Select `video_<chapter>_en.mp4` and confirm upload has started.
3. **Agent fills EN metadata, publishes, and opens HI Select a file screen:** Fill Title, Description, Season, Episode, Type (`Full`), Explicit (`No`), and Promotional (`No`) verbatim from `upload_metadata_<chapter>.json`, wait for 100% upload / preview ready, click **Publish**, verify `Published`, and then navigate to `https://creators.spotify.com/home/show/3QkjOXMwNR3otDS2POu7UD` -> **New episode** (`.../pod/show/3QkjOXMwNR3otDS2POu7UD/episode/wizard`) and stop on **Select a file**.
4. **User picks HI 1080p file manually:** Select `video_<chapter>_hi.mp4` and confirm upload has started.
5. **Agent fills HI metadata and publishes:** Fill Hindi metadata verbatim from `upload_metadata_<chapter>.json`, wait for 100% upload / preview ready, click **Publish**, and verify `Published`.

---

## 5. Amazon Music (+ Audible) Submission (`podcasters.amazon.com`)

1. Sign in at `https://podcasters.amazon.com/`.
2. Click **Add or Claim Your Podcast**.
3. Paste **`RSS_EN`**, choose your country, and click Submit.
4. Retrieve the 8-digit verification code sent to your RSS contact email and paste it to confirm ownership.
5. Repeat steps 2-4 with **`RSS_HI`**.
6. Wait 24-48 hours for approval. Both shows appear automatically on **Amazon Music** and **Audible**, and sync every new episode published on Spotify.

---

## 6. Apple Podcasts Submission (`podcastsconnect.apple.com`)

1. Sign in at `https://podcastsconnect.apple.com/` with an Apple ID.
2. Click **+** -> **New Show** -> **Add a show with an RSS feed**.
3. Paste **`RSS_EN`**, click **Validate**, then **Submit for Review**.
4. Repeat with **`RSS_HI`**.
5. Once live, Overcast, Pocket Casts, and other podcast directories index both feeds automatically.

---

## 7. Hands-Free YouTube API Uploader (`tools/upload_youtube.py`)

Use `tools/upload_youtube.py` to upload full chapters (250 MB+ `.mp4`), custom thumbnails, timed `.srt` captions, and Shorts in one command with no browser or 50 MB limits.

### One-Time OAuth Setup (~3 Minutes)
1. Open `https://console.cloud.google.com/` and create/select a project (e.g., `Katha-and-Clarity`).
2. Go to **APIs & Services -> Library** -> enable **YouTube Data API v3**.
3. Go to **APIs & Services -> OAuth consent screen** -> **External** -> keep in **Testing** -> add `kr.neerav@gmail.com` under **Test users**.
4. Go to **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID -> Desktop app** -> download the JSON file and save it in the repo root as `.youtube_client_secrets.json` (gitignored).
5. Authorize once (pick the **Katha & Clarity** Brand Account on the Google chooser; the script locks to `UCJmC5m3zhsBT4eBXbGbM9MA` so it never uploads to your personal channel):
   ```bash
   .venv/bin/python3 tools/upload_youtube.py --auth-only
   ```

### Common Commands
```bash
# 1) Preview plan & API quota cost (no OAuth/network)
.venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter Book_1_Bala_Kanda_Chapter_1 --refresh-metadata --dry-run

# 2) Upload full EN + HI videos + thumbnails + SRTs + Podcast playlists
.venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter Book_1_Bala_Kanda_Chapter_1 --refresh-metadata --auto-srt --privacy private

# 3) Also upload all chapter Shorts (automatically links full episode URLs)
.venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter Book_1_Bala_Kanda_Chapter_1 --shorts --privacy private

# 4) Backfill thumbnail + SRT captions onto the already-published Book_0_Introduction videos
.venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter Book_0_Introduction --lang en --attach-only --video-id KArfW42C2Rw --no-playlist
.venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
  --chapter Book_0_Introduction --lang hi --attach-only --video-id 2BSDOh_YL5w --no-playlist
```

**Important YouTube API caveats:**
- **Daily free quota:** Default YouTube Data API v3 quota is `10,000` units/day. Each full video + thumbnail + SRT + playlist takes `~2,100` units (`~4` full videos = `2` full EN+HI chapters/day; Shorts take `~1,650–2,050` units each).
- **Unverified OAuth app privacy lock:** Until a Google Cloud OAuth project completes Google's free YouTube API audit, API-uploaded videos are forced to `private` on YouTube regardless of `--privacy public`. You can flip uploaded videos from Private to Public in 1 click inside YouTube Studio (or request the free audit for your own channel).

---

## 8. Scaling to Future Mythologies

When adding a second mythology (e.g., Mahabharata, Puranas, Greek/Norse epics):
- **YouTube:** Keep the same `Katha & Clarity` channel. Create two new **Podcast Playlists** (`Mahabharata - Katha & Clarity (English)` and `महाभारत - Katha & Clarity (हिंदी)`).
- **Spotify / Amazon / Apple:** Keep the same two feeds (`Katha & Clarity (English)` and `Katha & Clarity (हिंदी)`), and start each new mythology as a clearly prefixed title or next Season number, OR spin out a dedicated show only if a new mythology targets a completely different audience.
