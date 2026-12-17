#!/usr/bin/env python3
"""MythologyMuse - Lyria instrumental mood-bed generator (Gemini API v1beta).

Generates reusable, voiceover-safe instrumental background beds via Google's
Lyria models (`POST /v1beta/models/<model>:generateContent`, stdlib urllib only,
zero extra dependencies) and writes them under `assets/music/beds/` for direct
use by `tools/build_video.py --music-mood <mood|auto>`.

Supports:
  - 5 built-in Ramayana/mythology voiceover-safe mood presets (`devotional_yajna`,
    `court_solemn`, `forest_exile`, `battle_tension`, `reflection_calm`)
  - Custom prompts (`--prompt "..." --out path/to/bed.mp3`)
  - Optional image-to-music conditioning (`--image path/to/slide_01_final.jpg`)
  - Deterministic chapter mood inference (`infer_chapter_mood`) for
    `build_video.py --music-mood auto`
  - Zero-network `--dry-run` mode writing silent placeholder WAVs + manifest

Key config (checked in order, env or repo-root `.env`):
  GEMINI_MUSIC_API_KEY, GEMINI_TTS_API_KEY, GEMINI_API_KEY, GEMINI_IMAGE_API_KEY
  GEMINI_MUSIC_MODEL  (default: lyria-3-clip-preview; also lyria-3-pro-preview, lyria-4)
  GEMINI_BASE_URL     (default: https://generativelanguage.googleapis.com/v1beta)

Usage:
    python3 tools/generate_music_lyria.py --list-moods
    python3 tools/generate_music_lyria.py --mood reflection_calm --dry-run
    python3 tools/generate_music_lyria.py --mood all --dry-run
    python3 tools/generate_music_lyria.py --mood devotional_yajna
    python3 tools/generate_music_lyria.py --mood forest_exile --image path/to/slide_01_final.jpg
    python3 tools/generate_music_lyria.py --prompt "warm tanpura and bansuri" --out assets/music/beds/custom.mp3

Exit codes:
    0  success
    1  API failure / partial failures
    2  bad invocation / missing key or input
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import io
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_client import PROJECT_ROOT  # noqa: E402

DEFAULT_MODEL = os.getenv("GEMINI_MUSIC_MODEL", "lyria-3-clip-preview")
DEFAULT_BASE_URL = os.getenv(
    "GEMINI_BASE_URL",
    "https://generativelanguage.googleapis.com/v1beta",
).rstrip("/")
DEFAULT_TIMEOUT_S = int(os.getenv("GEMINI_MUSIC_TIMEOUT", "300"))
MAX_RETRIES = 3
DEFAULT_BEDS_DIR = PROJECT_ROOT / "assets" / "music" / "beds"
DEFAULT_FALLBACK_BED = PROJECT_ROOT / "assets" / "music" / "meditation_impromptu_01.mp3"
AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".m4a", ".flac")

_MIME_TO_EXT = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/aac": ".m4a",
    "audio/flac": ".flac",
}

MOOD_PRESETS: dict[str, dict[str, str]] = {
    "devotional_yajna": {
        "label": "Devotional / Vedic Yajna",
        "prompt": (
            "Purely instrumental ambient Indian classical underscore for spoken "
            "mythology narration. Warm tanpura drone in D, soft slow bansuri "
            "flute phrases, subtle distant temple chimes, solemn Vedic reverence. "
            "Gentle steady dynamics, no vocals, no singing, no sudden percussion, "
            "smooth seamless loopable mood."
        ),
    },
    "court_solemn": {
        "label": "Royal Court / Solemn Counsel",
        "prompt": (
            "Purely instrumental Indian classical underscore for royal court "
            "storytelling. Dignified soft sitar resonance and warm sarangi "
            "sustained notes over a calm tanpura drone, slow regal tempo, "
            "quiet gravitas. Low dynamic range safe under voiceover, no vocals, "
            "no harsh percussion, smooth loopable flow."
        ),
    },
    "forest_exile": {
        "label": "Forest Ashram / Exile",
        "prompt": (
            "Purely instrumental meditative Indian classical background bed. "
            "Contemplative solo bansuri flute with generous pauses over a gentle "
            "nocturnal tanpura drone and sparse acoustic plucking, serene ancient "
            "forest ashram atmosphere. Voiceover-safe low energy, no vocals, "
            "no drums, smooth seamless loop."
        ),
    },
    "battle_tension": {
        "label": "Heroic Gravity / Tension",
        "prompt": (
            "Purely instrumental cinematic Indian classical underscore for epic "
            "tension and dharma conflict. Deep restrained low esraj strings, "
            "subtle heartbeat-like distant mridangam pulse, dark modal tanpura "
            "drone. Controlled steady mix without loud brass or sharp spikes so "
            "narration stays clear, no vocals, loopable tension bed."
        ),
    },
    "reflection_calm": {
        "label": "Calm Podcast Reflection / Q&A",
        "prompt": (
            "Purely instrumental calm introspective background music for a "
            "philosophical mythology podcast discussion. Minimal warm tanpura "
            "pad with very gentle soft santoor arpeggios, slow peaceful tempo, "
            "unobtrusive steady low volume texture. Strictly instrumental, no "
            "vocals, no drums, seamless loopable ambient bed."
        ),
    },
}

_MOOD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "battle_tension": (
        "battle", "war", "demon", "rakshasa", "bow", "arrow", "slay", "weapon",
        "wrath", "curse", "sword", "army", "fight", "combat", "tadka", "subahu",
        "maricha", "युद्ध", "राक्षस", "धनुष", "बाण", "शाप", "क्रोध", "वध",
    ),
    "devotional_yajna": (
        "yajna", "sacrifice", "ashvamedha", "vedic", "mantra", "hymn", "deva",
        "blessing", "fire", "ritual", "sage", "rishi", "ashram", "prayers",
        "यज्ञ", "अश्वमेध", "मंत्र", "आशीर्वाद", "ऋषि", "तपस्या", "देवता",
    ),
    "forest_exile": (
        "forest", "hermitage", "river", "ganga", "wilderness", "exile", "woods",
        "wander", "journey", "van", "sarayu", "वन", "आश्रम", "नदी", "गंगा",
        "सरयू", "जंगल",
    ),
    "court_solemn": (
        "king", "palace", "throne", "ayodhya", "minister", "counsel", "assembly",
        "kingdom", "royal", "court", "dasharatha", "janaka", "महाराज", "अयोध्या",
        "दरबार", "मंत्री", "सिंहासन", "राज्य",
    ),
    "reflection_calm": (
        "insight", "dharma", "reflection", "wisdom", "compassion", "peace",
        "धर्म", "चिंतन", "शांति", "करुणा",
    ),
}


class MusicKeyMissing(RuntimeError):
    """Raised when no Gemini API key is available for live Lyria calls."""


class MusicAPIError(RuntimeError):
    """Raised when the Lyria API fails after retries."""


def load_dotenv(env_path: Path | None = None) -> None:
    """Load repo-root .env into os.environ without clobbering existing vars."""
    p = env_path or (PROJECT_ROOT / ".env")
    if not p.is_file():
        return
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            os.environ.setdefault(k, v)


def resolve_credentials() -> tuple[str, str]:
    """Return (api_key, base_url) for Lyria calls, checking .env first."""
    load_dotenv()
    base_url = os.getenv("GEMINI_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    for env_name in (
        "GEMINI_MUSIC_API_KEY",
        "GEMINI_TTS_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_IMAGE_API_KEY",
    ):
        val = os.getenv(env_name, "").strip()
        if val and not val.startswith("your_"):
            return val, base_url
    raise MusicKeyMissing(
        "missing GEMINI_MUSIC_API_KEY (or GEMINI_TTS_API_KEY / GEMINI_API_KEY): "
        "add it to .env or pass --dry-run"
    )


def prompt_hash(model: str, prompt: str, image_path: Path | None = None) -> str:
    """Stable short fingerprint for caching/resuming generated beds."""
    h = hashlib.sha256()
    h.update(f"{model}\0{prompt}".encode("utf-8"))
    if image_path is not None and image_path.is_file():
        h.update(b"\0img:")
        h.update(hashlib.sha256(image_path.read_bytes()).digest())
    return h.hexdigest()[:16]


def build_lyria_request(
    prompt: str,
    image_path: Path | None = None,
) -> dict:
    """Construct a v1beta generateContent payload for Lyria music generation."""
    parts: list[dict] = []
    if image_path is not None:
        if not image_path.is_file():
            raise FileNotFoundError(f"conditioning image not found: {image_path}")
        mime, _ = mimetypes.guess_type(str(image_path))
        if not mime or not mime.startswith("image/"):
            mime = "image/jpeg"
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        parts.append({"inlineData": {"mimeType": mime, "data": b64}})
    parts.append({"text": prompt.strip()})
    return {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["AUDIO", "TEXT"]},
    }


def extract_lyria_audio(payload: dict) -> tuple[bytes, str, str]:
    """Extract (audio_bytes, mime_type, notes_text) from a Lyria response."""
    audio_bytes: bytes | None = None
    mime_type = "audio/mpeg"
    text_notes: list[str] = []

    for cand in payload.get("candidates") or []:
        content = cand.get("content") or {}
        for part in content.get("parts") or []:
            if not isinstance(part, dict):
                continue
            if part.get("text"):
                text_notes.append(str(part["text"]).strip())
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and inline.get("data"):
                mt = str(inline.get("mimeType") or inline.get("mime_type") or "")
                if not mt or mt.startswith("audio/"):
                    audio_bytes = base64.b64decode(inline["data"])
                    if mt:
                        mime_type = mt

    if audio_bytes is None:
        # Also tolerate Interactions-style responses if a future caller passes one.
        for step in payload.get("steps") or []:
            for item in step.get("content") or []:
                if isinstance(item, dict) and item.get("type") == "audio" and item.get("data"):
                    audio_bytes = base64.b64decode(item["data"])
                    mime_type = str(item.get("mime_type") or item.get("mimeType") or "audio/mpeg")
                elif isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                    text_notes.append(str(item["text"]).strip())

    if audio_bytes is None:
        raise ValueError(f"Lyria response contained no audio block: {str(payload)[:300]}")
    return audio_bytes, mime_type, "\n".join(t for t in text_notes if t)


def ext_for_mime(mime_type: str) -> str:
    mt = (mime_type or "").split(";", 1)[0].strip().lower()
    return _MIME_TO_EXT.get(mt, ".mp3")


def generate_track(
    prompt: str,
    *,
    model: str | None = None,
    image_path: Path | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: int | None = None,
) -> tuple[bytes, str, str]:
    """Call Lyria over REST v1beta and return (audio_bytes, mime_type, notes)."""
    if api_key is None or base_url is None:
        key, base = resolve_credentials()
        api_key = api_key or key
        base_url = base_url or base
    mdl = (model or os.getenv("GEMINI_MUSIC_MODEL", DEFAULT_MODEL)).strip()
    req_timeout = timeout_s if timeout_s is not None else int(
        os.getenv("GEMINI_MUSIC_TIMEOUT", str(DEFAULT_TIMEOUT_S)))
    url = f"{base_url.rstrip('/')}/models/{mdl}:generateContent"
    body = json.dumps(build_lyria_request(prompt, image_path=image_path)).encode("utf-8")

    last_err: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return extract_lyria_audio(data)
        except urllib.error.HTTPError as e:
            raw = ""
            try:
                raw = e.read().decode("utf-8", errors="replace")[:400]
            except OSError:
                pass
            detail = f"HTTP {e.code}: {raw or e.reason}"
            last_err = MusicAPIError(detail)
            if e.code not in (429, 500, 502, 503, 504) or attempt == MAX_RETRIES:
                raise last_err from e
            wait_s = float(5 * attempt if e.code == 429 else 2 ** attempt)
            print(f"  lyria retry {attempt}/{MAX_RETRIES} after {wait_s:.0f}s ({detail})",
                  file=sys.stderr, flush=True)
            time.sleep(wait_s)
        except (urllib.error.URLError, TimeoutError, ValueError,
                http.client.HTTPException, OSError) as e:
            last_err = MusicAPIError(str(e))
            if attempt == MAX_RETRIES:
                raise last_err from e
            wait_s = float(2 ** attempt)
            print(f"  lyria retry {attempt}/{MAX_RETRIES} after {wait_s:.0f}s ({e})",
                  file=sys.stderr, flush=True)
            time.sleep(wait_s)
    raise MusicAPIError(f"Lyria failed after retries: {last_err}")


def silent_stereo_wav(seconds: float = 2.0, rate: int = 48000) -> bytes:
    """Minimal valid 48 kHz stereo WAV for --dry-run placeholders."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00" * int(rate * seconds) * 4)
    return buf.getvalue()


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _write_atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def find_existing_mood_file(mood: str, beds_dir: Path | None = None) -> Path | None:
    """Return existing audio file for a mood preset under beds_dir, if any."""
    root = beds_dir or DEFAULT_BEDS_DIR
    if not root.is_dir():
        return None
    for ext in AUDIO_EXTS:
        p = root / f"{mood}{ext}"
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None


