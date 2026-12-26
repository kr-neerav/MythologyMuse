#!/usr/bin/env python3
"""MythologyMuse - YouTube Data API v3 hands-free uploader.

Uploads full chapter videos (EN + HI), custom thumbnails, timed SRT captions,
and discussion YouTube Shorts directly from a chapter's
``upload_metadata_<chapter>.json`` with zero browser limits or 50 MB caps.

Features:
  - Resumable 8 MB chunked uploads with automatic transient-error retries
  - Channel-lock guard: refuses to upload unless authenticated to the expected
    channel ID (default: Katha & Clarity ``UCJmC5m3zhsBT4eBXbGbM9MA``)
  - Idempotent per-chapter state in ``outputs/<chapter>/youtube_uploads_<chapter>.json``
    so re-runs never double-upload and cleanly resume missed thumbnails/SRTs/playlists
  - Automatic metadata refresh (``--refresh-metadata``) and SRT export (``--auto-srt``)
  - Backfill mode (``--attach-only --video-id <ID>``) to attach thumbnails,
    SRTs, or playlists to videos already uploaded in YouTube Studio
  - ``--dry-run`` prints full upload plan + YouTube API quota estimate without OAuth

One-time setup (Google Cloud Console):
  1. Enable "YouTube Data API v3" in a Google Cloud project.
  2. Configure OAuth Consent Screen (External -> Testing -> add your email as Test User).
  3. Create Credentials -> OAuth client ID -> Desktop app -> download JSON to:
       .youtube_client_secrets.json  (gitignored in repo root)
  4. Authorize once and verify channel lock:
       .venv/bin/python3 tools/upload_youtube.py --auth-only

Examples:
  # Preview upload plan & quota cost (no network, no OAuth)
  .venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
      --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run

  # Upload full EN + HI videos + thumbnails + SRTs + Podcast playlists (as private)
  .venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
      --chapter Book_1_Bala_Kanda_Chapter_1 --privacy private

  # Upload full videos + all Shorts, scheduled for public release
  .venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
      --chapter Book_1_Bala_Kanda_Chapter_1 --shorts --publish-at 2026-12-27T14:00:00Z

  # Backfill thumbnail + SRT onto an already-uploaded video (e.g. Book_0_Introduction)
  .venv/bin/python3 tools/upload_youtube.py --mythology mythologies/ramayana_dutt_agy_bench \
      --chapter Book_0_Introduction --lang en --attach-only --video-id KArfW42C2Rw
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import metadata_stage as _ms  # noqa: E402
from muse_client import assert_inside, resolve_mythology_root  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

# Katha & Clarity defaults (overridable via .env or CLI flags)
DEFAULT_CHANNEL_ID = "UCJmC5m3zhsBT4eBXbGbM9MA"
DEFAULT_PLAYLISTS = {
    "en": "PLExCge33_5EE",          # Ramayana - Katha & Clarity (English)
    "hi": "PLDKEEuwF4ywE",          # रामायण - Katha & Clarity (हिंदी)
    "shorts_en": "PLEPnfFFR7kOs",   # Ramayana Shorts - Katha & Clarity (English)
    "shorts_hi": "PLFSZ-JJEMwoI",   # रामायण शॉर्ट्स - Katha & Clarity (हिंदी)
}

CATEGORY_IDS = {
    "Film & Animation": "1",
    "Autos & Vehicles": "2",
    "Music": "10",
    "Pets & Animals": "15",
    "Sports": "17",
    "Travel & Events": "19",
    "Gaming": "20",
    "People & Blogs": "22",
    "Comedy": "23",
    "Entertainment": "24",
    "News & Politics": "25",
    "Howto & Style": "26",
    "Education": "27",
    "Science & Technology": "28",
    "Nonprofits & Activism": "29",
}

CAPTION_NAMES = {"en": "English", "hi": "Hindi"}

# YouTube Data API v3 quota unit costs (default daily free quota = 10,000 units)
QUOTA_VIDEO_INSERT = 1600
QUOTA_THUMBNAIL_SET = 50
QUOTA_CAPTION_INSERT = 400
QUOTA_PLAYLIST_INSERT = 50
DEFAULT_DAILY_QUOTA = 10000

CHUNK_SIZE_BYTES = 8 * 1024 * 1024  # 8 MB resumable chunks
MAX_THUMBNAIL_BYTES = 2_000_000
RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
MAX_RETRIES = 6


def _load_dotenv(env_path: Path | None = None) -> None:
    """Load key=value pairs from repo .env without overriding real env vars."""
    p = env_path or (REPO_ROOT / ".env")
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _env_or(key: str, default: str) -> str:
    val = os.environ.get(key, "").strip()
    return val if val else default


def _file_sha256_head(path: Path, nbytes: int = 1024 * 1024) -> str:
    """Fast fingerprint (size + sha256 of first 1 MiB) for idempotency."""
    h = hashlib.sha256()
    st = path.stat()
    h.update(f"{st.st_size}:".encode("utf-8"))
    with path.open("rb") as f:
        h.update(f.read(nbytes))
    return h.hexdigest()[:24]


def _human_size(nbytes: int) -> str:
    if nbytes >= 1024 * 1024 * 1024:
        return f"{nbytes / (1024**3):.2f} GB"
    if nbytes >= 1024 * 1024:
        return f"{nbytes / (1024**2):.1f} MB"
    if nbytes >= 1024:
        return f"{nbytes / 1024:.1f} KB"
    return f"{nbytes} B"


def _state_path(chapter_dir: Path, chapter: str) -> Path:
    return chapter_dir / f"youtube_uploads_{chapter}.json"


def load_upload_state(chapter_dir: Path, chapter: str) -> dict[str, Any]:
    p = _state_path(chapter_dir, chapter)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("chapter", chapter)
                data.setdefault("items", {})
                return data
        except Exception:
            pass
    return {"chapter": chapter, "channel_id": "", "items": {}}


def save_upload_state(chapter_dir: Path, chapter: str, state: dict[str, Any]) -> Path:
    p = _state_path(chapter_dir, chapter)
    state["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    p.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def resolve_thumbnail(
    chapter_dir: Path,
    chapter: str,
    lang: str,
    explicit: str = "",
) -> Path | None:
    """Find best custom thumbnail for a full chapter video."""
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise SystemExit(f"thumbnail not found: {p}")
        return p
    candidates = [
        chapter_dir / f"thumbnail_{chapter}_{lang}.jpg",
        chapter_dir / f"thumbnail_{chapter}_{lang}.png",
        chapter_dir / f"thumbnail_{chapter}.jpg",
        chapter_dir / f"thumbnail_{chapter}.png",
        chapter_dir / "studio_images" / "slide_01_final.jpg",
        chapter_dir / "studio_images" / "slide_01_final.png",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def prepare_thumbnail_for_upload(src: Path, tmp_dir: Path) -> Path:
    """Ensure thumbnail fits YouTube's 2 MB JPEG/PNG limit without altering src."""
    if src.stat().st_size <= MAX_THUMBNAIL_BYTES and src.suffix.lower() in {".jpg", ".jpeg", ".png"}:
        return src
    try:
        from PIL import Image
    except ImportError as exc:
        raise SystemExit(
            f"thumbnail {src} is {_human_size(src.stat().st_size)} (>2 MB) and Pillow is missing: {exc}"
        )
    im = Image.open(src).convert("RGB")
    if im.width > 1920 or im.height > 1080:
        im.thumbnail((1920, 1080), Image.Resampling.LANCZOS)
    out = tmp_dir / f"{src.stem}_yt_thumb.jpg"
    for q in (90, 82, 74, 65):
        im.save(out, "JPEG", quality=q, optimize=True, progressive=True)
        if out.stat().st_size <= MAX_THUMBNAIL_BYTES:
            return out
    return out