def infer_chapter_mood(chapter_dir: Path, chapter: str) -> str:
    """Deterministically infer the best music mood preset from chapter text."""
    ch_low = (chapter or "").lower()
    if "introduction" in ch_low or ch_low.startswith("book_0_"):
        return "reflection_calm"
    chunks_text: list[str] = []
    for fname in (f"narration_{chapter}.json", f"script_{chapter}.json"):
        p = chapter_dir / fname
        if p.is_file():
            try:
                rows = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(rows, list):
                    for r in rows:
                        if isinstance(r, dict):
                            chunks_text.append(str(r.get("text_en", "")))
                            chunks_text.append(str(r.get("text", "")))
                break
            except (json.JSONDecodeError, OSError):
                pass
    if not chunks_text:
        return "devotional_yajna"

    blob = " ".join(chunks_text).lower()
    scores: dict[str, int] = {m: 0 for m in MOOD_PRESETS}
    for mood, words in _MOOD_KEYWORDS.items():
        for w in words:
            if w.isascii():
                scores[mood] += len(re.findall(rf"\b{re.escape(w)}\b", blob))
            else:
                scores[mood] += blob.count(w)

    # Slight tie-break priority favoring devotional_yajna > court_solemn > forest_exile.
    order = (
        "battle_tension",
        "devotional_yajna",
        "forest_exile",
        "court_solemn",
        "reflection_calm",
    )
    best = max(order, key=lambda m: (scores[m], -order.index(m)))
    return best if scores[best] > 0 else "devotional_yajna"


def resolve_mood_track(
    mood: str,
    *,
    chapter_dir: Path | None = None,
    chapter: str = "",
    beds_dir: Path | None = None,
    fallback_bed: Path | None = None,
) -> tuple[Path | None, str, str]:
    """Resolve `--music-mood <name|auto>` to `(audio_path, resolved_mood, err)`.

    Explicit mood names require a generated file under `beds_dir`.
    `auto` infers the chapter mood and uses its generated bed if present,
    falling back to `DEFAULT_FALLBACK_BED` when beds have not been generated yet.
    """
    raw = (mood or "").strip().lower()
    if not raw:
        return None, "", ""
    target_dir = beds_dir or DEFAULT_BEDS_DIR
    fb = fallback_bed if fallback_bed is not None else DEFAULT_FALLBACK_BED

    if raw == "auto":
        inferred = (
            infer_chapter_mood(chapter_dir, chapter)
            if (chapter_dir is not None and chapter)
            else "devotional_yajna"
        )
        found = find_existing_mood_file(inferred, target_dir)
        if found is not None:
            return found, inferred, ""
        # Fallback to any available generated bed or default static bed.
        if fb.is_file():
            return fb, f"{inferred} (fallback:{fb.name})", ""
        return None, inferred, (
            f"auto mood inferred {inferred!r}, but no bed found in {target_dir} "
            f"and fallback missing; run: python3 tools/generate_music_lyria.py --mood {inferred}"
        )

    if raw not in MOOD_PRESETS:
        valid = ", ".join(["auto", *MOOD_PRESETS.keys()])
        return None, raw, f"unknown --music-mood {mood!r} (expected one of: {valid})"

    found = find_existing_mood_file(raw, target_dir)
    if found is not None:
        return found, raw, ""
    return None, raw, (
        f"mood bed {raw!r} not found under {target_dir}; "
        f"generate it with: python3 tools/generate_music_lyria.py --mood {raw}"
    )