def resolve_playlist_map(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """Build playlist ID map from defaults -> .env -> explicit CLI overrides."""
    pmap = {
        "en": _env_or("YOUTUBE_PLAYLIST_EN", DEFAULT_PLAYLISTS["en"]),
        "hi": _env_or("YOUTUBE_PLAYLIST_HI", DEFAULT_PLAYLISTS["hi"]),
        "shorts_en": _env_or("YOUTUBE_PLAYLIST_SHORTS_EN", DEFAULT_PLAYLISTS["shorts_en"]),
        "shorts_hi": _env_or("YOUTUBE_PLAYLIST_SHORTS_HI", DEFAULT_PLAYLISTS["shorts_hi"]),
    }
    for k, v in (overrides or {}).items():
        if v is not None and v != "":
            pmap[k] = v.strip()
    return pmap


def _validate_publish_at(publish_at: str) -> str:
    if not publish_at:
        return ""
    raw = publish_at.strip()
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(
            f"invalid --publish-at timestamp {publish_at!r}; use ISO-8601 UTC like 2026-12-27T14:00:00Z"
        )
    if parsed.tzinfo is None:
        raise SystemExit("--publish-at must include timezone (e.g. Z or +05:30)")
    return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_video_body(item: dict[str, Any]) -> dict[str, Any]:
    """Construct the YouTube Data API v3 `videos.insert` JSON body."""
    cat_id = CATEGORY_IDS.get(item.get("category", "Education"), "27")
    status: dict[str, Any] = {
        "privacyStatus": item["privacy"],
        "selfDeclaredMadeForKids": False,
    }
    if item.get("publish_at"):
        # YouTube requires privacyStatus='private' when publishAt is set.
        status["privacyStatus"] = "private"
        status["publishAt"] = item["publish_at"]

    snippet: dict[str, Any] = {
        "title": item["title"],
        "description": item["description"],
        "tags": item.get("tags") or [],
        "categoryId": cat_id,
        "defaultLanguage": item["language"],
        "defaultAudioLanguage": item["language"],
    }
    return {"snippet": snippet, "status": status}


def _ensure_chapter_srts(myth_root: Path, chapter: str) -> None:
    """Export pause-snapped EN/HI SRTs if variation_plan exists."""
    cmd = [
        sys.executable,
        str(REPO_ROOT / "tools" / "variation_plan_stage.py"),
        "--mythology", str(myth_root),
        "--chapter", chapter,
        "--export-srt",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(
            f"[warn] --auto-srt failed (rc={res.returncode}): "
            f"{(res.stderr or res.stdout).strip()[:240]}",
            file=sys.stderr,
        )


def plan_chapter_uploads(
    myth_root: Path,
    chapter: str,
    *,
    langs: list[str],
    include_full: bool = True,
    include_shorts: bool = False,
    privacy: str = "private",
    publish_at: str = "",
    thumbnail_override: str = "",
    no_thumbnail: bool = False,
    no_captions: bool = False,
    no_playlist: bool = False,
    playlist_overrides: dict[str, str] | None = None,
    refresh_metadata: bool = False,
    auto_srt: bool = False,
    force: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build deterministic upload plan from chapter metadata + existing state."""
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    if not chapter_dir.is_dir():
        raise SystemExit(f"chapter directory not found: {chapter_dir}")

    pub_iso = _validate_publish_at(publish_at)
    if auto_srt:
        _ensure_chapter_srts(myth_root, chapter)

    meta_path = chapter_dir / f"upload_metadata_{chapter}.json"
    if refresh_metadata or not meta_path.is_file():
        rc, _ = _ms.write_metadata(myth_root, chapter)
        if rc != 0:
            raise SystemExit(f"metadata_stage failed limits check for {chapter} (rc={rc})")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    state = load_upload_state(chapter_dir, chapter)
    pmap = resolve_playlist_map(playlist_overrides)
    items: list[dict[str, Any]] = []

    if include_full:
        uploads = (meta.get("youtube") or {}).get("uploads") or {}
        for lang in langs:
            up = uploads.get(lang)
            if not up:
                raise SystemExit(f"missing youtube.uploads.{lang} in {meta_path}")
            video_path = chapter_dir / up["upload_file"]
            srt_path = chapter_dir / (up.get("subtitles_file") or f"subtitles_{chapter}_{lang}.srt")
            thumb_path = None if no_thumbnail else resolve_thumbnail(
                chapter_dir, chapter, lang, explicit=thumbnail_override
            )
            key = f"video_{lang}"
            prev = (state.get("items") or {}).get(key) or {}
            video_exists = video_path.is_file()
            srt_exists = (not no_captions) and srt_path.is_file()
            playlist_id = "" if no_playlist else pmap.get(lang, "")

            need_video = force or not prev.get("video_id")
            need_thumb = (thumb_path is not None) and (force or not prev.get("thumbnail_done"))
            need_caps = srt_exists and (force or not prev.get("captions_done"))
            need_pl = bool(playlist_id) and (force or not prev.get("playlist_done"))

            quota = (
                (QUOTA_VIDEO_INSERT if need_video else 0)
                + (QUOTA_THUMBNAIL_SET if need_thumb else 0)
                + (QUOTA_CAPTION_INSERT if need_caps else 0)
                + (QUOTA_PLAYLIST_INSERT if need_pl else 0)
            )
            items.append({
                "key": key,
                "kind": "full",
                "language": lang,
                "video_path": str(video_path),
                "video_exists": video_exists,
                "video_bytes": video_path.stat().st_size if video_exists else 0,
                "thumbnail_path": str(thumb_path) if thumb_path else "",
                "captions_path": str(srt_path) if srt_exists else "",
                "playlist_id": playlist_id,
                "playlist_name": up.get("playlist", ""),
                "title": up["title"],
                "description": up["description"],
                "tags": up.get("tags") or [],
                "category": up.get("category", "Education"),
                "privacy": "private" if pub_iso else privacy,
                "publish_at": pub_iso,
                "existing_video_id": "" if force else str(prev.get("video_id") or ""),
                "need_video": need_video,
                "need_thumbnail": need_thumb,
                "need_captions": need_caps,
                "need_playlist": need_pl,
                "quota_units": quota,
            })

    if include_shorts:
        shorts = (meta.get("youtube") or {}).get("shorts") or {}
        for lang in langs:
            full_state = (state.get("items") or {}).get(f"video_{lang}") or {}
            full_url = full_state.get("url") or ""
            for sh in shorts.get(lang) or []:
                idx = int(sh.get("discussion_index") or 0)
                key = f"short_{idx:02d}_{lang}"
                video_path = chapter_dir / sh["upload_file"]
                srt_path = chapter_dir / sh["subtitles_file"] if sh.get("subtitles_file") else Path()
                prev = (state.get("items") or {}).get(key) or {}
                video_exists = video_path.is_file()
                # Shorts already have burned-in captions; still upload SRT if present and not disabled.
                srt_exists = (not no_captions) and bool(sh.get("subtitles_file")) and srt_path.is_file()
                playlist_id = "" if no_playlist else pmap.get(f"shorts_{lang}", "")

                desc = sh["description"]
                if full_url and full_url not in desc:
                    desc = f"{desc}\n\nWatch full episode: {full_url}"

                need_video = force or not prev.get("video_id")
                need_caps = srt_exists and (force or not prev.get("captions_done"))
                need_pl = bool(playlist_id) and (force or not prev.get("playlist_done"))

                quota = (
                    (QUOTA_VIDEO_INSERT if need_video else 0)
                    + (QUOTA_CAPTION_INSERT if need_caps else 0)
                    + (QUOTA_PLAYLIST_INSERT if need_pl else 0)
                )
                items.append({
                    "key": key,
                    "kind": "short",
                    "discussion_index": idx,
                    "language": lang,
                    "video_path": str(video_path),
                    "video_exists": video_exists,
                    "video_bytes": video_path.stat().st_size if video_exists else 0,
                    "thumbnail_path": "",  # YouTube Shorts ignore custom API thumbnails
                    "captions_path": str(srt_path) if srt_exists else "",
                    "playlist_id": playlist_id,
                    "playlist_name": sh.get("playlist", ""),
                    "title": sh["title"],
                    "description": desc,
                    "tags": sh.get("tags") or [],
                    "category": sh.get("category", "Education"),
                    "privacy": "private" if pub_iso else privacy,
                    "publish_at": pub_iso,
                    "existing_video_id": "" if force else str(prev.get("video_id") or ""),
                    "need_video": need_video,
                    "need_thumbnail": False,
                    "need_captions": need_caps,
                    "need_playlist": need_pl,
                    "quota_units": quota,
                })

    return items, state


def _import_google_api() -> tuple[Any, Any, Any, Any, Any, Any]:
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload
    except ImportError as exc:
        raise SystemExit(
            "Missing YouTube API dependencies. Install with:\n"
            "  .venv/bin/pip install google-api-python-client google-auth-oauthlib google-auth-httplib2\n"
            f"({exc})"
        )
    return Request, Credentials, InstalledAppFlow, build, HttpError, MediaFileUpload


def build_youtube_client(client_secrets: Path, token_file: Path) -> Any:
    """Authenticate via OAuth2 Desktop flow and return a YouTube Data API v3 client."""
    Request, Credentials, InstalledAppFlow, build, _, _ = _import_google_api()
    creds = None
    if token_file.is_file():
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not client_secrets.is_file():
                raise SystemExit(
                    f"OAuth client secrets not found: {client_secrets}\n\n"
                    "One-time setup (takes ~3 minutes):\n"
                    "  1. Open https://console.cloud.google.com/ -> create/select a project\n"
                    "  2. APIs & Services -> Library -> enable 'YouTube Data API v3'\n"
                    "  3. APIs & Services -> OAuth consent screen -> External -> Testing ->\n"
                    "     add kr.neerav@gmail.com as a Test User\n"
                    "  4. APIs & Services -> Credentials -> Create Credentials ->\n"
                    "     OAuth client ID -> Desktop app -> Download JSON\n"
                    f"  5. Save the downloaded JSON as: {client_secrets}\n"
                    "  6. Run: .venv/bin/python3 tools/upload_youtube.py --auth-only\n"
                    "     (In the Google sign-in popup, pick the 'Katha & Clarity' Brand Account!)"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), SCOPES)
            creds = flow.run_local_server(port=0, prompt="select_account")
        token_file.write_text(creds.to_json(), encoding="utf-8")
        try:
            os.chmod(token_file, 0o600)
        except OSError:
            pass

    return build("youtube", "v3", credentials=creds)


def verify_authenticated_channel(
    youtube: Any,
    expected_channel_id: str,
    allow_any_channel: bool = False,
) -> tuple[str, str]:
    """Verify the active OAuth token belongs to the intended YouTube channel."""
    resp = youtube.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        raise SystemExit("Authenticated Google account has no YouTube channel.")
    ch = items[0]
    cid = ch["id"]
    title = (ch.get("snippet") or {}).get("title", "")
    if expected_channel_id and not allow_any_channel and cid != expected_channel_id:
        raise SystemExit(
            f"CHANNEL LOCK MISMATCH: authenticated as '{title}' ({cid}), "
            f"expected channel {expected_channel_id}.\n"
            "Delete .youtube_token.json and re-run --auth-only, making sure to pick\n"
            "'Katha & Clarity' on the Google Brand Account picker (or pass --allow-any-channel)."
        )
    return cid, title


def _resumable_upload(request: Any, label: str, HttpError: Any) -> dict[str, Any]:
    """Execute a resumable MediaFileUpload request with exponential backoff."""
    response = None
    retry = 0
    last_pct = -1
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                pct = int(status.progress() * 100)
                if pct >= last_pct + 10 or pct == 100:
                    print(f"  [{label}] uploading... {pct}%", flush=True)
                    last_pct = pct
        except HttpError as err:
            code = getattr(err.resp, "status", None)
            if code in RETRIABLE_STATUS_CODES and retry < MAX_RETRIES:
                retry += 1
                sleep_s = (2 ** retry) + random.uniform(0.5, 1.5)
                print(f"  [{label}] transient HTTP {code}; retrying in {sleep_s:.1f}s ({retry}/{MAX_RETRIES})...",
                      file=sys.stderr, flush=True)
                time.sleep(sleep_s)
                continue
            raise
        except Exception as err:
            if retry < MAX_RETRIES:
                retry += 1
                sleep_s = (2 ** retry) + random.uniform(0.5, 1.5)
                print(f"  [{label}] network error ({err}); retrying in {sleep_s:.1f}s ({retry}/{MAX_RETRIES})...",
                      file=sys.stderr, flush=True)
                time.sleep(sleep_s)
                continue
            raise
    return response


def _upload_captions(youtube: Any, video_id: str, lang: str, srt_path: Path, MediaFileUpload: Any) -> str:
    """Upload or replace a timed SRT caption track for `lang`."""
    media = MediaFileUpload(str(srt_path), mimetype="application/octet-stream", resumable=False)
    # Check existing caption tracks for this language so re-runs update instead of failing 409.
    existing_id = ""
    try:
        listed = youtube.captions().list(part="snippet", videoId=video_id).execute()
        for cap in listed.get("items") or []:
            sn = cap.get("snippet") or {}
            if sn.get("language") == lang and str(sn.get("trackKind") or "").lower() != "asr":
                existing_id = cap["id"]
                break
    except Exception:
        existing_id = ""

    if existing_id:
        resp = youtube.captions().update(
            part="snippet",
            body={"id": existing_id, "snippet": {"isDraft": False}},
            media_body=media,
        ).execute()
        return str(resp.get("id") or existing_id)

    resp = youtube.captions().insert(
        part="snippet",
        body={
            "snippet": {
                "videoId": video_id,
                "language": lang,
                "name": CAPTION_NAMES.get(lang, lang),
                "isDraft": False,
            }
        },
        media_body=media,
    ).execute()
    return str(resp.get("id") or "")


def _add_to_playlist(youtube: Any, video_id: str, playlist_id: str) -> str:
    resp = youtube.playlistItems().insert(
        part="snippet",
        body={
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        },
    ).execute()
    return str(resp.get("id") or "")


def _print_plan(chapter: str, items: list[dict[str, Any]], channel_id: str) -> None:
    total_quota = sum(int(x.get("quota_units") or 0) for x in items)
    print(f"YouTube Upload Plan - {chapter} (channel lock: {channel_id or 'any'})")
    print("=" * 72)
    for x in items:
        status_bits = []
        if x["need_video"]:
            size_str = _human_size(x["video_bytes"]) if x["video_exists"] else "MISSING"
            status_bits.append(f"UPLOAD VIDEO ({size_str})")
        else:
            status_bits.append(f"SKIP VIDEO (already {x['existing_video_id']})")
        if x["need_thumbnail"]:
            status_bits.append(f"+thumbnail({Path(x['thumbnail_path']).name})")
        if x["need_captions"]:
            status_bits.append(f"+srt({Path(x['captions_path']).name})")
        if x["need_playlist"]:
            status_bits.append(f"+playlist({x['playlist_id']})")
        sched = f" publishAt={x['publish_at']}" if x.get("publish_at") else ""
        print(f"- {x['key']} [{x['language']}] ({x['privacy']}{sched}): {' '.join(status_bits)}")
        print(f"    Title   : {x['title']}")
        print(f"    File    : {x['video_path']}")
        if x["playlist_id"]:
            print(f"    Playlist: {x['playlist_id']} ({x['playlist_name']})")
        print(f"    Quota   : ~{x['quota_units']} units")
    print("=" * 72)
    print(
        f"Items: {len(items)} | Estimated API quota: ~{total_quota} / {DEFAULT_DAILY_QUOTA} daily units"
    )
    if total_quota > DEFAULT_DAILY_QUOTA:
        print(
            "[warn] Estimated quota exceeds default 10,000 units/day. "
            "Upload full episodes first or split across days / request a YouTube API quota increase.",
            file=sys.stderr,
        )


def execute_uploads(
    youtube: Any,
    chapter_dir: Path,
    chapter: str,
    items: list[dict[str, Any]],
    state: dict[str, Any],
    channel_id: str,
) -> int:
    """Execute planned uploads & post-upload attachments idempotently."""
    _, _, _, _, HttpError, MediaFileUpload = _import_google_api()
    state["channel_id"] = channel_id
    failures = 0

    with tempfile.TemporaryDirectory(prefix="mm_yt_thumb_") as tmp_str:
        tmp_dir = Path(tmp_str)
        for item in items:
            key = item["key"]
            entry = (state.setdefault("items", {})).setdefault(key, {})
            video_path = Path(item["video_path"])

            # Refresh Short description with live full-episode URL if uploaded earlier in this run.
            if item["kind"] == "short":
                full_url = ((state.get("items") or {}).get(f"video_{item['language']}") or {}).get("url") or ""
                if full_url and full_url not in item["description"]:
                    item["description"] = f"{item['description']}\n\nWatch full episode: {full_url}"

            vid = item.get("existing_video_id") or str(entry.get("video_id") or "")
            if item["need_video"]:
                if not video_path.is_file():
                    print(f"[FAIL] {key}: missing video file {video_path}", file=sys.stderr)
                    failures += 1
                    continue
                print(f"\n[{key}] Uploading {video_path.name} ({_human_size(video_path.stat().st_size)})...",
                      flush=True)
                body = _build_video_body(item)
                media = MediaFileUpload(
                    str(video_path),
                    mimetype="video/mp4",
                    chunksize=CHUNK_SIZE_BYTES,
                    resumable=True,
                )
                req = youtube.videos().insert(
                    part="snippet,status",
                    body=body,
                    media_body=media,
                )
                try:
                    resp = _resumable_upload(req, key, HttpError)
                except HttpError as err:
                    msg = str(err)
                    print(f"[FAIL] {key}: YouTube API error: {msg}", file=sys.stderr)
                    failures += 1
                    if "quotaExceeded" in msg:
                        print(
                            "Daily YouTube API quota reached (resets midnight Pacific). "
                            "Re-run the exact same command later to upload remaining items.",
                            file=sys.stderr,
                        )
                        break
                    continue
                vid = str(resp["id"])
                entry.update({
                    "video_id": vid,
                    "url": f"https://youtu.be/{vid}",
                    "title": item["title"],
                    "language": item["language"],
                    "kind": item["kind"],
                    "privacy": item["privacy"],
                    "publish_at": item.get("publish_at", ""),
                    "file": video_path.name,
                    "file_sha256_head": _file_sha256_head(video_path),
                    "uploaded_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    "thumbnail_done": False,
                    "captions_done": False,
                    "playlist_done": False,
                })
                save_upload_state(chapter_dir, chapter, state)
                print(f"  [{key}] uploaded -> https://youtu.be/{vid}", flush=True)
            else:
                print(f"\n[{key}] Video already uploaded ({vid}); checking pending attachments...", flush=True)

            if not vid:
                print(f"[FAIL] {key}: no video_id available for attachments", file=sys.stderr)
                failures += 1
                continue

            if item["need_thumbnail"] and item["thumbnail_path"]:
                try:
                    tpath = prepare_thumbnail_for_upload(Path(item["thumbnail_path"]), tmp_dir)
                    tmedia = MediaFileUpload(str(tpath), mimetype="image/jpeg", resumable=False)
                    youtube.thumbnails().set(videoId=vid, media_body=tmedia).execute()
                    entry["thumbnail_done"] = True
                    entry["thumbnail_file"] = Path(item["thumbnail_path"]).name
                    save_upload_state(chapter_dir, chapter, state)
                    print(f"  [{key}] thumbnail set ({Path(item['thumbnail_path']).name})", flush=True)
                except Exception as err:
                    print(f"  [warn] [{key}] thumbnail failed: {err}", file=sys.stderr)
                    failures += 1

            if item["need_captions"] and item["captions_path"]:
                try:
                    cap_id = _upload_captions(
                        youtube, vid, item["language"], Path(item["captions_path"]), MediaFileUpload
                    )
                    entry["captions_done"] = True
                    entry["captions_id"] = cap_id
                    entry["captions_file"] = Path(item["captions_path"]).name
                    save_upload_state(chapter_dir, chapter, state)
                    print(f"  [{key}] SRT captions attached ({Path(item['captions_path']).name})", flush=True)
                except Exception as err:
                    print(f"  [warn] [{key}] captions failed: {err}", file=sys.stderr)
                    failures += 1

            if item["need_playlist"] and item["playlist_id"]:
                try:
                    pl_item_id = _add_to_playlist(youtube, vid, item["playlist_id"])
                    entry["playlist_done"] = True
                    entry["playlist_id"] = item["playlist_id"]
                    entry["playlist_item_id"] = pl_item_id
                    save_upload_state(chapter_dir, chapter, state)
                    print(f"  [{key}] added to playlist {item['playlist_id']}", flush=True)
                except Exception as err:
                    print(f"  [warn] [{key}] playlist insert failed: {err}", file=sys.stderr)
                    failures += 1

    print(f"\nState saved -> {_state_path(chapter_dir, chapter)}")
    if any(x["privacy"] == "public" and x["need_video"] for x in items):
        print(
            "Note: If your Google Cloud OAuth app is still in Testing (unverified), "
            "YouTube locks API-uploaded videos to Private until you flip visibility in "
            "YouTube Studio or complete Google's free YouTube API audit."
        )
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    ap = argparse.ArgumentParser(
        description="Upload MythologyMuse chapter videos, thumbnails, SRTs, and Shorts via YouTube Data API v3"
    )
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    ap.add_argument("--chapter", default="", help="Chapter ID (e.g. Book_1_Bala_Kanda_Chapter_1)")
    ap.add_argument("--lang", choices=["en", "hi", "both"], default="both")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private",
                    help="Initial privacy status (default: private for safe review)")
    ap.add_argument("--publish-at", default="",
                    help="Scheduled publish time in ISO-8601 UTC (e.g. 2026-12-27T14:00:00Z; forces privacy=private)")
    ap.add_argument("--shorts", action="store_true", help="Also upload chapter discussion Shorts")
    ap.add_argument("--shorts-only", action="store_true", help="Upload only discussion Shorts (skip full videos)")
    ap.add_argument("--thumbnail", default="", help="Explicit thumbnail path for full video upload")
    ap.add_argument("--no-thumbnail", action="store_true", help="Skip custom thumbnail upload")
    ap.add_argument("--no-captions", action="store_true", help="Skip SRT captions upload")
    ap.add_argument("--no-playlist", action="store_true", help="Skip adding uploaded videos to playlists")
    ap.add_argument("--playlist-en", default="", help="Override English full-episode playlist ID")
    ap.add_argument("--playlist-hi", default="", help="Override Hindi full-episode playlist ID")
    ap.add_argument("--playlist-shorts-en", default="", help="Override English Shorts playlist ID")
    ap.add_argument("--playlist-shorts-hi", default="", help="Override Hindi Shorts playlist ID")
    ap.add_argument("--refresh-metadata", action="store_true", help="Re-run metadata_stage before planning")
    ap.add_argument("--auto-srt", action="store_true", help="Export pause-snapped SRTs before uploading")
    ap.add_argument("--force", action="store_true", help="Ignore prior youtube_uploads state and re-upload")
    ap.add_argument("--attach-only", action="store_true",
                    help="Attach thumbnail/SRT/playlist to an existing --video-id without uploading a new video")
    ap.add_argument("--video-id", default="", help="Existing YouTube video ID for --attach-only (requires --lang en|hi)")
    ap.add_argument("--client-secrets", default=_env_or("YOUTUBE_CLIENT_SECRETS", ".youtube_client_secrets.json"))
    ap.add_argument("--token", default=_env_or("YOUTUBE_TOKEN_FILE", ".youtube_token.json"))
    ap.add_argument("--channel-id", default=_env_or("YOUTUBE_CHANNEL_ID", DEFAULT_CHANNEL_ID))
    ap.add_argument("--allow-any-channel", action="store_true", help="Disable channel ID safety lock")
    ap.add_argument("--auth-only", action="store_true", help="Run OAuth sign-in, verify channel lock, and exit")
    ap.add_argument("--list-playlists", action="store_true", help="List live playlists on the authenticated channel")
    ap.add_argument("--dry-run", action="store_true", help="Print full upload plan and quota cost without OAuth/network")
    args = ap.parse_args(argv)

    client_secrets = Path(args.client_secrets)
    if not client_secrets.is_absolute():
        client_secrets = REPO_ROOT / client_secrets
    token_file = Path(args.token)
    if not token_file.is_absolute():
        token_file = REPO_ROOT / token_file

    if args.auth_only or args.list_playlists:
        youtube = build_youtube_client(client_secrets, token_file)
        cid, title = verify_authenticated_channel(youtube, args.channel_id, args.allow_any_channel)
        print(f"Authenticated YouTube channel: {title} ({cid})")
        print(f"Token cached at: {token_file}")
        if args.list_playlists:
            resp = youtube.playlists().list(part="snippet,contentDetails", mine=True, maxResults=50).execute()
            for pl in resp.get("items") or []:
                sn = pl.get("snippet") or {}
                cnt = (pl.get("contentDetails") or {}).get("itemCount", 0)
                print(f"  {pl['id']}  ({cnt} items)  {sn.get('title', '')}")
        return 0

    if not args.chapter:
        print("nothing to do: pass --chapter <chapter_id> (or --auth-only / --list-playlists)", file=sys.stderr)
        return 2

    try:
        myth_root = resolve_mythology_root(args.mythology)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2

    langs = ["en", "hi"] if args.lang == "both" else [args.lang]
    if args.attach_only:
        if not args.video_id or len(langs) != 1:
            print("--attach-only requires --video-id <ID> and a single --lang (en or hi)", file=sys.stderr)
            return 2

    playlist_overrides = {
        "en": args.playlist_en,
        "hi": args.playlist_hi,
        "shorts_en": args.playlist_shorts_en,
        "shorts_hi": args.playlist_shorts_hi,
    }

    try:
        items, state = plan_chapter_uploads(
            myth_root,
            args.chapter,
            langs=langs,
            include_full=not args.shorts_only,
            include_shorts=args.shorts or args.shorts_only,
            privacy=args.privacy,
            publish_at=args.publish_at,
            thumbnail_override=args.thumbnail,
            no_thumbnail=args.no_thumbnail,
            no_captions=args.no_captions,
            no_playlist=args.no_playlist,
            playlist_overrides=playlist_overrides,
            refresh_metadata=args.refresh_metadata,
            auto_srt=args.auto_srt,
            force=args.force,
        )
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2

    if args.attach_only:
        for item in items:
            item["need_video"] = False
            item["existing_video_id"] = args.video_id.strip()
            item["quota_units"] = (
                (QUOTA_THUMBNAIL_SET if item["need_thumbnail"] else 0)
                + (QUOTA_CAPTION_INSERT if item["need_captions"] else 0)
                + (QUOTA_PLAYLIST_INSERT if item["need_playlist"] else 0)
            )
            state.setdefault("items", {}).setdefault(item["key"], {}).update({
                "video_id": args.video_id.strip(),
                "url": f"https://youtu.be/{args.video_id.strip()}",
            })

    _print_plan(args.chapter, items, "" if args.allow_any_channel else args.channel_id)

    if args.dry_run:
        missing = [x["video_path"] for x in items if x["need_video"] and not x["video_exists"]]
        if missing:
            print(f"[dry-run] missing video file(s): {', '.join(missing)}", file=sys.stderr)
            return 1
        return 0

    youtube = build_youtube_client(client_secrets, token_file)
    cid, title = verify_authenticated_channel(youtube, args.channel_id, args.allow_any_channel)
    print(f"Verified channel lock: {title} ({cid})")
    chapter_dir = assert_inside(myth_root, Path("outputs") / args.chapter)
    return execute_uploads(youtube, chapter_dir, args.chapter, items, state, cid)


if __name__ == "__main__":
    raise SystemExit(main())