def _load_manifest(path: Path) -> dict:
    if path.is_file():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except (json.JSONDecodeError, OSError):
            pass
    return {"tracks": {}}


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    env_model = os.getenv("GEMINI_MUSIC_MODEL", DEFAULT_MODEL)

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list-moods", action="store_true",
                    help="print available mood presets and exit")
    ap.add_argument("--mood", default="",
                    help="preset mood name, comma-separated list, or 'all'")
    ap.add_argument("--prompt", default="",
                    help="custom instrumental prompt (requires --out)")
    ap.add_argument("--out", default="",
                    help="output audio file path for --prompt mode")
    ap.add_argument("--image", default="",
                    help="optional hero slide image for image-to-music conditioning")
    ap.add_argument("--out-dir", default=str(DEFAULT_BEDS_DIR),
                    help=f"output directory for preset beds (default {DEFAULT_BEDS_DIR})")
    ap.add_argument("--model", default=env_model,
                    help=f"Lyria model id (default {env_model})")
    ap.add_argument("--redo", action="store_true",
                    help="regenerate tracks even if already present on disk")
    ap.add_argument("--dry-run", action="store_true",
                    help="no key, no network: write silent WAV placeholders + manifest")
    args = ap.parse_args(argv)

    if args.list_moods:
        for name, info in MOOD_PRESETS.items():
            existing = find_existing_mood_file(name, Path(args.out_dir))
            status = f"[on disk: {existing.name}]" if existing else "[not generated]"
            print(f"  {name:18s} {status} - {info['label']}")
            print(f"    {info['prompt']}")
        return 0

    if not args.mood and not args.prompt:
        print("nothing to do: pass --mood <name|all> or --prompt ... --out ...",
              file=sys.stderr)
        return 2

    img_path: Path | None = None
    if args.image:
        img_path = Path(args.image)
        if not img_path.is_file():
            print(f"conditioning image not found: {img_path}", file=sys.stderr)
            return 2

    jobs: list[tuple[str, str, Path | None]] = []
    out_dir = Path(args.out_dir)

    if args.prompt:
        if not args.out:
            print("--prompt requires --out <path>", file=sys.stderr)
            return 2
        out_path = Path(args.out)
        jobs.append((out_path.stem, args.prompt.strip(), out_path))
    else:
        raw_moods = [m.strip().lower() for m in args.mood.split(",") if m.strip()]
        if raw_moods == ["all"]:
            selected = list(MOOD_PRESETS.keys())
        else:
            bad = [m for m in raw_moods if m not in MOOD_PRESETS]
            if bad:
                print(
                    f"unknown mood(s): {', '.join(bad)} "
                    f"(valid: all, {', '.join(MOOD_PRESETS.keys())})",
                    file=sys.stderr,
                )
                return 2
            selected = raw_moods
        for m in selected:
            jobs.append((m, MOOD_PRESETS[m]["prompt"], None))

    api_key = ""
    base_url = DEFAULT_BASE_URL
    if not args.dry_run:
        try:
            api_key, base_url = resolve_credentials()
        except MusicKeyMissing as e:
            print(str(e), file=sys.stderr)
            return 2

    manifest_path = out_dir / "manifest.json"
    manifest = _load_manifest(manifest_path)
    tracks_map: dict = manifest.setdefault("tracks", {})

    failures = 0
    for name, prompt_text, explicit_out in jobs:
        digest = prompt_hash(args.model, prompt_text, img_path)
        existing = explicit_out if (explicit_out and explicit_out.is_file()) else find_existing_mood_file(name, out_dir)
        prev_rec = tracks_map.get(name) if isinstance(tracks_map.get(name), dict) else {}

        if (
            existing is not None
            and not args.redo
            and not args.dry_run
            and prev_rec.get("live") is True
            and prev_rec.get("hash") == digest
        ):
            print(f"  [reused] {name} -> {existing}", flush=True)
            continue

        if args.dry_run:
            target = explicit_out or (out_dir / f"{name}.wav")
            wav_bytes = silent_stereo_wav(seconds=2.0)
            _write_atomic_bytes(target, wav_bytes)
            tracks_map[name] = {
                "file": target.name,
                "path": str(target),
                "model": args.model,
                "prompt": prompt_text,
                "image": str(img_path) if img_path else None,
                "hash": digest,
                "mime_type": "audio/wav",
                "bytes": len(wav_bytes),
                "live": False,
                "source": "dry-run",
            }
            print(f"  [dry-run] {name} -> {target} ({len(wav_bytes)} bytes)", flush=True)
            continue

        try:
            audio_bytes, mime_type, notes = generate_track(
                prompt_text,
                model=args.model,
                image_path=img_path,
                api_key=api_key,
                base_url=base_url,
            )
            ext = ext_for_mime(mime_type)
            target = explicit_out or (out_dir / f"{name}{ext}")
            # Remove stale differently-extensioned placeholder if switching wav->mp3
            if explicit_out is None:
                for old_ext in AUDIO_EXTS:
                    old_p = out_dir / f"{name}{old_ext}"
                    if old_p != target and old_p.is_file():
                        old_p.unlink()
            _write_atomic_bytes(target, audio_bytes)
            tracks_map[name] = {
                "file": target.name,
                "path": str(target),
                "model": args.model,
                "prompt": prompt_text,
                "image": str(img_path) if img_path else None,
                "hash": digest,
                "mime_type": mime_type,
                "bytes": len(audio_bytes),
                "notes": notes[:500] if notes else "",
                "live": True,
                "source": "lyria",
            }
            print(f"  [lyria] {name} -> {target} ({len(audio_bytes)} bytes, {mime_type})",
                  flush=True)
        except Exception as e:
            failures += 1
            print(f"  [error] {name}: {e}", file=sys.stderr, flush=True)

    if not args.prompt:
        manifest["model"] = args.model
        _write_atomic_json(manifest_path, manifest)

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
