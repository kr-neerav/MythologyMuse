#!/usr/bin/env python3
"""MythologyMuse - Gemini Batch API image generator (50% off async bulk rounds).

Submits EVERY round of entity sheets and chapter panels (Round 1 initial
renders AND Round 2-3 post-QA fixes) to Gemini's asynchronous Batch API
(`:batchGenerateContent`, stdlib urllib only - zero extra dependencies),
uploads each unique finalized reference sheet ONCE via the Files API, tracks
jobs in `<chapter>/studio_images/gemini_batches.json`, and collects completed
images straight into `studio_images/` with non-overwriting canonical candidate
filenames and `panel_log.json` lineage.

Recommended all-batch art loop (50% off on every round):
  1. Round 1 new sheets at 50% off:
     python3 tools/gemini_image_batch.py submit --chapter <id> --sheets-missing --count 2 [--live] [--wait]
     python3 tools/gemini_image_batch.py collect --chapter <id> --wait   # if submitted without --wait
  2. QA critique sheets -> finalize PASSes (`tools/finalize.py --sheet <ref> --candidate <k>`),
     apply source fixes to ALL FAIL sheet prompts, then submit Round 2 batch for unfinalized sheets:
     python3 tools/gemini_image_batch.py submit --chapter <id> --sheets-missing --count 1 --live --wait
  3. Round 1 panels at 50% off (after all required sheets are finalized):
     python3 tools/gemini_image_batch.py submit --chapter <id> --all-slides --count 1 [--live] [--wait]
  4. QA critique ALL Round 1 panels -> crop mattes (`check_frame.py`), finalize PASSes,
     apply source fixes to ALL FAIL panels (both prompt copies + storyboard/plan/Hindi),
     then submit Round 2 batch for all unfinalized slides at 50% off:
     python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --count 1 --live --wait
  5. Repeat QA -> finalize PASSes -> Round 3 batch (`--slides-missing --count 1 --live --wait`,
     max 3 paid rounds per target).
  6. Multi-angle video variations at 50% off (2x `2K` `2x2` grids per finalized slide =
     8 sliced camera angles + 1 hero = 9 images/slide; auto-sliced on collect):
     python3 tools/gemini_image_batch.py submit --chapter <id> --variations-missing [--live] [--wait]
     python3 tools/gemini_image_batch.py slice  --chapter <id>   # deterministic $0 re-slice

Key config: reads `GEMINI_IMAGE_API_KEY` or `GEMINI_API_KEY` from environment
or repo-root `.env` (same key used by `tools/generate_audio_gemini.py`).
Default is dry-run ($0, no network, runs full prescan + ref-gate + prompt-sync + round-budget checks).

Exit codes:
  0 = ok / dry-run clean / batch collected
  1 = prescan failed, missing refs, prompt mismatch, round budget exhausted, API error, or batch failed/incomplete
  2 = bad invocation
"""

from __future__ import annotations

import argparse
import base64
import re
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS_DIR.parent
STUDIO_DIR = PROJECT_ROOT / "studio"
for _p in (str(TOOLS_DIR), str(STUDIO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bundle as bundle_mod  # noqa: E402
import image_gen as ig  # noqa: E402
import server as server_mod  # noqa: E402
import studio_loop as sloop  # noqa: E402

SUCCEEDED_STATES = {
    "JOB_STATE_SUCCEEDED",
    "BATCH_STATE_SUCCEEDED",
    "JOB_STATE_PARTIALLY_SUCCEEDED",
    "BATCH_STATE_PARTIALLY_SUCCEEDED",
}

FAILED_STATES = {
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
    "BATCH_STATE_FAILED",
    "BATCH_STATE_CANCELLED",
    "BATCH_STATE_EXPIRED",
}

TERMINAL_STATES = SUCCEEDED_STATES | FAILED_STATES

DEFAULT_MAX_ROUNDS = 3
DEFAULT_VARIATION_GRIDS = 2       # 2 x (2x2 grid) = 8 angle variations + 1 hero = 9 images/slide
DEFAULT_VARIATION_IMAGE_SIZE = "2K"  # 2752x1536 -> 4 x ~1360x758 panels (~identical to 1K hero)
DEFAULT_MIN_VARIATION_PASS_RATE = 0.90  # >=90% of generated variations must pass audit
DEFAULT_MAX_AUDIT_REGEN_ROUNDS = 2      # automatic regeneration rounds when pass_rate < threshold
VARIATION_MAX_STRUCT_NCC = 0.78   # calibrated on Ch 0-10: sky/ground cuts reach 0.70-0.73, hero clones >=0.78
VARIATION_MAX_EDGE_NCC = 0.45     # shift-tolerant signed (gx,gy) gradient NCC: real cuts -0.07..0.37, clones >=0.45
VARIATION_EDGE_SHIFT_X = 2        # horizontal shift search (+/-2px on 32x18 grid) to catch slight crop/pan clones
VARIATION_EDGE_SHIFT_Y = 1        # vertical shift search (+/-1px on 32x18 grid)
VARIATION_MIN_ASPECT = 1.60       # 16:9 slices (~1.78); outside flags broken crop/layout
VARIATION_MAX_ASPECT = 1.95
VARIATION_DARK_EDGE_LUM = 15.0    # solid-black outer strip threshold
VARIATION_DARK_EDGE_PX = 3        # consecutive dark outer px required to flag surviving border
VARIATIONS_AUDIT_FILE = "variations_audit.json"

VARIATION_HERO_LABEL = (
    "HERO SCENE MASTER REFERENCE (keep exact character faces, ages, beards, crowns, tilaks, "
    "garments, props, bare unadorned fingers, architectural/natural style, and lighting; relocate "
    "the virtual camera boldly to 4 distinct angles and focal lengths as instructed - never repeat "
    "the hero's exact wide composition):"
)

VARIATION_STYLE_AND_GRID_RULES = (
    "CRITICAL CONTINUITY & FORMAT RULES: Treat the attached image as the locked 3D scene master "
    "reference - preserve the exact character faces, apparent ages, beards, hair, crowns, tilaks "
    "(never add new tilaks or alter existing forehead marks), garments, jewelry (keep bare "
    "unadorned fingers unless the hero shows rings), props, architectural/natural setting details, "
    "lighting, and classical Indian mythological comic-book art style (bold clean ink outlines, "
    "rich saturated colors, painterly shading, no photorealism). Keep characters in the same "
    "physical locations and relative facing within the 3D scene (never teleport characters to "
    "unrelated places), while boldly relocating the virtual camera in 3D space (close-ups, "
    "90-degree lateral profile moves, high/low tilts, and reverse-angle views naturally shift or "
    "replace the visible background landmarks). NEVER clone the hero's wide frame with minor edits, "
    "erased characters, added smoke, or a foreground pillar/tree pasted over the hero composition. "
    "MODESTY & FRAMING: Keep all garments modestly draped and camera angles strictly respectful of "
    "sacred mythology; never zoom onto any female character's chest, cleavage, midriff, waist, "
    "hips, buttocks, or lap, and keep all framing free of nudity or groin focus. "
    "LAYOUT: Render a strict edge-to-edge 2x2 grid divided into four equal 16:9 panels by crisp, "
    "thin, solid black horizontal and vertical center divider lines (about 4-6px wide). Fill the "
    "entire canvas with zero outer border or margin. STRICTLY NO text, NO panel numbers, NO letters, "
    "NO labels, NO captions, NO speech bubbles, NO watermarks anywhere in the image."
)

# Official Gemini Batch API USD rates per 1M tokens (input, text/thinking output, image output)
_BATCH_RATES_PER_1M = {
    "gemini-nano-banana-3": (0.75, 3.75, 15.00),
    "gemini-nano-banana-2.1": (0.75, 3.75, 15.00),
    "gemini-3.1-flash-lite-image": (0.125, 0.75, 15.00),
    "gemini-3.1-flash-image": (0.25, 1.50, 30.00),
}


# --- Batch ledger (per chapter) -----------------------------------------------
def ledger_path(images: Path) -> Path:
    return Path(images) / "gemini_batches.json"


def read_ledger(images: Path) -> list[dict]:
    p = ledger_path(images)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def write_ledger(images: Path, entries: list[dict]) -> None:
    Path(images).mkdir(parents=True, exist_ok=True)
    p = ledger_path(images)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, p)


# --- Low-level Gemini Files API + Batch REST helpers --------------------------
def _origin(base_url: str) -> str:
    """Strip `/v1beta` suffix to get API origin for `/upload/v1beta` & `/download/v1beta`."""
    b = base_url.rstrip("/")
    for suffix in ("/v1beta", "/v1"):
        if b.endswith(suffix):
            return b[:-len(suffix)]
    return b


def upload_bytes_resumable(
    data: bytes,
    mime_type: str,
    display_name: str,
    api_key: str,
    base_url: str,
    timeout: int = 180,
) -> dict:
    """Upload raw bytes to Gemini Files API (2-step resumable protocol).

    Returns the parsed `file` dict (`name`, `uri`, `mimeType`).
    """
    origin = _origin(base_url)
    start_url = f"{origin}/upload/v1beta/files"
    meta_bytes = json.dumps({"file": {"display_name": display_name}}).encode("utf-8")
    req_start = urllib.request.Request(
        start_url,
        data=meta_bytes,
        headers={
            "x-goog-api-key": api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(len(data)),
            "X-Goog-Upload-Header-Content-Type": mime_type,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req_start, timeout=timeout) as resp:
            upload_url = resp.headers.get("x-goog-upload-url") or resp.headers.get("X-Goog-Upload-URL")
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"Files API start HTTP {e.code}: {ig._http_body(e)}"
        ) from e
    if not upload_url:
        raise RuntimeError("Files API start returned no x-goog-upload-url header")

    req_up = urllib.request.Request(
        upload_url,
        data=data,
        headers={
            "Content-Length": str(len(data)),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req_up, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"Files API upload HTTP {e.code}: {ig._http_body(e)}"
        ) from e
    fobj = body.get("file") if isinstance(body, dict) and "file" in body else body
    if not isinstance(fobj, dict) or not (fobj.get("name") and fobj.get("uri")):
        raise RuntimeError(f"Files API upload returned unexpected body: {str(body)[:240]}")
    return fobj


def create_batch_job(
    *,
    model: str,
    input_file_name: str,
    display_name: str,
    api_key: str,
    base_url: str,
    timeout: int = 120,
) -> dict:
    """POST `{base_url}/models/{model}:batchGenerateContent` with uploaded JSONL file."""
    url = f"{base_url.rstrip('/')}/models/{model}:batchGenerateContent"
    payload = {
        "batch": {
            "display_name": display_name,
            "input_config": {
                "file_name": input_file_name,
            },
        }
    }
    return ig._post_gemini_json(url, payload, api_key, timeout=timeout)


def get_batch_job(batch_name: str, api_key: str, base_url: str,
                  timeout: int = 60) -> dict:
    """GET `{base_url}/{batch_name}` status."""
    name = batch_name.lstrip("/")
    url = f"{base_url.rstrip('/')}/{name}"
    req = urllib.request.Request(
        url,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"Batch status HTTP {e.code}: {ig._http_body(e)}"
        ) from e


def download_batch_results(file_name: str, api_key: str, base_url: str,
                           timeout: int = 300) -> str:
    """Download JSONL output file via Files API `:download?alt=media`."""
    origin = _origin(base_url)
    clean = file_name.lstrip("/")
    url = f"{origin}/download/v1beta/{clean}:download?alt=media"
    req = urllib.request.Request(url, headers={"x-goog-api-key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"Batch download HTTP {e.code}: {ig._http_body(e)}"
        ) from e


def batch_state(job: dict) -> str:
    """Extract normalized `BATCH_STATE_*` / `JOB_STATE_*` string from a Batch API operation object."""
    if not isinstance(job, dict):
        return "UNKNOWN"
    meta = job.get("metadata") or {}
    return str(meta.get("state") or job.get("state") or "UNKNOWN")


def batch_responses_file(job: dict) -> str | None:
    """Extract output responses file name if batch wrote a JSONL file."""
    if not isinstance(job, dict):
        return None
    resp = job.get("response") or {}
    dest = job.get("dest") or {}
    return (
        resp.get("responsesFile")
        or resp.get("responses_file")
        or dest.get("fileName")
        or dest.get("file_name")
    )


# --- Target resolution, round tracking & JSONL plan builder -------------------
def _target_key(kind: str, slide, sheet_ref, grid_index: int | None = None) -> tuple[str, str]:
    if kind == "variation_tile" and slide is not None:
        v = int(grid_index or sheet_ref or 1)
        return ("variation_tile", f"{int(slide)}:v{v:02d}")
    if kind == "variation_grid" and slide is not None:
        g = int(grid_index or sheet_ref or 1)
        return ("variation_grid", f"{int(slide)}:g{g}")
    if kind == "panel" and slide is not None:
        return ("panel", str(int(slide)))
    return ("sheet", str(sheet_ref or ""))


def variation_tile_filename(slide: int, var_index: int) -> str:
    return f"slide_{int(slide):02d}_var_{int(var_index):02d}.jpg"


def parse_variation_filename(filename: str) -> tuple[int, int]:
    """Parse `slide_NN_var_XX.jpg` -> `(slide_num, var_index)`."""
    m = re.fullmatch(r"slide_(\d+)_var_(\d+)\.(?:jpg|jpeg|png|webp)", Path(str(filename).strip()).name)
    if not m:
        raise ValueError(f"invalid variation filename {filename!r} (expected slide_NN_var_XX.jpg)")
    snum, vidx = int(m.group(1)), int(m.group(2))
    if snum < 1 or vidx < 1 or vidx > 16:
        raise ValueError(f"variation filename out of range: {filename!r}")
    return snum, vidx


def variation_grid_filename(slide: int, grid_index: int) -> str:
    return f"slide_{int(slide):02d}_grid_{int(grid_index)}.jpg"


def variation_slice_filenames(slide: int, grid_index: int) -> list[str]:
    base = (int(grid_index) - 1) * 4
    return [f"slide_{int(slide):02d}_var_{base + k:02d}.jpg" for k in range(1, 5)]


def _find_divider_checked(
    lum_profile: list[float], mid: int, radius: int
) -> tuple[int, int, bool]:
    """Locate a dark center divider band near `mid` (+/- radius).

    Returns `(lo_end, hi_start, found)` where `found=False` indicates no dark
    divider bar was detected (e.g., model emitted a single un-gridded scene).
    """
    n = len(lum_profile)
    lo = max(0, mid - radius)
    hi = min(n - 1, mid + radius)
    window = lum_profile[lo : hi + 1]
    min_val = min(window)
    if min_val < 45.0:
        thresh = max(45.0, min_val + 25.0)
        best_i = lo + window.index(min_val)
        start = best_i
        while start > lo and lum_profile[start - 1] <= thresh:
            start -= 1
        end = best_i
        while end < hi and lum_profile[end + 1] <= thresh:
            end += 1
        return start, end + 1, True
    return mid, mid, False


def _find_divider(lum_profile: list[float], mid: int, radius: int) -> tuple[int, int]:
    """Locate a dark center divider band near `mid` (+/- radius). Returns (lo_end, hi_start)."""
    lo_end, hi_start, _ = _find_divider_checked(lum_profile, mid, radius)
    return lo_end, hi_start


def detect_grid_dividers(grid_path: Path) -> dict:
    """Inspect a 2x2 grid image and report whether both center dividers exist ($0)."""
    from PIL import Image

    with Image.open(grid_path) as im:
        gray = im.convert("L")
        w, h = gray.size
        px = gray.load()
        ys = range(h // 10, max(h // 10 + 1, 9 * h // 10), max(1, h // 100))
        xs = range(w // 10, max(w // 10 + 1, 9 * w // 10), max(1, w // 100))
        col_lum = [sum(px[x, y] for y in ys) / len(ys) for x in range(w)]
        row_lum = [sum(px[x, y] for x in xs) / len(xs) for y in range(h)]
        vx0, vx1, v_found = _find_divider_checked(col_lum, w // 2, max(20, w // 25))
        hy0, hy1, h_found = _find_divider_checked(row_lum, h // 2, max(20, h // 25))
    return {
        "dims": [w, h],
        "vertical_found": v_found,
        "horizontal_found": h_found,
        "vertical_band": [vx0, vx1],
        "horizontal_band": [hy0, hy1],
        "ok": bool(v_found and h_found),
    }


def _has_interior_divider_seam(px, w: int, h: int) -> bool:
    """Detect a sharp edge-to-edge interior solid-black comic gutter/divider bar ($0).

    Calibrated across 2,648 production variation slices (0% false positives):
    requires a contiguous near-black band (>=6px on full-res slices, <=3% of axis)
    spanning >=98% of the full edge-to-edge image axis (mean < 12, p98 < 22) with
    clearly brighter artwork (>=55 lum) on BOTH immediate flanks, so comic wall/pillar
    ink strokes (<=5px) and dark night scenes do not trip it.
    """
    if w < 120 or h < 80:
        return False

    def _scan_axis(length: int, span: int, get_px) -> bool:
        lo = max(12, length // 12)
        hi = min(length - 13, 11 * length // 12)
        if hi <= lo:
            return False
        step = max(1, span // 80)
        samples = list(range(0, span, step))
        if samples[-1] != span - 1:
            samples.append(span - 1)
        if len(samples) < 12:
            return False
        p98_idx = max(0, int(len(samples) * 0.98) - 1)

        dark_mask = [False] * length
        means: dict[int, float] = {}
        for i in range(lo, hi + 1):
            vals = sorted(get_px(i, s) for s in samples)
            m = sum(vals) / len(vals)
            means[i] = m
            if m < 12.0 and vals[p98_idx] < 22:
                dark_mask[i] = True

        min_band = max(6, int(length * 0.0045)) if length >= 600 else 4
        max_band = max(18, int(length * 0.03))
        i = lo
        while i <= hi:
            if not dark_mask[i]:
                i += 1
                continue
            j = i
            while j <= hi and dark_mask[j]:
                j += 1
            band_w = j - i
            if min_band <= band_w <= max_band:
                left_x = max(0, i - 8)
                right_x = min(length - 1, j + 7)
                l_mean = means.get(left_x)
                if l_mean is None:
                    l_mean = sum(get_px(left_x, s) for s in samples) / len(samples)
                r_mean = means.get(right_x)
                if r_mean is None:
                    r_mean = sum(get_px(right_x, s) for s in samples) / len(samples)
                if l_mean >= 55.0 and r_mean >= 55.0:
                    return True
            i = j
        return False

    if _scan_axis(w, h, lambda x, y: px[x, y]):
        return True
    if _scan_axis(h, w, lambda y, x: px[x, y]):
        return True
    return False


def _check_variation_geometry(
    path: Path,
    *,
    min_aspect: float = VARIATION_MIN_ASPECT,
    max_aspect: float = VARIATION_MAX_ASPECT,
    dark_lum: float = VARIATION_DARK_EDGE_LUM,
    dark_px: int = VARIATION_DARK_EDGE_PX,
) -> list[str]:
    """Run deterministic $0 geometry/border/divider-seam checks on one sliced variation panel."""
    from PIL import Image

    issues: list[str] = []
    with Image.open(path) as im:
        gray = im.convert("L")
        w, h = gray.size
        if w <= 0 or h <= 0:
            return ["empty_image"]
        ar = w / float(h)
        if ar < min_aspect or ar > max_aspect:
            issues.append("bad_aspect")
        px = gray.load()
        xs = range(w // 10, max(w // 10 + 1, 9 * w // 10), max(1, w // 80))
        ys = range(h // 10, max(h // 10 + 1, 9 * h // 10), max(1, h // 80))
        n_check = min(dark_px, w // 4, h // 4)
        if n_check > 0 and len(xs) > 0 and len(ys) > 0:
            top_dark = all(sum(px[x, k] for x in xs) / len(xs) < dark_lum for k in range(n_check))
            bot_dark = all(sum(px[x, h - 1 - k] for x in xs) / len(xs) < dark_lum for k in range(n_check))
            lft_dark = all(sum(px[k, y] for y in ys) / len(ys) < dark_lum for k in range(n_check))
            rgt_dark = all(sum(px[w - 1 - k, y] for y in ys) / len(ys) < dark_lum for k in range(n_check))
            if top_dark or bot_dark or lft_dark or rgt_dark:
                issues.append("dark_border")
        if _has_interior_divider_seam(px, w, h):
            issues.append("interior_divider")
    return issues


def slice_grid_2x2(
    grid_path: Path,
    out_dir: Path,
    *,
    slide: int,
    grid_index: int = 1,
    quality: int = 93,
) -> list[dict]:
    """Deterministically slice a 2x2 variation grid into 4 borderless 16:9 panels.

    Detects thin dark horizontal/vertical center divider bars near the image
    midpoints and trims a small inner safety pad (~0.4%, min 4px) plus any thin
    solid-black outer frame (<=2%/side) so zero black slivers remain.
    """
    try:
        from PIL import Image  # lazy import keeps non-grid paths stdlib-only
    except ImportError as e:
        raise RuntimeError(
            "Pillow is required for 2x2 variation grid slicing (pip install pillow)"
        ) from e

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(grid_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        gray = rgb.convert("L")
        px = gray.load()

        ys = range(h // 10, max(h // 10 + 1, 9 * h // 10), max(1, h // 100))
        xs = range(w // 10, max(w // 10 + 1, 9 * w // 10), max(1, w // 100))
        col_lum = [sum(px[x, y] for y in ys) / len(ys) for x in range(w)]
        row_lum = [sum(px[x, y] for x in xs) / len(xs) for y in range(h)]

        vx0, vx1, v_found = _find_divider_checked(col_lum, w // 2, max(20, w // 25))
        hy0, hy1, h_found = _find_divider_checked(row_lum, h // 2, max(20, h // 25))
        divider_ok = bool(v_found and h_found)

        # Trim any thin solid-black outer border baked around the 2x2 grid (<=2%/side).
        def _trim_lo(prof: list[float], cap: int) -> int:
            i = 0
            while i < cap and prof[i] < 18.0:
                i += 1
            return (i + 2) if i > 0 else 0

        def _trim_hi(prof: list[float], cap: int) -> int:
            n = len(prof)
            i = 0
            while i < cap and prof[n - 1 - i] < 18.0:
                i += 1
            return n - (i + 2) if i > 0 else n

        ox0 = _trim_lo(col_lum, max(4, w // 50))
        ox1 = _trim_hi(col_lum, max(4, w // 50))
        oy0 = _trim_lo(row_lum, max(4, h // 50))
        oy1 = _trim_hi(row_lum, max(4, h // 50))

        pad_x = max(4, int(w * 0.004))
        pad_y = max(4, int(h * 0.004))

        boxes = [
            (ox0, oy0, max(ox0 + 1, vx0 - pad_x), max(oy0 + 1, hy0 - pad_y)),
            (min(ox1 - 1, vx1 + pad_x), oy0, ox1, max(oy0 + 1, hy0 - pad_y)),
            (ox0, min(oy1 - 1, hy1 + pad_y), max(ox0 + 1, vx0 - pad_x), oy1),
            (min(ox1 - 1, vx1 + pad_x), min(oy1 - 1, hy1 + pad_y), ox1, oy1),
        ]
        names = variation_slice_filenames(slide, grid_index)
        out: list[dict] = []
        for fname, box in zip(names, boxes):
            crop = rgb.crop(box)
            dest = out_dir / fname
            crop.save(dest, format="JPEG", quality=quality)
            out.append({
                "file": fname,
                "path": str(dest),
                "dims": list(crop.size),
                "divider_ok": divider_ok,
            })
        return out


def build_variation_tile_prompt(
    slide_entry: dict,
    var_index: int,
    *,
    defect_rules: list[str] | None = None,
    closest_ref: str = "",
    attempt: int = 1,
    custom_role: str = "",
    extra: str = "",
) -> str:
    """Build a single-tile 16:9 variation redo prompt anchored to a finalized hero slide.

    Replaces ONE flagged `slide_NN_var_XX.jpg` without touching sibling tiles in the same 2x2 grid.
    """
    title = str(slide_entry.get("title") or f"Slide {slide_entry.get('slide', '')}").strip()
    location = str(slide_entry.get("location") or "").strip()
    chars = [
        str(sub.get("name") or sub.get("ref") or "").strip()
        for sub in slide_entry.get("subjects") or []
        if sub.get("kind") != "scene" and (sub.get("name") or sub.get("ref"))
    ]
    base_desc = str(slide_entry.get("muse_prompt") or "").strip()
    if len(base_desc) > 520:
        base_desc = base_desc[:517].rsplit(" ", 1)[0] + "..."

    c1 = chars[0] if chars else "the main subject"
    c2 = chars[1] if len(chars) >= 2 else c1
    slot_roles = {
        1: f"Tight head-and-shoulders close-up angled 35-45 degrees off the hero axis on {c1} (face, crown/hair, shoulders filling >=55% of frame height).",
        2: (
            f"Tight over-the-shoulder medium close-up past one character's shoulder framing {c2} chest-up in sharp focus."
            if len(chars) >= 2
            else f"Tight 90-degree pure side-profile chest-up close-up of {c1} facing left or right across the frame."
        ),
        3: (
            f"Opposite-side counter-angle close-up rotated 55-70 degrees placing {c2} on the opposite third facing across the frame."
            if len(chars) >= 2
            else f"Tight three-quarter medium close-up of {c1} from the opposite side showing expression, gesture, and lateral architectural/landscape depth."
        ),
        4: "Tight macro detail insert focused on hands, ceremonial gesture, sacred prop, weapon grip, scroll, or setting motif (>=65% of frame; strictly NO objectifying female chest/cleavage/midriff/hip/lap crop).",
        5: f"Close heroic low-angle medium shot angled 25-35 degrees upward at {c1} (and staged companions if nearby) with vaulted architecture or sky rising overhead.",
        6: "Steep 50-degree overhead high-corner crane shot looking diagonally down across the staged character(s) and floor/ground geometry.",
        7: f"90-degree lateral medium shot of the staged character(s) in crisp side-profile interaction across the scene.",
        8: "Tight atmospheric environmental B-roll angle or alternate dramatic perspective matching the exact setting, palette, and lighting (never an empty wide clone with staged characters erased).",
    }
    alt_slot_roles = {
        1: f"Extreme tight 85mm close-up of {c1} angled sharply from the opposite side with shallow-depth background architecture/foliage filling >=65% of frame height.",
        2: f"Steep 55-degree high-corner diagonal medium close-up looking down onto {c2} with floor/ground texture filling the frame (horizon completely off-frame).",
        3: f"Dramatic low-angle upward 3/4 portrait of {c1} from knee-level looking past foreground pillars/foliage toward sky or vaulted ceiling.",
        4: "Tight 100mm macro insert on a secondary sacred prop, carved architectural frieze, drifting incense/oil lamp, or weathered stone/foliage texture (>=70% of frame).",
        5: f"Pure 90-degree side-profile tight bust close-up of {c1} placed on the far left or right third facing into open negative space.",
        6: "Low ground-level diagonal lead-in shot tucked beside stone steps, columns, or trail edge looking sharply across the scene in steep perspective.",
        7: f"Reverse counter-angle over-the-shoulder close-up rotated 120 degrees from the hero axis showing {c2} reacting across the frame.",
        8: "Tight backlit silhouette/rim-lit architectural or canopy detail (torana, spire, flame, river reflection, or carved motif filling >=65% of frame).",
    }
    rules_list = list(defect_rules or [])
    custom_clean = str(custom_role or "").strip()
    if int(attempt) >= 2 and "near_duplicate" in rules_list:
        alt_desc = alt_slot_roles.get(
            int(var_index),
            "Radically relocated cinematic camera angle (tight close-up, steep overhead, or pure 90-degree profile) distinct from the hero and prior variations.",
        )
        if custom_clean:
            role_desc = (
                f"{alt_desc} Keep the audio-contextual story focus: {custom_clean}"
            )
        else:
            role_desc = alt_desc
    elif custom_clean:
        role_desc = custom_clean
    else:
        role_desc = slot_roles.get(int(var_index), "Distinct cinematic multi-angle camera shot of the exact same hero moment.")

    dup_ref_note = f" of {closest_ref}" if (closest_ref and closest_ref.strip()) else ""
    rule_fixes = {
        "physics_anomaly": "Ensure strict physical and spatial coherence: every hand, wrist, arm, and weapon MUST visibly attach to its own rightful owner's body; ZERO detached/dangling limbs, ZERO objects clipping through walls/bodies, ZERO unsupported floating mundane objects.",
        "anatomy_or_prop": "Ensure clean human anatomy (exact 2 arms, 5 fingers per hand unless the hero depicts a multi-armed deity) and preserve the HERO's exact signature props without swapping or floating weapons.",
        "character_drift": "Lock 100% character identity, gender, age, facial hair, skin tone, garment colors, and headgear (e.g., bare-headed vs crowned) to the HERO MASTER REFERENCE; do not duplicate or erase staged characters.",
        "broken_grid": "Render ONE single full-bleed 16:9 widescreen image filling edge-to-edge with ZERO black divider bars, ZERO black borders, and ZERO adjacent panel slivers.",
        "text_leak": "Render ZERO visible text, letters, numbers, captions, watermarks, or speech bubbles anywhere in the frame.",
        "modesty_or_body_crop": "Keep all attire modest, culturally respectful, and fully consistent with the HERO; zero nudity, wardrobe malfunctions, or objectifying crops.",
        "near_duplicate": (
            f"CRITICAL DISTINCTNESS REPAIR: The previous variation was rejected as a near-duplicate{dup_ref_note}. "
            "Do NOT reuse that framing, camera distance, horizon height, or layout. Relocate the virtual camera dramatically "
            "(tight crop, steep overhead/low-angle tilt, 90-degree profile, or macro insert) so the silhouette, scale, and geometry are unmistakably distinct from the HERO and all sibling variations."
        ),
        "dark_border": "Render ONE full-bleed 16:9 widescreen image filling edge-to-edge with ZERO black outer borders, letterbox bars, or dark margin strips.",
        "interior_divider": "Render ONE single unified 16:9 scene with ZERO black interior divider lines, panel seams, or multi-panel splits.",
        "bad_aspect": "Render ONE full-bleed 16:9 widescreen image filling the entire horizontal frame with zero square/vertical cropping or side padding.",
        "layout_missing_divider": "Render ONE single full-bleed 16:9 widescreen image (NOT a 2x2 grid) with zero divider lines, gutters, or outer borders.",
    }
    fix_lines = [rule_fixes[r] for r in rules_list if r in rule_fixes]
    cast_line = f"Staged characters: {', '.join(chars)}." if chars else "Architectural/environmental scene."
    loc_line = f" Location: {location}." if location else ""

    parts = [
        f"Using the attached finalized hero illustration for '{title}'{loc_line} ({cast_line}) as the locked 3D scene master reference"
        + (f" - scene summary: {base_desc}" if base_desc else "")
        + f", generate ONE single full-bleed 16:9 widescreen camera-angle variation (slot {int(var_index):02d}):",
        f"CAMERA ANGLE: {role_desc}",
        "HARD STYLE & CONTINUITY LOCK: Match the exact classical Indian graphic-novel ink linework, warm color palette, lighting, costumes, crowns/hair, and setting of the HERO MASTER REFERENCE. Single full-bleed 16:9 image ONLY (NOT a 2x2 grid, NO black divider bars, NO borders, STRICTLY NO text, letters, labels, or watermarks).",
    ]
    if fix_lines:
        parts.append("MANDATORY DEFECT REPAIRS:\n- " + "\n- ".join(fix_lines))
    if extra and extra.strip():
        parts.append(f"Additional direction: {extra.strip()}")
    return "\n\n".join(parts)


def build_variation_grid_prompt(
    slide_entry: dict,
    grid_index: int,
    *,
    custom_prompt: str = "",
    extra: str = "",
) -> str:
    """Build a multi-angle 2x2 variation grid prompt anchored to a finalized hero slide.

    Grid 1 (Pack A -> var_01..04): intimate/dialogue coverage (tight CU, tight OTS/90-deg profile,
    opposite-side counter-angle CU, macro detail insert).
    Grid 2 (Pack B -> var_05..08): dynamic/spatial coverage (close heroic low-angle, steep overhead
    high-corner, 90-deg lateral profile medium, tight environmental B-roll close-up).
    """
    if custom_prompt and custom_prompt.strip():
        body = custom_prompt.strip()
        if extra and extra.strip():
            body = f"{body}\nAdditional direction: {extra.strip()}"
        if "STRICTLY NO text" not in body:
            body = f"{body}\n\n{VARIATION_STYLE_AND_GRID_RULES}"
        return body

    title = str(slide_entry.get("title") or f"Slide {slide_entry.get('slide', '')}").strip()
    location = str(slide_entry.get("location") or "").strip()
    chars = [
        str(sub.get("name") or sub.get("ref") or "").strip()
        for sub in slide_entry.get("subjects") or []
        if sub.get("kind") != "scene" and (sub.get("name") or sub.get("ref"))
    ]
    base_desc = str(slide_entry.get("muse_prompt") or "").strip()
    if len(base_desc) > 520:
        base_desc = base_desc[:517].rsplit(" ", 1)[0] + "..."

    cast_line = (
        f"Staged characters: {', '.join(chars)}."
        if chars else "No named close-up characters (architectural/environmental scene)."
    )
    loc_line = f" Location: {location}." if location else ""
    ctx = (
        f"Using the attached finalized hero illustration for '{title}'{loc_line} ({cast_line}) "
        f"as the locked 3D scene master reference"
        + (f" - scene summary: {base_desc}" if base_desc else "")
        + ", generate a 2x2 grid of four dramatically different camera angles of this exact same moment:\n"
    )

    pack = ((int(grid_index) - 1) % 2) + 1
    if pack == 1:
        if len(chars) >= 2:
            c1, c2 = chars[0], chars[1]
            quads = (
                f"- TOP-LEFT PANEL (Tight Head-and-Shoulders Close-Up): Camera pushed tightly in and "
                f"angled 35-45 degrees off the hero axis onto {c1} on the left third. {c1}'s head, "
                "crown/hair, and shoulders MUST fill at least 55% of the frame height (no full-body "
                "standing/seated framing), with matching background softly out of focus behind.\n"
                f"- TOP-RIGHT PANEL (Tight Over-the-Shoulder Medium Close-Up): Camera pushed close "
                f"behind one character's draped shoulder and back of head (filling 35-40% of one edge), "
                f"framing {c2} (or {c1}) chest-up in sharp focus across the frame (tight chest-up OTS, "
                "NEVER the hero's full-body wide view).\n"
                f"- BOTTOM-LEFT PANEL (Opposite-Side Off-Center Counter-Angle Close-Up): Camera rotated "
                f"55-70 degrees to the opposite side placing {c2} on the RIGHT third (opposite side of "
                "frame from TOP-LEFT) in a tight head-and-shoulders close-up filling >=55% of frame "
                "height, facing across the frame toward the other character.\n"
                "- BOTTOM-RIGHT PANEL (Detail Insert - Prop, Hands, or Setting): Tight macro insert "
                "where hands, gesture, ritual fire, palm-leaf scroll, brass oil lamp, weapon grip, or "
                "focal prop fills >=65% of the frame (strictly NO female torso, chest, cleavage, "
                "midriff, waist, hip, or lap crops, and no nudity/groin focus).\n"
            )
        elif len(chars) == 1:
            c1 = chars[0]
            quads = (
                f"- TOP-LEFT PANEL (Tight Head-and-Shoulders Close-Up): Tight close-up angled 35-45 degrees "
                f"off the hero axis on {c1}; face, crown/hair, eyes, and shoulders MUST fill >=55% of the "
                "frame height (no full-body framing).\n"
                f"- TOP-RIGHT PANEL (Tight 90-Degree Pure Side-Profile Close-Up): Relocate the camera a "
                f"full 90 degrees laterally so {c1} is framed chest-up in crisp pure side profile "
                "(head and shoulders filling >=55% of frame height, facing strictly left or right across "
                "the frame, replacing the hero's front-facing backdrop with lateral depth - NEVER a "
                "slight zoom of the hero).\n"
                f"- BOTTOM-LEFT PANEL (Tight Over-the-Shoulder Reverse View): Camera tucked closely behind "
                f"{c1}'s draped shoulder and back of head (occupying 35-40% of one edge) looking strictly "
                "outward along their gaze at what they face (balustrade, valley, altar, court, or horizon).\n"
                f"- BOTTOM-RIGHT PANEL (Detail Insert - Prop, Hands, or Setting): Tight macro insert where "
                f"{c1}'s hands, gesture, ritual fire, palm-leaf scroll, brass oil lamp, or focal prop/motif "
                "fills >=65% of the frame (strictly NO female torso, chest, cleavage, midriff, waist, hip, "
                "or lap crops, and no nudity/groin focus).\n"
            )
        else:
            quads = (
                "- TOP-LEFT PANEL (Extreme Ground-Level Vertical Tilt): Camera placed at ground or water "
                "level tilted sharply 50 degrees upward at ONE towering spire, gateway, cliff, or ancient "
                "tree canopy filling >=60% of the frame against sky (NEVER a wide eye-level panorama).\n"
                "- TOP-RIGHT PANEL (Tight 100mm Telephoto Focal Close-Up): Tight compressed telephoto "
                "framing isolating ONE central architectural or natural landmark (carved torana gate, "
                "temple shikhara, altar, bridge, or lotus pool) filling >=70% of the frame.\n"
                "- BOTTOM-LEFT PANEL (Reverse-Axis Inside-Out Perspective): Relocate the camera 120-180 "
                "degrees to the opposite side of the courtyard, riverbank, or clearing looking BACK "
                "across the scene so horizon and landmark alignment are completely inverted from the hero.\n"
                "- BOTTOM-RIGHT PANEL (Extreme Macro Atmospheric Detail): Tight macro foreground insert "
                "of carved sandstone relief, glowing brass oil lamps, water ripples, garlands, or banners "
                "filling >=70% of the frame.\n"
            )
    else:
        if len(chars) >= 2:
            c1, c2 = chars[0], chars[1]
            quads = (
                f"- TOP-LEFT PANEL (Close Heroic Low-Angle Medium): Move the camera CLOSE and low "
                f"(waist-up/knee-up, NOT hero wide distance) tilted steeply 40 degrees upward at {c1} "
                "(filling >=55% of frame height) towering against carved arches, ceiling beams, canopy, "
                "or sky filling the upper frame.\n"
                "- TOP-RIGHT PANEL (Steep 50-Degree Overhead High-Corner Down-Tilt): Camera perched high "
                "overhead in an upper corner looking steeply downward so the horizon disappears off the "
                "top edge and patterned floor, path, courtyard, mat, or stream fills >=75% of the frame "
                "around the characters.\n"
                f"- BOTTOM-LEFT PANEL (90-Degree Lateral Medium Two-Shot): Relocate the camera a full 90 "
                f"degrees to the side edge of the scene so {c1} and {c2} face each other across the frame "
                "in waist-up medium profile (filling >=50% of frame height), rotating the hero's backdrop "
                "completely out of view (NEVER paste a pillar or tree onto the hero's wide angle).\n"
                "- BOTTOM-RIGHT PANEL (Tight Environmental B-Roll Close-Up): 85mm close-up isolating ONE "
                "evocative setting motif from the scene (flickering brass oil lamp and flower petals, "
                "curling yajna smoke and embers, carved sandstone archway in golden sunbeams, rippling "
                "water, or sunlit blossoms/foliage) filling >=65% of the frame with no full-body "
                "characters (NEVER reuse the hero's wide composition with characters removed).\n"
            )
        elif len(chars) == 1:
            c1 = chars[0]
            quads = (
                f"- TOP-LEFT PANEL (Close Heroic Low-Angle Medium): Move the camera CLOSE and low "
                f"(waist-up/knee-up, NOT hero wide distance) tilted steeply 40 degrees upward at {c1} "
                "(filling >=55% of frame height) towering against arches, ceiling beams, canopy, or sky.\n"
                "- TOP-RIGHT PANEL (Steep 50-Degree Overhead High-Corner Down-Tilt): Camera perched high "
                "overhead looking steeply downward so the horizon disappears off the top edge and floor, "
                f"terrace, path, mat, or stream fills >=75% of the frame around {c1}.\n"
                f"- BOTTOM-LEFT PANEL (Opposite-Quarter Waist-Up Action Shot): Move the camera 60-90 "
                f"degrees around to {c1}'s opposite side at tight waist-up medium distance (filling >=55% "
                "of frame height) emphasizing gesture, expression, and directional rim light against a "
                "completely rotated backdrop (NEVER paste a pillar or tree onto the hero's wide angle).\n"
                "- BOTTOM-RIGHT PANEL (Tight Environmental B-Roll Close-Up): 85mm close-up isolating ONE "
                "evocative setting motif from the scene (flickering brass diya, curling altar smoke and "
                "embers, carved stone balustrade/arch in sunbeams, rippling water, or sunlit forest "
                "blossoms) filling >=65% of the frame with no character (NEVER reuse the hero's wide "
                "composition with the character erased).\n"
            )
        else:
            quads = (
                "- TOP-LEFT PANEL (Tight Diagonal Low-Angle Corridor/Edge Lead-In): Low camera tucked "
                "closely along one stone wall, riverbank steps, or forest trail edge looking sharply "
                "diagonally down receding pillars, trunks, or arches in deep perspective (zero centered "
                "wide panorama).\n"
                "- TOP-RIGHT PANEL (Steep 50-Degree Overhead High-Angle Overlook): Horizon pushed "
                "completely off the top edge so paths, courtyards, rivers, or roofs fill >=80% of the "
                "frame directly from above.\n"
                "- BOTTOM-LEFT PANEL (Close Backlit Architectural/Canopy Silhouette): Camera relocated "
                "close to a parapet, archway, or boulder framing one bold backlit tower, torana, or "
                "ancient tree filling >=55% of the frame against dramatic sunlit clouds or sky.\n"
                "- BOTTOM-RIGHT PANEL (Tight 85mm Environmental Mood Close-Up): Isolate ONE atmospheric "
                "detail (drifting altar smoke catching light shafts, glowing oil lamps reflecting on "
                "water, carved temple frieze, or wind-swept blossoms) filling >=70% of the frame - NEVER "
                "repeat the hero's full wide panorama.\n"
            )

    if extra and extra.strip():
        quads += f"\nAdditional direction: {extra.strip()}\n"
    return f"{ctx}{quads}\n{VARIATION_STYLE_AND_GRID_RULES}"


def summarize_usage(rows: list[dict], model: str) -> dict:
    """Aggregate Gemini API usageMetadata across batch rows and estimate Batch USD."""
    prompt_tok = 0
    cand_tok = 0
    img_tok = 0
    counted = 0
    for row in rows:
        resp = row.get("response") if isinstance(row, dict) else None
        if not isinstance(resp, dict):
            resp = row if isinstance(row, dict) else {}
        u = resp.get("usageMetadata")
        if not isinstance(u, dict) or not u:
            continue
        counted += 1
        prompt_tok += int(u.get("promptTokenCount") or 0)
        cand_tok += int(u.get("candidatesTokenCount") or 0)
        for det in u.get("candidatesTokensDetails") or []:
            if isinstance(det, dict) and str(det.get("modality") or "").upper() == "IMAGE":
                img_tok += int(det.get("tokenCount") or 0)
    think_text_tok = max(0, cand_tok - img_tok)
    mdl_l = (model or "").lower()
    rates = _BATCH_RATES_PER_1M["gemini-nano-banana-3"]
    for k, r in _BATCH_RATES_PER_1M.items():
        if k in mdl_l:
            rates = r
            break
    est_usd = (
        prompt_tok * rates[0]
        + think_text_tok * rates[1]
        + img_tok * rates[2]
    ) / 1_000_000.0
    return {
        "responses_with_usage": counted,
        "prompt_tokens": prompt_tok,
        "text_thinking_tokens": think_text_tok,
        "image_output_tokens": img_tok,
        "est_batch_usd": round(est_usd, 4),
    }


def _image_feature_vecs(
    path: Path, size: tuple[int, int] = (32, 18)
) -> tuple[list[float], float, list[list[float]], list[list[float]]]:
    """Return normalized grayscale structural vector + 2D signed (gx, gy) gradient grids."""
    import math
    from PIL import Image

    def _norm(vals: list[float]) -> tuple[list[float], float]:
        mean = sum(vals) / (len(vals) or 1)
        centered = [v - mean for v in vals]
        mag = math.sqrt(sum(v * v for v in centered))
        if mag < 1e-6:
            return [mean], 0.0
        return [v / mag for v in centered], mag

    w, h = size
    with Image.open(path) as im:
        gray_sm = im.convert("L").resize(size, Image.Resampling.BILINEAR)
        px = gray_sm.load()
        lum = [float(px[x, y]) for y in range(h) for x in range(w)]
        gv, gm = _norm(lum)
        # Signed finite-difference gradients on the 32x18 grid avoid the sky-top / inked-bottom
        # unsigned texture-density bias of FIND_EDGES while preserving real structural edges.
        gx = [
            [lum[y * w + x + 1] - lum[y * w + x] for x in range(w - 1)]
            for y in range(h - 1)
        ]
        gy = [
            [lum[(y + 1) * w + x] - lum[y * w + x] for x in range(w - 1)]
            for y in range(h - 1)
        ]
    return gv, gm, gx, gy


def _vec_ncc(v1: list[float], m1: float, v2: list[float], m2: float) -> float:
    if m1 == 0.0 and m2 == 0.0:
        return 1.0 if abs(v1[0] - v2[0]) < 2.0 else 0.0
    if m1 == 0.0 or m2 == 0.0:
        return 0.0
    return sum(a * b for a, b in zip(v1, v2))


def _sgrad_ncc_shifted(
    gx1: list[list[float]],
    gy1: list[list[float]],
    gx2: list[list[float]],
    gy2: list[list[float]],
    *,
    max_dx: int = VARIATION_EDGE_SHIFT_X,
    max_dy: int = VARIATION_EDGE_SHIFT_Y,
) -> float:
    """Shift-tolerant signed (gx, gy) gradient cosine similarity (catches slightly shifted clones)."""
    import math

    h = len(gx1)
    w = len(gx1[0]) if h else 0
    if h <= 0 or w <= 0:
        return 0.0
    best = -1.0
    for dy in range(-max_dy, max_dy + 1):
        y0a, y1a = max(0, dy), min(h, h + dy)
        y0b = max(0, -dy)
        n_rows = y1a - y0a
        if n_rows <= 0:
            continue
        for dx in range(-max_dx, max_dx + 1):
            x0a, x1a = max(0, dx), min(w, w + dx)
            x0b = max(0, -dx)
            n_cols = x1a - x0a
            if n_cols <= 0:
                continue
            sa = sb = ab = 0.0
            for i in range(n_rows):
                r1x, r1y = gx1[y0a + i], gy1[y0a + i]
                r2x, r2y = gx2[y0b + i], gy2[y0b + i]
                for j in range(n_cols):
                    xa, xb = x0a + j, x0b + j
                    a1, a2 = r1x[xa], r1y[xa]
                    b1, b2 = r2x[xb], r2y[xb]
                    sa += a1 * a1 + a2 * a2
                    sb += b1 * b1 + b2 * b2
                    ab += a1 * b1 + a2 * b2
            if sa > 1e-6 and sb > 1e-6:
                val = ab / math.sqrt(sa * sb)
            else:
                val = 0.0
            if val > best:
                best = val
    return best if best > -1.0 else 0.0


def image_similarity(path_a: Path, path_b: Path) -> tuple[float, float]:
    """Compute `(struct_ncc, edge_ncc)` between two images ($0, Pillow-only).

    `struct_ncc` is full-frame 32x18 grayscale NCC; `edge_ncc` is shift-tolerant
    signed `(gx, gy)` gradient NCC on the same 32x18 grid.
    """
    gv1, gm1, gx1, gy1 = _image_feature_vecs(path_a)
    gv2, gm2, gx2, gy2 = _image_feature_vecs(path_b)
    return (
        round(_vec_ncc(gv1, gm1, gv2, gm2), 4),
        round(_sgrad_ncc_shifted(gx1, gy1, gx2, gy2), 4),
    )


def _standalone_tile_indices(images: Path, slide: int) -> set[int]:
    """Return variation indices whose latest render in `panel_log.json` is a standalone `variation_tile`.

    Prevents a freshly redone single-tile 16:9 variation from inheriting `layout_missing_divider`
    from an older un-gridded `slide_NN_grid_G.jpg` still sitting on disk.
    """
    latest_grid: dict[int, tuple[float, int]] = {}
    latest_tile: dict[int, tuple[float, int]] = {}
    for seq, row in enumerate(_read_panel_log(images)):
        if not isinstance(row, dict) or row.get("slide") is None:
            continue
        try:
            if int(row["slide"]) != int(slide):
                continue
        except (TypeError, ValueError):
            continue
        kind = row.get("kind")
        ts = float(row.get("at") or 0.0)
        if kind == "variation_grid" and row.get("grid_index") is not None:
            g = int(row["grid_index"])
            if (ts, seq) >= latest_grid.get(g, (-1.0, -1)):
                latest_grid[g] = (ts, seq)
        elif kind == "variation_tile" and row.get("var_index") is not None:
            v = int(row["var_index"])
            if (ts, seq) >= latest_tile.get(v, (-1.0, -1)):
                latest_tile[v] = (ts, seq)
    standalone: set[int] = set()
    for v, t_stamp in latest_tile.items():
        g = ((v - 1) // 4) + 1
        g_stamp = latest_grid.get(g)
        if g_stamp is None or t_stamp > g_stamp:
            standalone.add(v)
    return standalone


def audit_slide_variations(
    images: Path,
    slide: int,
    *,
    max_struct_ncc: float = VARIATION_MAX_STRUCT_NCC,
    max_edge_ncc: float = VARIATION_MAX_EDGE_NCC,
    preserved_visual_flags: dict[str, str] | None = None,
) -> dict:
    """Measure structural integrity & perceptual distinctness of slide variations ($0).

    Checks (in order):
    1. Grid divider integrity on `slide_NN_grid_G.jpg` (when present): flags all
       4 slices of a grid that lacked a dark vertical or horizontal center bar
       (`layout_missing_divider`).
    2. Per-slice geometry (`bad_aspect` outside 1.60..1.95, `dark_border` for
       surviving >=3px solid-black outer strip).
    3. Preserved `visual_qa` flags recorded via `flag-variations`.
    4. Perceptual distinctness (`struct_ncc >= max_struct_ncc` or `edge_ncc >=
       max_edge_ncc` against `slide_NN_final.jpg` or any earlier accepted slice).
    """
    import re

    images = Path(images)
    hero = images / f"slide_{int(slide):02d}_final.jpg"
    pat = re.compile(rf"^slide_{int(slide):02d}_var_(\d+)\.(?:jpg|jpeg|png)$", re.I)
    var_files: list[tuple[int, Path]] = []
    if images.is_dir():
        for p in images.iterdir():
            if not p.is_file() or p.stat().st_size <= 0:
                continue
            m = pat.match(p.name)
            if m:
                var_files.append((int(m.group(1)), p))
    var_files.sort(key=lambda t: t[0])

    # Inspect source 2x2 grids (when present) to catch missing center dividers.
    grid_dividers: dict[int, dict] = {}
    bad_divider_grids: set[int] = set()
    if images.is_dir():
        gpat = re.compile(rf"^slide_{int(slide):02d}_grid_(\d+)\.(?:jpg|jpeg|png)$", re.I)
        for gp in sorted(images.iterdir()):
            if not gp.is_file() or gp.stat().st_size <= 0:
                continue
            gm = gpat.match(gp.name)
            if gm:
                gidx = int(gm.group(1))
                info = detect_grid_dividers(gp)
                grid_dividers[gidx] = info
                if not info["ok"]:
                    bad_divider_grids.add(gidx)

    accepted_refs: list[tuple[str, tuple[list[float], float, list[list[float]], list[list[float]]]]] = []
    if hero.is_file() and hero.stat().st_size > 0:
        accepted_refs.append((hero.name, _image_feature_vecs(hero)))

    vflags = preserved_visual_flags or {}
    items: list[dict] = []
    kept: list[str] = []
    flagged: list[str] = []
    structural_flagged = 0
    visual_flagged = 0

    standalone_tiles = _standalone_tile_indices(images, slide)

    for var_num, vp in var_files:
        gidx = ((var_num - 1) // 4) + 1
        issues = _check_variation_geometry(vp)
        if gidx in bad_divider_grids and var_num not in standalone_tiles:
            issues.insert(0, "layout_missing_divider")

        vfeat = _image_feature_vecs(vp)
        worst_struct = -1.0
        worst_edge = -1.0
        closest_ref = ""
        worst_score = -2.0
        for rname, rfeat in accepted_refs:
            sncc = _vec_ncc(vfeat[0], vfeat[1], rfeat[0], rfeat[1])
            encc = _sgrad_ncc_shifted(vfeat[2], vfeat[3], rfeat[2], rfeat[3])
            score = max(sncc - max_struct_ncc, encc - max_edge_ncc)
            if score > worst_score:
                worst_score = score
                worst_struct = sncc
                worst_edge = encc
                closest_ref = rname

        if issues:
            status = issues[0]
            structural_flagged += 1
            rec = {
                "file": vp.name,
                "status": status,
                "issues": issues,
                "struct_ncc": round(worst_struct, 4) if accepted_refs else 0.0,
                "edge_ncc": round(worst_edge, 4) if accepted_refs else 0.0,
                "closest_ref": closest_ref,
            }
            flagged.append(vp.name)
        elif vp.name in vflags:
            visual_flagged += 1
            rec = {
                "file": vp.name,
                "status": "visual_qa",
                "visual_qa_reason": vflags[vp.name],
                "struct_ncc": round(worst_struct, 4) if accepted_refs else 0.0,
                "edge_ncc": round(worst_edge, 4) if accepted_refs else 0.0,
                "closest_ref": closest_ref,
            }
            flagged.append(vp.name)
        else:
            is_dup = bool(
                accepted_refs and (worst_struct >= max_struct_ncc or worst_edge >= max_edge_ncc)
            )
            rec = {
                "file": vp.name,
                "status": "near_duplicate" if is_dup else "pass",
                "struct_ncc": round(worst_struct, 4) if accepted_refs else 0.0,
                "edge_ncc": round(worst_edge, 4) if accepted_refs else 0.0,
                "closest_ref": closest_ref,
            }
            if is_dup:
                flagged.append(vp.name)
            else:
                kept.append(vp.name)
                accepted_refs.append((vp.name, vfeat))
        items.append(rec)

    out = {
        "slide": int(slide),
        "hero": hero.name if hero.is_file() else None,
        "total_variations": len(var_files),
        "kept_count": len(kept),
        "flagged_count": len(flagged),
        "structural_flagged_count": structural_flagged,
        "visual_flagged_count": visual_flagged,
        "kept": kept,
        "flagged": flagged,
        "variations": items,
    }
    if grid_dividers:
        out["grid_dividers"] = {str(k): v["ok"] for k, v in sorted(grid_dividers.items())}
    return out


def audit_chapter_variations(
    images: Path,
    slides: list[int] | None = None,
    *,
    max_struct_ncc: float = VARIATION_MAX_STRUCT_NCC,
    max_edge_ncc: float = VARIATION_MAX_EDGE_NCC,
    min_pass_rate: float = DEFAULT_MIN_VARIATION_PASS_RATE,
    write_report: bool = True,
    reset_visual_flags: bool = False,
) -> dict:
    """Audit sliced variations across a chapter and optionally persist `variations_audit.json`."""
    import re

    images = Path(images)
    audit_path = images / VARIATIONS_AUDIT_FILE
    existing_slides: dict[str, dict] = {}
    if audit_path.is_file():
        try:
            prev = json.loads(audit_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and isinstance(prev.get("slides"), dict):
                existing_slides = dict(prev["slides"])
        except (json.JSONDecodeError, OSError):
            pass

    if slides is None:
        found: set[int] = set()
        if images.is_dir():
            for p in images.iterdir():
                m = re.match(r"^slide_(\d+)_var_\d+\.(?:jpg|jpeg|png)$", p.name, re.I)
                if m:
                    found.add(int(m.group(1)))
        slide_list = sorted(found)
    else:
        slide_list = sorted({int(s) for s in slides})

    for snum in slide_list:
        preserved: dict[str, str] = {}
        if not reset_visual_flags:
            prev_rec = existing_slides.get(str(snum))
            if isinstance(prev_rec, dict):
                for vr in prev_rec.get("variations") or []:
                    if isinstance(vr, dict) and vr.get("status") == "visual_qa" and vr.get("file"):
                        preserved[str(vr["file"])] = str(vr.get("visual_qa_reason") or "visual_qa")
        existing_slides[str(snum)] = audit_slide_variations(
            images,
            snum,
            max_struct_ncc=max_struct_ncc,
            max_edge_ncc=max_edge_ncc,
            preserved_visual_flags=preserved,
        )

    ordered = {k: existing_slides[k] for k in sorted(existing_slides, key=lambda x: int(x))}
    total_vars = sum(int(v.get("total_variations") or 0) for v in ordered.values())
    total_kept = sum(int(v.get("kept_count") or 0) for v in ordered.values())
    total_flagged = sum(int(v.get("flagged_count") or 0) for v in ordered.values())
    total_struct_flagged = sum(int(v.get("structural_flagged_count") or 0) for v in ordered.values())
    total_visual_flagged = sum(int(v.get("visual_flagged_count") or 0) for v in ordered.values())
    pass_rate = round(total_kept / total_vars, 4) if total_vars else 1.0
    meets_min_pass_rate = (
        (total_kept / total_vars >= float(min_pass_rate))
        if (total_vars and float(min_pass_rate) > 0)
        else True
    )
    report = {
        "thresholds": {
            "max_struct_ncc": max_struct_ncc,
            "max_edge_ncc": max_edge_ncc,
            "min_aspect": VARIATION_MIN_ASPECT,
            "max_aspect": VARIATION_MAX_ASPECT,
            "dark_edge_lum": VARIATION_DARK_EDGE_LUM,
            "dark_edge_px": VARIATION_DARK_EDGE_PX,
            "min_pass_rate": float(min_pass_rate),
        },
        "audited_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "slides_audited": len(ordered),
        "total_variations": total_vars,
        "kept_count": total_kept,
        "flagged_count": total_flagged,
        "structural_flagged_count": total_struct_flagged,
        "visual_flagged_count": total_visual_flagged,
        "pass_rate": pass_rate,
        "min_pass_rate": float(min_pass_rate),
        "meets_min_pass_rate": meets_min_pass_rate,
        "slides": ordered,
    }
    if write_report and ordered:
        images.mkdir(parents=True, exist_ok=True)
        tmp = audit_path.with_name(
            f".{audit_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        )
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, audit_path)
    return report


def flag_variations(
    images: Path,
    filenames: list[str],
    *,
    reason: str = "visual_qa",
    clear: bool = False,
) -> dict:
    """Apply or clear `visual_qa` flags on specific `slide_NN_var_XX.jpg` files in `variations_audit.json`."""
    import re

    images = Path(images)
    audit_path = images / VARIATIONS_AUDIT_FILE
    if not audit_path.is_file():
        audit_chapter_variations(images, write_report=True)
    prev = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else {}
    slides_map = prev.get("slides") if isinstance(prev, dict) else {}
    if not isinstance(slides_map, dict):
        slides_map = {}

    by_slide: dict[int, set[str]] = {}
    invalid: list[str] = []
    for raw in filenames:
        fn = Path(str(raw).strip()).name
        if not fn:
            continue
        m = re.match(r"^slide_(\d+)_var_\d+\.(?:jpg|jpeg|png)$", fn, re.I)
        if not m:
            invalid.append(fn)
            continue
        by_slide.setdefault(int(m.group(1)), set()).add(fn)
    if invalid:
        raise ValueError(f"invalid variation filename(s): {', '.join(invalid)}")

    touched: list[int] = sorted(by_slide)
    for snum in touched:
        skey = str(snum)
        srec = slides_map.get(skey)
        preserved: dict[str, str] = {}
        if isinstance(srec, dict):
            for vr in srec.get("variations") or []:
                if isinstance(vr, dict) and vr.get("status") == "visual_qa" and vr.get("file"):
                    preserved[str(vr["file"])] = str(vr.get("visual_qa_reason") or "visual_qa")
        for fn in by_slide[snum]:
            if clear:
                preserved.pop(fn, None)
            else:
                preserved[fn] = reason or "visual_qa"
        slides_map[skey] = audit_slide_variations(
            images,
            snum,
            preserved_visual_flags=preserved,
        )

    ordered = {k: slides_map[k] for k in sorted(slides_map, key=lambda x: int(x))}
    report = {
        "thresholds": prev.get("thresholds") or {
            "max_struct_ncc": VARIATION_MAX_STRUCT_NCC,
            "max_edge_ncc": VARIATION_MAX_EDGE_NCC,
            "min_aspect": VARIATION_MIN_ASPECT,
            "max_aspect": VARIATION_MAX_ASPECT,
            "dark_edge_lum": VARIATION_DARK_EDGE_LUM,
            "dark_edge_px": VARIATION_DARK_EDGE_PX,
        },
        "audited_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "slides_audited": len(ordered),
        "total_variations": sum(int(v.get("total_variations") or 0) for v in ordered.values()),
        "kept_count": sum(int(v.get("kept_count") or 0) for v in ordered.values()),
        "flagged_count": sum(int(v.get("flagged_count") or 0) for v in ordered.values()),
        "structural_flagged_count": sum(int(v.get("structural_flagged_count") or 0) for v in ordered.values()),
        "visual_flagged_count": sum(int(v.get("visual_flagged_count") or 0) for v in ordered.values()),
        "slides": ordered,
    }
    if ordered:
        tmp = audit_path.with_name(
            f".{audit_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        )
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, audit_path)
    return {
        "updated_slides": touched,
        "action": "cleared" if clear else "flagged",
        "files": sorted({fn for s in by_slide.values() for fn in s}),
        "kept_count": report["kept_count"],
        "flagged_count": report["flagged_count"],
        "visual_flagged_count": report["visual_flagged_count"],
        "audit_file": str(audit_path),
    }


def build_variation_contact_sheets(
    images: Path,
    *,
    out_dir: Path | None = None,
    slides: list[int] | None = None,
    per_sheet: int = 4,
) -> dict:
    """Build compact ~1280px contact sheets of Hero + sliced `var_01..08` for low-token visual QA ($0)."""
    import re
    from PIL import Image, ImageDraw

    images = Path(images)
    audit_path = images / VARIATIONS_AUDIT_FILE
    audit = audit_chapter_variations(images, slides=slides, write_report=not audit_path.is_file())
    if audit_path.is_file():
        try:
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    if slides is None:
        found: set[int] = set()
        if images.is_dir():
            for p in images.iterdir():
                m = re.match(r"^slide_(\d+)_var_\d+\.(?:jpg|jpeg|png)$", p.name, re.I)
                if m:
                    found.add(int(m.group(1)))
        slide_list = sorted(found)
    else:
        slide_list = sorted({int(s) for s in slides})

    dest_dir = Path(out_dir) if out_dir else (images / "_qa_sheets")
    dest_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale sheets in default _qa_sheets dir so subagent reads only current run
    for old in dest_dir.glob("qa_sheet_*.jpg"):
        old.unlink(missing_ok=True)

    per_sheet = max(1, min(8, int(per_sheet)))
    hero_w, hero_h = 304, 171
    var_w, var_h = 224, 126
    gap = 6
    row_h = var_h * 2 + gap + 24
    sheet_w = 12 + hero_w + 14 + 4 * var_w + 3 * gap + 12  # ~1260px wide

    sheets_written: list[dict] = []
    for chunk_idx in range(0, len(slide_list), per_sheet):
        chunk = slide_list[chunk_idx : chunk_idx + per_sheet]
        sheet_h = 12 + len(chunk) * row_h
        canvas = Image.new("RGB", (sheet_w, sheet_h), (24, 24, 28))
        draw = ImageDraw.Draw(canvas)
        for r_i, snum in enumerate(chunk):
            y0 = 10 + r_i * row_h
            srec = (audit.get("slides") or {}).get(str(snum)) or {}
            status_by_fn = {
                str(v.get("file")): str(v.get("status") or "pass")
                for v in (srec.get("variations") or [])
                if isinstance(v, dict)
            }
            hero_p = images / f"slide_{snum:02d}_final.jpg"
            hy = y0 + 18 + (var_h * 2 + gap - hero_h) // 2
            draw.text((14, y0 + 2), f"Slide {snum:02d} HERO", fill=(255, 224, 130))
            if hero_p.is_file():
                with Image.open(hero_p) as him:
                    canvas.paste(him.convert("RGB").resize((hero_w, hero_h), Image.Resampling.LANCZOS), (12, hy))
            vx_base = 12 + hero_w + 14
            for v_idx in range(1, 9):
                fn = f"slide_{snum:02d}_var_{v_idx:02d}.jpg"
                vp = images / fn
                col = (v_idx - 1) % 4
                row = (v_idx - 1) // 4
                x = vx_base + col * (var_w + gap)
                y = y0 + 18 + row * (var_h + gap)
                st = status_by_fn.get(fn, "missing")
                if vp.is_file():
                    with Image.open(vp) as vim:
                        tile = vim.convert("RGB").resize((var_w, var_h), Image.Resampling.LANCZOS)
                    if st != "pass":
                        # Dim skipped tiles slightly so visual QA focuses on unflagged kept panels
                        tile = Image.blend(tile, Image.new("RGB", (var_w, var_h), (20, 20, 24)), 0.55)
                    canvas.paste(tile, (x, y))
                tag = f"S{snum:02d}_v{v_idx:02d}" + (f" [SKIP:{st}]" if st != "pass" else "")
                bar_col = (140, 35, 35) if st != "pass" else (18, 22, 30)
                draw.rectangle([x, y, x + min(var_w, 8 + len(tag) * 6), y + 14], fill=bar_col)
                draw.text((x + 3, y + 2), tag, fill=(255, 235, 190) if st == "pass" else (255, 210, 210))
        out_path = dest_dir / f"qa_sheet_{chunk[0]:02d}_{chunk[-1]:02d}.jpg"
        canvas.save(out_path, format="JPEG", quality=84)
        sheets_written.append({
            "path": str(out_path),
            "slides": chunk,
            "dims": [sheet_w, sheet_h],
        })
    return {
        "out_dir": str(dest_dir),
        "sheets": sheets_written,
        "slides_count": len(slide_list),
        "kept_count": audit.get("kept_count", 0),
        "flagged_count": audit.get("flagged_count", 0),
        "structural_flagged_count": audit.get("structural_flagged_count", 0),
        "visual_flagged_count": audit.get("visual_flagged_count", 0),
    }


def _read_panel_log(images: Path) -> list[dict]:
    p = Path(images) / "panel_log.json"
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def count_paid_rounds(images: Path) -> dict[tuple[str, str], int]:
    """Count non-failed paid rounds already spent per target `(kind, id)`.

    Counts each non-failed Gemini Batch submission once per target (even if
    `--count 2` produced 2 candidates in that round), plus any non-batch
    real-time panel renders in `panel_log.json`.
    """
    counts: dict[tuple[str, str], int] = {}
    for entry in read_ledger(images):
        if entry.get("state") in FAILED_STATES:
            continue
        failed_keys = set(entry.get("failed_keys") or [])
        seen_in_batch: set[tuple[str, str]] = set()
        for it in entry.get("items") or []:
            if not isinstance(it, dict):
                continue
            if it.get("key") in failed_keys:
                continue
            tk = _target_key(
                it.get("kind", "panel"),
                it.get("slide"),
                it.get("sheet_ref"),
                it.get("var_index") or it.get("grid_index"),
            )
            if tk[1]:
                seen_in_batch.add(tk)
        for tk in seen_in_batch:
            counts[tk] = counts.get(tk, 0) + 1
    for row in _read_panel_log(images):
        if not isinstance(row, dict) or row.get("slide") is None:
            continue
        if row.get("transport") == "batchGenerateContent":
            continue
        tk = ("panel", str(int(row["slide"])))
        counts[tk] = counts.get(tk, 0) + 1
    return counts


def last_rendered_prompts(images: Path) -> dict[tuple[str, str], str]:
    """Return the most recently rendered effective prompt per target `(kind, id)`."""
    last: dict[tuple[str, str], str] = {}
    for row in _read_panel_log(images):
        if not isinstance(row, dict) or row.get("slide") is None:
            continue
        if row.get("prompt"):
            last[("panel", str(int(row["slide"])))] = str(row["prompt"])
    for entry in read_ledger(images):
        if entry.get("state") in FAILED_STATES:
            continue
        failed_keys = set(entry.get("failed_keys") or [])
        for it in entry.get("items") or []:
            if not isinstance(it, dict) or it.get("key") in failed_keys:
                continue
            tk = _target_key(
                it.get("kind", "panel"),
                it.get("slide"),
                it.get("sheet_ref"),
                it.get("var_index") or it.get("grid_index"),
            )
            if tk[1] and it.get("prompt"):
                last[tk] = str(it["prompt"])
    return last


def audit_batch_plan(images: Path, items: list[dict]) -> list[str]:
    """Return non-fatal advisory warnings (e.g. unchanged prompt on Round 2+)."""
    prev_prompts = last_rendered_prompts(images)
    warnings: list[str] = []
    seen: set[tuple[str, str]] = set()
    for it in items:
        tk = _target_key(
            it.get("kind", "panel"),
            it.get("slide"),
            it.get("sheet_ref"),
            it.get("var_index") or it.get("grid_index"),
        )
        if tk in seen:
            continue
        seen.add(tk)
        label = it.get("label") or it.get("key")
        for pw in it.get("prescan_warnings") or []:
            warnings.append(f"{label}: {pw}")
        prev = prev_prompts.get(tk)
        if prev and prev == it.get("prompt") and not it.get("edit_from"):
            rnd = int(it.get("round") or 2)
            if rnd == 2:
                warnings.append(
                    f"{label}: prompt unchanged since Round 1 "
                    "(ok only for one composition re-roll; verify QA source fix was saved)"
                )
            else:
                warnings.append(
                    f"{label}: prompt unchanged on Round {rnd} "
                    "(comic-art-critique requires a cited source fix after Round 2)"
                )
    return warnings


def _load_variation_plan_specs(
    outputs: Path, chapter: str
) -> tuple[dict[int, dict[int, str]], dict[int, dict[int, dict]], dict[int, int]]:
    """Read optional `variation_plan_<chapter>.json` into per-slide grids, slots, and counts."""
    vp_path = Path(outputs) / chapter / f"variation_plan_{chapter}.json"
    if not vp_path.is_file():
        return {}, {}, {}
    try:
        raw = json.loads(vp_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}, {}, {}
    slides_map = raw.get("slides") if isinstance(raw, dict) else None
    if not isinstance(slides_map, dict):
        return {}, {}, {}
    grid_prompts: dict[int, dict[int, str]] = {}
    slots_by_slide: dict[int, dict[int, dict]] = {}
    grid_counts: dict[int, int] = {}
    for skey, srec in slides_map.items():
        if not isinstance(srec, dict):
            continue
        try:
            snum = int(srec.get("slide") if srec.get("slide") is not None else skey)
        except (TypeError, ValueError):
            continue
        gp = srec.get("grid_prompts")
        if isinstance(gp, dict) and gp:
            gmap: dict[int, str] = {}
            for gk, gv in gp.items():
                try:
                    gi = int(gk)
                except (TypeError, ValueError):
                    continue
                txt = str(gv or "").strip()
                if txt:
                    gmap[gi] = txt
            if gmap:
                grid_prompts[snum] = gmap
        slots = srec.get("slots")
        if isinstance(slots, list) and slots:
            smap: dict[int, dict] = {}
            for sl in slots:
                if isinstance(sl, dict) and sl.get("slot") is not None:
                    try:
                        smap[int(sl["slot"])] = sl
                    except (TypeError, ValueError):
                        pass
            if smap:
                slots_by_slide[snum] = smap
        gc = srec.get("grid_count")
        if gc is not None:
            try:
                gci = int(gc)
                if 1 <= gci <= 4:
                    grid_counts[snum] = gci
            except (TypeError, ValueError):
                pass
        elif snum in grid_prompts:
            grid_counts[snum] = max(grid_prompts[snum].keys())
    return grid_prompts, slots_by_slide, grid_counts


def plan_audit_regen_targets(
    images: Path,
    audit_report: dict,
    *,
    slides: list[int] | None = None,
    variation_grids: int = DEFAULT_VARIATION_GRIDS,
    slide_grid_counts: dict[int, int] | None = None,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
) -> tuple[list[dict], list[str]]:
    """Build targeted regeneration items for all audit-failed variations.

    - Grids with `layout_missing_divider` are regenerated as 2K `variation_grid`s
      (fixes the grid file on disk and all 4 slices in 1 request), falling back
      to standalone 1K `variation_tile`s if the grid already hit `max_rounds`.
    - All other audit failures (`near_duplicate`, `dark_border`, `interior_divider`,
      `bad_aspect`, `visual_qa`) are regenerated as targeted 1K `variation_tile`s
      so passing sibling tiles in the same 2x2 grid are preserved.

    Returns `(targets, skipped_capped)`.
    """
    images = Path(images)
    paid = count_paid_rounds(images)
    slides_map = audit_report.get("slides") if isinstance(audit_report, dict) else {}
    if not isinstance(slides_map, dict):
        return [], []
    slide_filter = {int(s) for s in slides} if slides is not None else None

    targets: list[dict] = []
    skipped_capped: list[str] = []

    def _under_cap(tk: tuple[str, str]) -> bool:
        if not max_rounds or max_rounds <= 0:
            return True
        return paid.get(tk, 0) < max_rounds

    for skey in sorted(slides_map.keys(), key=lambda x: int(x)):
        snum = int(skey)
        if slide_filter is not None and snum not in slide_filter:
            continue
        srec = slides_map[skey]
        if not isinstance(srec, dict):
            continue
        by_grid: dict[int, list[dict]] = {}
        for vr in srec.get("variations") or []:
            if not isinstance(vr, dict) or vr.get("status") == "pass":
                continue
            fn = str(vr.get("file") or "").strip()
            if not fn:
                continue
            try:
                _, vidx = parse_variation_filename(fn)
            except ValueError:
                continue
            gidx = ((vidx - 1) // 4) + 1
            by_grid.setdefault(gidx, []).append({**vr, "_vidx": vidx, "_file": fn})

        slide_max_grids = int((slide_grid_counts or {}).get(snum, variation_grids))
        for gidx in sorted(by_grid.keys()):
            fails = by_grid[gidx]
            has_missing_div = any(
                f.get("status") == "layout_missing_divider"
                or "layout_missing_divider" in (f.get("issues") or [])
                for f in fails
            )
            if has_missing_div and 1 <= gidx <= slide_max_grids:
                gtk = _target_key("variation_grid", snum, None, gidx)
                if _under_cap(gtk):
                    targets.append({"kind": "variation_grid", "slide": snum, "grid_index": gidx})
                    continue
            for f in sorted(fails, key=lambda r: r["_vidx"]):
                vidx = int(f["_vidx"])
                canon = variation_tile_filename(snum, vidx)
                ttk = _target_key("variation_tile", snum, None, vidx)
                if not _under_cap(ttk):
                    skipped_capped.append(canon)
                    continue
                status = str(f.get("status") or "").strip()
                issues = [str(x) for x in (f.get("issues") or []) if str(x)]
                rules = issues if issues else ([status] if status else [])
                targets.append({
                    "kind": "variation_tile",
                    "slide": snum,
                    "var_index": vidx,
                    "file": canon,
                    "defect_rules": rules,
                    "closest_ref": str(f.get("closest_ref") or ""),
                })

    targets.sort(
        key=lambda t: (
            int(t["slide"]),
            0 if t["kind"] == "variation_grid" else 1,
            int(t.get("grid_index") or t.get("var_index") or 0),
        )
    )
    return targets, skipped_capped


def resolve_batch_targets(
    outputs: Path,
    chapter: str,
    *,
    sheets: str | None = None,
    sheets_missing: bool = False,
    slides: str | None = None,
    all_slides: bool = False,
    slides_missing: bool = False,
    variations: bool = False,
    variations_missing: bool = False,
    variations_all: bool = False,
    variations_under: int | None = None,
    redo_variations: str | None = None,
    variations_redo_flagged: bool = False,
    variations_redo_audit_failed: bool = False,
    variation_grids: int = DEFAULT_VARIATION_GRIDS,
    explicit_variation_grids: bool = False,
    use_variation_plan: bool = True,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
) -> list[dict]:
    """Resolve CLI target selectors into studio target dicts.

    When `variations`, `variations_missing`, `variations_all`, or `variations_under`
    is set, returns `{"kind": "variation_grid", "slide": N, "grid_index": g}` items.
    When `redo_variations` or `variations_redo_flagged` is set, returns single-tile
    `{"kind": "variation_tile", "slide": N, "var_index": k, "file": ..., "defect_rules": [...]}`
    items so flagged variations are redone in place without touching sibling tiles.
    When `variations_redo_audit_failed` is set, returns `variation_grid` items for
    `layout_missing_divider` grids and `variation_tile` items for all other audit failures.
    """
    if variation_grids < 1 or variation_grids > 4:
        raise ValueError(f"--variation-grids must be 1..4 (got {variation_grids})")
    if variations_under is not None and (variations_under < 1 or variations_under > variation_grids * 4):
        raise ValueError(
            f"--variations-under must be 1..{variation_grids * 4} (got {variations_under})"
        )

    if variations and (
        variations_missing or variations_all or variations_under is not None
        or redo_variations or variations_redo_flagged or variations_redo_audit_failed
    ):
        raise ValueError(
            "do not combine --variations with --variations-missing / --variations-all / "
            "--variations-under / --redo-variations / --variations-redo-flagged / "
            "--variations-redo-audit-failed"
        )
    if variations and (sheets or sheets_missing or slides_missing):
        raise ValueError("--variations can only be combined with --slides or --all-slides")
    if variations and not (slides or all_slides):
        raise ValueError("--variations requires --slides <list> or --all-slides (or use --variations-missing)")

    base_modes = sum(
        bool(x)
        for x in (
            sheets,
            sheets_missing,
            slides,
            all_slides,
            slides_missing,
            variations_missing,
            variations_all,
            variations_under is not None,
            redo_variations,
            variations_redo_flagged,
            variations_redo_audit_failed,
        )
    )
    if base_modes != 1:
        raise ValueError(
            "pass exactly one of --sheets, --sheets-missing, --slides, "
            "--all-slides, --slides-missing, --variations-missing, --variations-all, "
            "--variations-under, --redo-variations, --variations-redo-flagged, or "
            "--variations-redo-audit-failed"
        )
    b = bundle_mod.chapter_bundle(outputs, chapter)
    vp_grid_counts: dict[int, int] = {}
    if use_variation_plan and not explicit_variation_grids:
        _, _, vp_grid_counts = _load_variation_plan_specs(outputs, chapter)
    if variations_redo_audit_failed:
        images = ig.images_dir(outputs, chapter)
        audit_path = images / VARIATIONS_AUDIT_FILE
        audit_report = None
        if audit_path.is_file():
            try:
                raw = json.loads(audit_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("slides"), dict):
                    audit_report = raw
            except (json.JSONDecodeError, OSError):
                audit_report = None
        if audit_report is None:
            audit_report = audit_chapter_variations(images, write_report=False)
        regen_targets, _ = plan_audit_regen_targets(
            images,
            audit_report,
            variation_grids=variation_grids,
            slide_grid_counts=vp_grid_counts or None,
            max_rounds=max_rounds,
        )
        return regen_targets
    if redo_variations or variations_redo_flagged:
        images = ig.images_dir(outputs, chapter)
        qa_path = images / "variations_decision_qa.json"
        rules_by_file: dict[str, list[str]] = {}
        flagged_files_from_qa: list[str] = []
        if qa_path.is_file():
            try:
                qad = json.loads(qa_path.read_text(encoding="utf-8"))
                for rec in (qad.get("flagged") or []) if isinstance(qad, dict) else []:
                    fn = str(rec.get("file") or "").strip()
                    if fn:
                        flagged_files_from_qa.append(fn)
                        rules_by_file[fn] = list(rec.get("flagged_rules") or ([rec["max_rule"]] if rec.get("max_rule") else []))
                for rec in (qad.get("review") or []) if isinstance(qad, dict) else []:
                    fn = str(rec.get("file") or "").strip()
                    if fn and fn not in rules_by_file:
                        rules_by_file[fn] = list(rec.get("review_rules") or ([rec["max_rule"]] if rec.get("max_rule") else []))
            except (json.JSONDecodeError, OSError):
                pass
        if variations_redo_flagged:
            if not qa_path.is_file():
                raise ValueError(
                    f"missing {qa_path.name}; run `qa-variations --chapter {chapter} --live` first"
                )
            chosen_files = flagged_files_from_qa
        else:
            chosen_files = [x.strip() for x in str(redo_variations).split(",") if x.strip()]
        seen_tiles: set[tuple[int, int]] = set()
        out_tiles: list[dict] = []
        for fn in chosen_files:
            snum, vidx = parse_variation_filename(fn)
            if (snum, vidx) in seen_tiles:
                continue
            seen_tiles.add((snum, vidx))
            canon = variation_tile_filename(snum, vidx)
            out_tiles.append({
                "kind": "variation_tile",
                "slide": snum,
                "var_index": vidx,
                "file": canon,
                "defect_rules": rules_by_file.get(canon, []),
            })
        out_tiles.sort(key=lambda t: (t["slide"], t["var_index"]))
        return out_tiles
    if variations_missing or variations_all or variations or variations_under is not None:
        images = ig.images_dir(outputs, chapter)
        if slides:
            slide_nums = [int(x.strip()) for x in slides.split(",") if x.strip()]
        else:
            slide_nums = [
                int(s["slide"])
                for s in b.get("slides") or []
                if variations_all or variations or s.get("panel_final")
            ]
        if variations_under is not None:
            audit_path = images / VARIATIONS_AUDIT_FILE
            slides_audit: dict = {}
            if audit_path.is_file():
                try:
                    raw = json.loads(audit_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and isinstance(raw.get("slides"), dict):
                        slides_audit = raw["slides"]
                except (json.JSONDecodeError, OSError):
                    slides_audit = {}
            out_under: list[dict] = []
            for snum in slide_nums:
                srec = slides_audit.get(str(snum))
                if not isinstance(srec, dict):
                    srec = audit_slide_variations(images, snum)
                if int(srec.get("kept_count") or 0) >= int(variations_under):
                    continue
                kept_set = set(srec.get("kept") or [])
                # Target only weak grids (<3 passing slices out of 4); fallback to weakest grid.
                s_grids = int(vp_grid_counts.get(snum, variation_grids))
                grid_kept = [
                    (g, sum(1 for fn in variation_slice_filenames(snum, g) if fn in kept_set))
                    for g in range(1, s_grids + 1)
                ]
                weak = [g for g, cnt in grid_kept if cnt < 3]
                if not weak:
                    min_cnt = min(cnt for _, cnt in grid_kept)
                    weak = [g for g, cnt in grid_kept if cnt == min_cnt]
                for g in weak:
                    out_under.append({"kind": "variation_grid", "slide": snum, "grid_index": g})
            return out_under
        out: list[dict] = []
        for snum in slide_nums:
            s_grids = int(vp_grid_counts.get(snum, variation_grids))
            for g in range(1, s_grids + 1):
                if variations_missing:
                    slices = variation_slice_filenames(snum, g)
                    if all((images / fn).is_file() for fn in slices):
                        continue
                out.append({"kind": "variation_grid", "slide": snum, "grid_index": g})
        return out
    if sheets:
        return [{"kind": "sheet", "ref": x.strip()} for x in sheets.split(",") if x.strip()]
    if sheets_missing:
        # Any roster sheet missing a finalized sheet_<ref>_final.jpg (both
        # 'missing' from R1 and unfinalized 'review' sheets needing R2/R3).
        out = []
        for r in b.get("roster") or []:
            ref = r.get("flow_ref") or ""
            if ref and r.get("image_prompt") and r.get("sheet_state") != "ready":
                out.append({"kind": "sheet", "ref": ref})
        return out
    if slides:
        return [{"kind": "panel", "slide": int(x.strip())} for x in slides.split(",") if x.strip()]
    if all_slides:
        return [{"kind": "panel", "slide": int(s["slide"])} for s in b.get("slides") or []]
    # slides_missing: slides without a finalized panel image (R1 or R2/R3 QA fixes)
    return [
        {"kind": "panel", "slide": int(s["slide"])}
        for s in b.get("slides") or []
        if not s.get("panel_final")
    ]


def parse_variation_specs(raw_or_path: str) -> dict[int, dict[int, str]]:
    """Load `--variations-json` mapping slide -> [grid1_prompt, grid2_prompt] or {1: ..., 2: ...}."""
    s = str(raw_or_path or "").strip()
    if not s:
        raise ValueError("empty --variations-json value")
    p = Path(s)
    text = p.read_text(encoding="utf-8") if p.is_file() else s
    data = json.loads(text)
    if not isinstance(data, dict) or not data:
        raise ValueError("--variations-json must be a non-empty JSON object mapping slide -> grid prompts")
    parsed: dict[int, dict[int, str]] = {}
    for raw_k, val in data.items():
        tk = _parse_edit_spec_key(raw_k)
        if tk[0] != "panel":
            raise ValueError(f"--variations-json key {raw_k!r} must be a slide number (e.g. '2' or 'slide_02')")
        snum = int(tk[1])
        if isinstance(val, list):
            parsed[snum] = {i + 1: str(v).strip() for i, v in enumerate(val) if str(v).strip()}
        elif isinstance(val, dict):
            parsed[snum] = {int(gk): str(gv).strip() for gk, gv in val.items() if str(gv).strip()}
        elif isinstance(val, str) and val.strip():
            parsed[snum] = {1: val.strip()}
        else:
            raise ValueError(f"--variations-json[{raw_k!r}] must be a prompt string, list, or {{grid_index: prompt}}")
    return parsed


def _parse_edit_spec_key(raw_key: str) -> tuple[str, str]:
    """Normalize an edit-spec key (`'13'`, `'slide_13'`, `'panel:13'`, `'Dasharatha'`) to `(kind, id)`."""
    k = str(raw_key or "").strip()
    if not k:
        raise ValueError("empty target key in edit specs")
    kl = k.lower()
    if kl.startswith("panel:"):
        return ("panel", str(int(k.split(":", 1)[1].strip())))
    if kl.startswith("sheet:"):
        ref = k.split(":", 1)[1].strip()
        if not ref:
            raise ValueError(f"empty sheet ref in edit spec key {raw_key!r}")
        return ("sheet", ref)
    if k.isdigit():
        return ("panel", str(int(k)))
    if kl.startswith("slide"):
        tail = k[5:].lstrip("_-: ").strip()
        if tail.isdigit():
            return ("panel", str(int(tail)))
    return ("sheet", k)


def parse_edit_specs(raw_or_path: str) -> dict[str, dict]:
    """Load `--edits-json` from a JSON file path or inline JSON object string."""
    s = str(raw_or_path or "").strip()
    if not s:
        raise ValueError("empty --edits-json value")
    p = Path(s)
    text = p.read_text(encoding="utf-8") if p.is_file() else s
    data = json.loads(text)
    if not isinstance(data, dict) or not data:
        raise ValueError("--edits-json must be a non-empty JSON object mapping target -> {edit_from, edit_note?}")
    return data


def _resolve_edit_file(images: Path, edit_from: Path | str) -> Path | None:
    ep = Path(edit_from)
    if not ep.is_file() and not ep.is_absolute() and (images / ep).is_file():
        ep = images / ep
    return ep.resolve() if ep.is_file() else None


def build_batch_plan(
    outputs: Path,
    chapter: str,
    targets: list[dict],
    *,
    count: int,
    model: str,
    image_size: str,
    grid_image_size: str | None = None,
    tile_image_size: str | None = None,
    extra: str = "",
    allow_missing_refs: bool = False,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    smart_count: bool = False,
    edit_from: Path | str | None = None,
    edit_note: str = "",
    edit_specs: dict[str, dict] | None = None,
    variation_specs: dict[int, dict[int, str]] | None = None,
    use_variation_plan: bool = True,
) -> tuple[list[dict], list[str], dict[str, Path]]:
    """Resolve, prescan, and plan all batch items before any upload or spend.

    Returns `(items, fatal_errors, unique_ref_paths)`.
    Each item carries `key`, `dest_file`, `candidate_index`, `round`, `aspect`,
    `prompt`, `refs` (list of `(name, Path)`), `kind`, `slide`, `sheet_ref`, `label`.
    """
    h = server_mod.Handler.__new__(server_mod.Handler)
    images = ig.images_dir(outputs, chapter)

    edit_note = (edit_note or "").strip()
    if edit_specs and (edit_from or edit_note):
        return [], ["--edits-json cannot be combined with --edit-from / --edit-note"], {}
    if edit_note and not edit_from:
        return [], ["--edit-note requires --edit-from <candidate-image>"], {}
    edit_base_path: Path | None = None
    if edit_from:
        if len(targets) != 1:
            return [], [f"--edit-from requires exactly 1 target (got {len(targets)})"], {}
        edit_base_path = _resolve_edit_file(images, edit_from)
        if edit_base_path is None:
            return [], [f"--edit-from file not found: {edit_from}"], {}

    per_target_edits: dict[tuple[str, str], tuple[Path, str]] = {}
    if edit_specs is not None:
        if not isinstance(edit_specs, dict) or not edit_specs:
            return [], ["edit_specs must be a non-empty mapping of target -> {edit_from, edit_note?}"], {}
        target_keys = {
            _target_key(t.get("kind", "panel"), t.get("slide"), t.get("ref"))
            for t in targets
        }
        spec_errors: list[str] = []
        for raw_k, spec in edit_specs.items():
            try:
                tk = _parse_edit_spec_key(raw_k)
            except ValueError as e:
                spec_errors.append(f"edit_specs[{raw_k!r}]: {e}")
                continue
            if tk not in target_keys:
                spec_errors.append(f"edit_specs[{raw_k!r}]: target {tk} not in selected batch targets")
                continue
            if not isinstance(spec, dict) or not spec.get("edit_from"):
                spec_errors.append(f"edit_specs[{raw_k!r}]: requires object with non-empty 'edit_from'")
                continue
            ep = _resolve_edit_file(images, spec["edit_from"])
            if ep is None:
                spec_errors.append(f"edit_specs[{raw_k!r}]: edit_from file not found: {spec['edit_from']}")
                continue
            per_target_edits[tk] = (ep, str(spec.get("edit_note") or "").strip())
        if spec_errors:
            return [], spec_errors, {}

    b = bundle_mod.chapter_bundle(outputs, chapter)
    slides_by_num = {int(s["slide"]): s for s in b.get("slides") or []}
    paid_rounds = count_paid_rounds(images)

    plan_prompts: dict[int, str] = {}
    plan_variation_grids: dict[int, dict[int, str]] = {}
    vp_variation_grids: dict[int, dict[int, str]] = {}
    vp_variation_slots: dict[int, dict[int, dict]] = {}
    if use_variation_plan:
        vp_variation_grids, vp_variation_slots, _ = _load_variation_plan_specs(outputs, chapter)
    rp_path = Path(outputs) / chapter / f"comic_render_plan_{chapter}.json"
    if rp_path.is_file():
        try:
            rp_raw = json.loads(rp_path.read_text(encoding="utf-8"))
            for s in (rp_raw.get("slides") or []) if isinstance(rp_raw, dict) else []:
                if isinstance(s, dict) and s.get("slide") is not None:
                    sn = int(s["slide"])
                    if s.get("muse_prompt"):
                        plan_prompts[sn] = str(s["muse_prompt"])
                    vgs = s.get("variation_grids")
                    if isinstance(vgs, list) and vgs:
                        plan_variation_grids[sn] = {
                            i + 1: str(v).strip() for i, v in enumerate(vgs) if str(v).strip()
                        }
                    elif isinstance(vgs, dict) and vgs:
                        plan_variation_grids[sn] = {
                            int(gk): str(gv).strip() for gk, gv in vgs.items() if str(gv).strip()
                        }
        except (json.JSONDecodeError, OSError, ValueError):
            pass

    aerial_scene_refs: set[str] = set()
    sv_path = Path(outputs) / "sheet_verdicts.json"
    if sv_path.is_file():
        try:
            sv_raw = json.loads(sv_path.read_text(encoding="utf-8"))
            for ref_k, ent in (sv_raw.get("entities") or {}).items():
                if not isinstance(ent, dict):
                    continue
                facts = ent.get("facts") if isinstance(ent.get("facts"), dict) else {}
                if "aerial_city_plate" in str(facts.get("camera") or "").lower():
                    aerial_scene_refs.add(str(ref_k).strip().lower())
                    if ent.get("name"):
                        aerial_scene_refs.add(str(ent["name"]).strip().lower())
        except (json.JSONDecodeError, OSError):
            pass

    items: list[dict] = []
    fatals: list[str] = []
    unique_refs: dict[str, Path] = {}

    for target in targets:
        if target.get("kind") == "variation_tile":
            snum = int(target["slide"])
            vidx = int(target.get("var_index") or 1)
            s_entry = slides_by_num.get(snum)
            if not s_entry:
                fatals.append(f"Slide {snum}: not found in chapter bundle")
                continue
            hero_path = ig.panel_final(images, snum)
            if hero_path is None or not hero_path.is_file():
                fatals.append(
                    f"Slide {snum} var {vidx:02d}: missing finalized hero "
                    f"slide_{snum:02d}_final.jpg (finalize hero slide first)"
                )
                continue
            hero_resolved = hero_path.resolve()
            tk = _target_key("variation_tile", snum, None, vidx)
            spent = paid_rounds.get(tk, 0)
            if max_rounds and max_rounds > 0 and spent >= max_rounds:
                fatals.append(
                    f"Slide {snum} var {vidx:02d}: already spent {spent}/{max_rounds} "
                    "paid rounds (pass --max-rounds 0 to override)"
                )
                continue
            next_round = spent + 1
            defect_rules = list(target.get("defect_rules") or [])
            closest_ref = str(target.get("closest_ref") or "")
            custom_role = ""
            prompt_source = "default"
            slot_obj = (vp_variation_slots.get(snum) or {}).get(vidx)
            if isinstance(slot_obj, dict) and str(slot_obj.get("prompt") or "").strip():
                import variation_plan_stage as _vps
                custom_role = _vps.compose_tile_prompt_role(slot_obj)
                prompt_source = "variation_plan"
            sent_text = build_variation_tile_prompt(
                s_entry,
                vidx,
                defect_rules=defect_rules,
                closest_ref=closest_ref,
                attempt=next_round,
                custom_role=custom_role,
                extra=extra,
            )
            unique_refs[str(hero_resolved)] = hero_resolved
            dest_file = variation_tile_filename(snum, vidx)
            req_key = f"slide_{snum:02d}_var_{vidx:02d}"
            items.append({
                "key": req_key,
                "kind": "variation_tile",
                "label": f"Slide {snum} (Var {vidx:02d} Redo)",
                "slide": snum,
                "sheet_ref": None,
                "var_index": vidx,
                "defect_rules": defect_rules,
                "prompt_source": prompt_source,
                "aspect": "16:9",
                "model": model,
                "image_size": tile_image_size or image_size,
                "dest_file": dest_file,
                "candidate_index": vidx,
                "round": next_round,
                "prompt": sent_text,
                "file_override": "",
                "refs": [],
                "ref_kinds": {},
                "edit_from": str(hero_resolved),
                "edit_from_name": hero_resolved.name,
                "edit_base_label": VARIATION_HERO_LABEL,
            })
            continue

        if target.get("kind") == "variation_grid":
            snum = int(target["slide"])
            gidx = int(target.get("grid_index") or 1)
            s_entry = slides_by_num.get(snum)
            if not s_entry:
                fatals.append(f"Slide {snum}: not found in chapter bundle")
                continue
            hero_path = ig.panel_final(images, snum)
            if hero_path is None or not hero_path.is_file():
                fatals.append(
                    f"Slide {snum} grid {gidx}: missing finalized hero "
                    f"slide_{snum:02d}_final.jpg (finalize hero slide first)"
                )
                continue
            hero_resolved = hero_path.resolve()
            tk = _target_key("variation_grid", snum, None, gidx)
            spent = paid_rounds.get(tk, 0)
            if max_rounds and max_rounds > 0 and spent >= max_rounds:
                fatals.append(
                    f"Slide {snum} grid {gidx}: already spent {spent}/{max_rounds} "
                    "paid rounds (pass --max-rounds 0 to override)"
                )
                continue
            next_round = spent + 1
            custom_p = ""
            prompt_source = "default"
            if variation_specs and snum in variation_specs and gidx in variation_specs[snum]:
                custom_p = variation_specs[snum][gidx]
                prompt_source = "variations_json"
            elif snum in vp_variation_grids and gidx in vp_variation_grids[snum]:
                custom_p = vp_variation_grids[snum][gidx]
                prompt_source = "variation_plan"
            elif snum in plan_variation_grids and gidx in plan_variation_grids[snum]:
                custom_p = plan_variation_grids[snum][gidx]
                prompt_source = "render_plan"
            sent_text = build_variation_grid_prompt(
                s_entry,
                gidx,
                custom_prompt=custom_p,
                extra=extra,
            )
            unique_refs[str(hero_resolved)] = hero_resolved
            dest_file = variation_grid_filename(snum, gidx)
            req_key = f"slide_{snum:02d}_grid_{gidx}"
            items.append({
                "key": req_key,
                "kind": "variation_grid",
                "label": f"Slide {snum} (Grid {gidx})",
                "slide": snum,
                "sheet_ref": None,
                "grid_index": gidx,
                "prompt_source": prompt_source,
                "aspect": "16:9",
                "model": model,
                "image_size": grid_image_size or image_size,
                "dest_file": dest_file,
                "sliced_files": variation_slice_filenames(snum, gidx),
                "candidate_index": gidx,
                "round": next_round,
                "prompt": sent_text,
                "file_override": "",
                "refs": [],
                "ref_kinds": {},
                "edit_from": str(hero_resolved),
                "edit_from_name": hero_resolved.name,
                "edit_base_label": VARIATION_HERO_LABEL,
            })
            continue

        try:
            resolved = h._resolve_target(outputs, chapter, target)
        except (ValueError, KeyError) as e:
            fatals.append(f"{target}: {e}")
            continue

        kind = resolved.get("kind", "panel")
        num_chars = None
        is_aerial_scene = False
        caption_text = None
        if kind == "panel":
            snum = int(resolved["slide"])
            s_entry = slides_by_num.get(snum) or {}
            num_chars = sum(
                1 for sub in s_entry.get("subjects") or []
                if sub.get("kind") != "scene"
            )
            scene_names = {
                str(sub.get(k) or "").strip().lower()
                for sub in s_entry.get("subjects") or []
                if sub.get("kind") == "scene"
                for k in ("ref", "sheet", "name")
                if sub.get(k)
            }
            if s_entry.get("location"):
                scene_names.add(str(s_entry["location"]).strip().lower())
            is_aerial_scene = bool(scene_names & aerial_scene_refs)
            caption_parts = [
                str(s_entry.get(k) or "").strip()
                for k in ("on_slide_text", "answer")
                if s_entry.get(k)
            ]
            caption_text = " ".join(caption_parts) or None
        tk = _target_key(kind, resolved.get("slide"), resolved.get("sheet_ref"))
        item_edit_base, item_edit_note = per_target_edits.get(tk, (edit_base_path, edit_note))

        prescan_text = (
            item_edit_note
            if (item_edit_base is not None and item_edit_note)
            else resolved.get("prompt", "")
        )
        prescan_fatal, prescan_warn = sloop.prescan_prompt(
            prescan_text,
            resolved.get("aspect", ""),
            num_staged_faces=num_chars,
            max_faces=4 if kind == "panel" else None,
            is_aerial_scene=is_aerial_scene if item_edit_base is None else False,
            on_slide_text=caption_text,
        )
        if kind == "sheet" and item_edit_base is None:
            ent_type = "scene" if resolved.get("aspect") == "16:9" else "character"
            sh_fatal, sh_warn = sloop.prescan_sheet_prompt(
                prescan_text,
                entity_type=ent_type,
                role=str(resolved.get("label") or ""),
            )
            for f in sh_fatal:
                if f not in prescan_fatal:
                    prescan_fatal.append(f)
            for w in sh_warn:
                if w not in prescan_warn:
                    prescan_warn.append(w)
        if prescan_fatal:
            fatals.append(f"{resolved.get('label', target)}: {'; '.join(prescan_fatal)}")
            continue

        if kind == "panel":
            snum = int(resolved["slide"])
            if snum in plan_prompts and plan_prompts[snum] != resolved.get("prompt", ""):
                fatals.append(
                    f"Slide {snum}: prompt mismatch between comic_render_plan and "
                    "comic_muse_prompts (update both copies before batching)"
                )
                continue
            if not allow_missing_refs:
                s_entry = slides_by_num.get(snum) or {}
                missing_subs = [
                    sub["name"]
                    for sub in s_entry.get("subjects") or []
                    if sub.get("generatable") and sub.get("sheet_state") != "ready"
                ]
                if missing_subs:
                    fatals.append(
                        f"Slide {snum}: unfinalized ref sheets {missing_subs} "
                        "(finalize sheets first or pass --allow-missing-refs)"
                    )
                    continue

        spent = paid_rounds.get(tk, 0)
        if max_rounds and max_rounds > 0 and spent >= max_rounds:
            fatals.append(
                f"{resolved.get('label', target)}: already spent {spent}/{max_rounds} "
                "paid rounds (pass --max-rounds 0 to override)"
            )
            continue
        next_round = spent + 1

        if item_edit_base is not None:
            if item_edit_note:
                effective_prompt = (
                    f"Surgical edit of the attached base candidate image: {item_edit_note} "
                    "Preserve exact camera framing, stationary landmarks, faces, poses, "
                    "garments, and all passing elements from the base image; change ONLY "
                    "this requested detail."
                )
            else:
                effective_prompt = (
                    "Edit the attached base candidate image to match this updated scene "
                    "while preserving all passing framing, landmarks, and identities: "
                    + resolved["prompt"]
                )
            unique_refs[str(item_edit_base)] = item_edit_base
        else:
            effective_prompt = resolved["prompt"]

        cast_list = resolved.get("cast", [])
        sent_text, refs, override = ig.compose_prompt_and_refs(
            prompt=effective_prompt,
            kind=kind,
            style_which=resolved.get("style_which", "characters"),
            extra=extra,
            images=images,
            cast=cast_list,
        )
        ref_kinds = ig.ref_kinds_from_cast(cast_list)
        for _, rpath in refs:
            rkey = str(Path(rpath).resolve())
            unique_refs[rkey] = Path(rpath).resolve()

        if smart_count and kind == "panel" and item_edit_base is None:
            item_count = 2 if (next_round == 1 and (num_chars or 0) >= 3) else max(1, count)
        else:
            item_count = max(1, count)

        prefix = resolved["prefix"]
        start_idx = ig.next_candidate_index(images, prefix)
        for offset in range(item_count):
            cand_idx = start_idx + offset
            dest_file = f"{prefix}_{cand_idx}.jpg"
            req_key = f"{prefix}_{cand_idx}"
            item_rec = {
                "key": req_key,
                "kind": kind,
                "label": resolved.get("label", req_key),
                "slide": resolved.get("slide"),
                "sheet_ref": resolved.get("sheet_ref"),
                "aspect": resolved["aspect"],
                "model": model,
                "image_size": image_size,
                "dest_file": dest_file,
                "candidate_index": cand_idx,
                "round": next_round,
                "prompt": sent_text,
                "file_override": override,
                "refs": [(name, str(Path(rpath).resolve())) for name, rpath in refs],
                "ref_kinds": ref_kinds,
            }
            if item_edit_base is not None:
                item_rec["edit_from"] = str(item_edit_base)
                item_rec["edit_from_name"] = item_edit_base.name
                if item_edit_note:
                    item_rec["edit_note"] = item_edit_note
            if prescan_warn:
                item_rec["prescan_warnings"] = prescan_warn
            items.append(item_rec)
    return items, fatals, unique_refs


def build_jsonl_lines(
    items: list[dict],
    uploaded_refs: dict[str, tuple[str, str]],
) -> str:
    """Serialize planned batch items to Gemini Batch API JSONL text."""
    lines: list[str] = []
    for item in items:
        file_uri_refs = []
        for name, rpath in item["refs"]:
            uri, mt = uploaded_refs[rpath]
            file_uri_refs.append((name, uri, mt))
        edit_base_file_uri = None
        if item.get("edit_from"):
            euri, emt = uploaded_refs[item["edit_from"]]
            edit_base_file_uri = (
                item.get("edit_from_name") or Path(item["edit_from"]).name,
                euri,
                emt,
            )
        req_body = ig.build_gemini_request(
            text=item["prompt"],
            aspect=item["aspect"],
            model=item["model"],
            image_size=item["image_size"],
            file_uri_refs=file_uri_refs,
            ref_kinds=item.get("ref_kinds"),
            edit_base_file_uri=edit_base_file_uri,
            edit_base_label=item.get("edit_base_label"),
        )
        lines.append(json.dumps({"key": item["key"], "request": req_body}, ensure_ascii=False))
    return "\n".join(lines) + "\n"


def save_batch_results(
    images: Path,
    entry: dict,
    jsonl_text: str | None = None,
    inlined_responses: list[dict] | None = None,
) -> dict:
    """Decode batch responses and save images into `studio_images/` + `panel_log.json`."""
    items_by_key = {it["key"]: it for it in entry.get("items") or []}
    rows: list[dict] = []
    if jsonl_text is not None:
        for ln in jsonl_text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            rows.append(json.loads(ln))
    elif inlined_responses is not None:
        for idx, item in enumerate(inlined_responses):
            if isinstance(item, dict):
                rows.append(item)

    saved: list[dict] = []
    errors: list[dict] = []
    for idx, row in enumerate(rows):
        key = row.get("key")
        if not key and idx < len(entry.get("items") or []):
            key = entry["items"][idx]["key"]
        meta = items_by_key.get(key)
        if not meta:
            errors.append({"key": key, "error": "unknown batch key"})
            continue
        if row.get("error"):
            errors.append({"key": key, "label": meta["label"], "error": row["error"]})
            continue
        resp = row.get("response") or row
        b64, _ = ig.extract_gemini_image(resp)
        if not b64:
            errors.append({
                "key": key,
                "label": meta["label"],
                "error": ig._gemini_error_summary(resp),
            })
            continue
        dest = Path(images) / meta["dest_file"]
        ig._save_image_bytes(base64.b64decode(b64), dest)
        saved_row = {
            "key": key,
            "label": meta["label"],
            "file": meta["dest_file"],
            "path": str(dest),
        }
        if meta.get("kind") == "variation_grid" and meta.get("slide") is not None:
            gidx = int(meta.get("grid_index") or 1)
            try:
                slices = slice_grid_2x2(
                    dest, Path(images), slide=int(meta["slide"]), grid_index=gidx
                )
                saved_row["sliced_files"] = [s["file"] for s in slices]
                saved_row["sliced_dims"] = [s["dims"] for s in slices]
            except Exception as exc:
                errors.append({
                    "key": key,
                    "label": meta["label"],
                    "error": f"grid saved to {dest.name} but slicing failed: {exc}",
                })
        saved.append(saved_row)
        if meta.get("kind") in ("panel", "variation_grid", "variation_tile") and meta.get("slide") is not None:
            ref_names = [n for n, _ in meta.get("refs") or []]
            log_rec = {
                "at": time.time(),
                "provider": "gemini",
                "model": entry.get("model"),
                "size": entry.get("image_size"),
                "aspect": meta.get("aspect"),
                "kind": meta.get("kind"),
                "transport": "batchGenerateContent",
                "batch_name": entry.get("batch_name"),
                "file_attached": ref_names,
                "refs": ref_names,
                "omitted_refs": 0,
                "fallback": False,
                "fallback_reason": "",
                "prompt": meta.get("prompt", ""),
                "file_override": meta.get("file_override", ""),
            }
            if meta.get("grid_index") is not None:
                log_rec["grid_index"] = int(meta["grid_index"])
            if meta.get("var_index") is not None:
                log_rec["var_index"] = int(meta["var_index"])
            if saved_row.get("sliced_files"):
                log_rec["sliced_files"] = saved_row["sliced_files"]
            if meta.get("edit_from"):
                log_rec["edit_from"] = meta["edit_from"]
                if meta.get("edit_note"):
                    log_rec["edit_note"] = meta["edit_note"]
            ig.log_panel(Path(images), int(meta["slide"]), log_rec)
    usage_summary = summarize_usage(rows, str(entry.get("model") or ""))
    out = {"saved": saved, "errors": errors, "usage_summary": usage_summary}
    sliced_slides = sorted({
        int(it["slide"])
        for it in (entry.get("items") or [])
        if it.get("kind") == "variation_grid" and it.get("slide") is not None
    })
    redone_tile_files = [
        s["file"]
        for s in saved
        if any(
            it.get("key") == s.get("key") and it.get("kind") == "variation_tile"
            for it in (entry.get("items") or [])
        )
    ]
    redone_tile_slides = sorted({
        int(it["slide"])
        for it in (entry.get("items") or [])
        if it.get("kind") == "variation_tile" and it.get("slide") is not None
    })
    resliced_files = [
        fn
        for s in saved
        for fn in (s.get("sliced_files") or [])
    ]
    clear_flag_files = list(dict.fromkeys(redone_tile_files + resliced_files))
    if clear_flag_files:
        # Clear stale visual_qa flags on redone tiles / re-sliced grids so fresh images enter audit cleanly.
        try:
            flag_variations(Path(images), clear_flag_files, clear=True)
        except ValueError:
            pass
    audit_slides = sorted(set(sliced_slides if resliced_files else []) | set(redone_tile_slides if redone_tile_files else []))
    if audit_slides:
        out["variation_audit"] = audit_chapter_variations(
            Path(images), slides=audit_slides, write_report=True
        )
    return out


# --- Programmatic submit & collect helpers ------------------------------------
def submit_plan_live(
    outputs: Path,
    chapter: str,
    items: list[dict],
    unique_refs: dict[str, Path],
    *,
    model: str,
    image_size: str,
    api_key: str,
    base_url: str,
    round_num: int | None = None,
) -> tuple[dict, list[dict]]:
    """Upload deduplicated refs + JSONL, submit Gemini Batch job, append to ledger.

    Returns `(entry, full_ledger)`.
    """
    uploaded_refs: dict[str, tuple[str, str]] = {}
    for rkey, rpath in sorted(unique_refs.items()):
        raw = rpath.read_bytes()
        mt = ig.sniff_mime(raw)
        fobj = upload_bytes_resumable(
            raw, mt, f"{chapter}_{rpath.stem}", api_key, base_url
        )
        uploaded_refs[rkey] = (fobj["uri"], fobj.get("mimeType") or mt)
        print(f"uploaded ref: {rpath.name} -> {fobj['name']}", file=sys.stderr)

    jsonl_text = build_jsonl_lines(items, uploaded_refs)
    kind = items[0]["kind"] if items else "panel"
    inferred_round = round_num or max((int(it.get("round") or 1) for it in items), default=1)
    tag = f"{chapter}_{kind}s_r{inferred_round}_{int(time.time())}"
    jsonl_file = upload_bytes_resumable(
        jsonl_text.encode("utf-8"),
        "application/jsonl",
        f"{tag}.jsonl",
        api_key,
        base_url,
    )

    job = create_batch_job(
        model=model,
        input_file_name=jsonl_file["name"],
        display_name=f"mythologymuse-{tag}",
        api_key=api_key,
        base_url=base_url,
    )
    batch_name = job.get("name") or ""
    if not batch_name:
        raise RuntimeError(f"Batch API returned no job name: {str(job)[:300]}")

    images = ig.images_dir(outputs, chapter)
    ledger = read_ledger(images)
    entry = {
        "batch_name": batch_name,
        "chapter": chapter,
        "kind": kind,
        "round": inferred_round,
        "model": model,
        "image_size": image_size,
        "input_file": jsonl_file["name"],
        "state": batch_state(job),
        "submitted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "collected": False,
        "items": items,
    }
    ledger.append(entry)
    write_ledger(images, ledger)
    return entry, ledger


def collect_batch_entry(
    images: Path,
    ledger: list[dict],
    entry: dict,
    *,
    api_key: str,
    base_url: str,
    wait: bool = False,
    poll_s: int = 15,
) -> tuple[int, dict]:
    """Poll (if `wait`), download, decode, and save results for one ledger entry.

    Returns `(exit_code, report_dict)`.
    """
    while True:
        job = get_batch_job(entry["batch_name"], api_key, base_url)
        st = batch_state(job)
        entry["state"] = st
        write_ledger(images, ledger)
        if st in TERMINAL_STATES:
            break
        if not wait:
            return 1, {
                "batch_name": entry["batch_name"],
                "state": st,
                "collected": False,
                "note": "still running; re-run with --wait or check later",
            }
        print(f"[batch] {entry['batch_name']} state={st}; waiting {poll_s}s...",
              file=sys.stderr, flush=True)
        time.sleep(max(3, poll_s))

    if entry["state"] not in SUCCEEDED_STATES:
        return 1, {
            "batch_name": entry["batch_name"],
            "state": entry["state"],
            "error": job.get("error"),
        }

    resp_file = batch_responses_file(job)
    if resp_file:
        jsonl_text = download_batch_results(resp_file, api_key, base_url)
        res = save_batch_results(images, entry, jsonl_text=jsonl_text)
    else:
        inlined = ((job.get("response") or {}).get("inlinedResponses") or {}).get("inlinedResponses")
        if inlined is None:
            inlined = (job.get("response") or {}).get("inlinedResponses")
        res = save_batch_results(images, entry, inlined_responses=inlined or [])

    entry["collected"] = True
    entry["collected_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entry["failed_keys"] = [e["key"] for e in res["errors"] if e.get("key")]
    if res.get("usage_summary") and res["usage_summary"].get("responses_with_usage"):
        entry["usage_summary"] = res["usage_summary"]
    write_ledger(images, ledger)
    report = {
        "batch_name": entry["batch_name"],
        "round": entry.get("round"),
        "state": entry["state"],
        "saved_count": len(res["saved"]),
        "error_count": len(res["errors"]),
        "saved": res["saved"],
        "errors": res["errors"],
    }
    if res.get("usage_summary") and res["usage_summary"].get("responses_with_usage"):
        report["usage_summary"] = res["usage_summary"]
    if res.get("variation_audit"):
        va = res["variation_audit"]
        report["variation_audit"] = {
            "slides_audited": va["slides_audited"],
            "total_variations": va["total_variations"],
            "kept_count": va["kept_count"],
            "flagged_count": va["flagged_count"],
            "structural_flagged_count": va.get("structural_flagged_count", 0),
            "visual_flagged_count": va.get("visual_flagged_count", 0),
            "pass_rate": va.get("pass_rate", 1.0),
            "min_pass_rate": va.get("min_pass_rate", DEFAULT_MIN_VARIATION_PASS_RATE),
            "meets_min_pass_rate": va.get("meets_min_pass_rate", True),
            "audit_file": str(Path(images) / VARIATIONS_AUDIT_FILE),
        }
    return (0 if not res["errors"] else 1), report


def _audit_scope_stats(
    audit_report: dict,
    slides: list[int] | None = None,
) -> tuple[int, int, float, list[str]]:
    """Return `(total_vars, kept_vars, pass_rate, failed_files)` for audited scope."""
    slides_map = audit_report.get("slides") if isinstance(audit_report, dict) else {}
    if not isinstance(slides_map, dict):
        return 0, 0, 1.0, []
    slide_filter = {int(s) for s in slides} if slides is not None else None
    total = 0
    kept = 0
    failed_files: list[str] = []
    for skey in sorted(slides_map.keys(), key=lambda x: int(x)):
        if slide_filter is not None and int(skey) not in slide_filter:
            continue
        srec = slides_map[skey]
        if not isinstance(srec, dict):
            continue
        total += int(srec.get("total_variations") or 0)
        kept += int(srec.get("kept_count") or 0)
        for fn in srec.get("flagged") or []:
            failed_files.append(str(fn))
    rate = round(kept / total, 4) if total else 1.0
    return total, kept, rate, failed_files


def ensure_variation_audit_pass_rate(
    outputs: Path,
    chapter: str,
    *,
    model: str,
    grid_image_size: str = DEFAULT_VARIATION_IMAGE_SIZE,
    tile_image_size: str | None = None,
    api_key: str = "",
    base_url: str = "",
    slides: list[int] | None = None,
    min_pass_rate: float = DEFAULT_MIN_VARIATION_PASS_RATE,
    max_regen_rounds: int = DEFAULT_MAX_AUDIT_REGEN_ROUNDS,
    variation_grids: int = DEFAULT_VARIATION_GRIDS,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    extra: str = "",
    variation_specs: dict[int, dict[int, str]] | None = None,
    use_variation_plan: bool = True,
    poll_s: int = 15,
    submit_and_collect_fn=None,
) -> tuple[bool, dict, dict]:
    """Enforce >=`min_pass_rate` on `variations_audit.json`, regenerating failures automatically.

    Runs up to `max_regen_rounds` automatic batch regeneration passes while scoped
    `kept / total < min_pass_rate`, re-rolling `layout_missing_divider` grids as 2K
    `variation_grid`s and all other audit failures as targeted 1K `variation_tile`s.

    Returns `(passed, gate_summary, final_audit_report)`.
    """
    images = ig.images_dir(outputs, chapter)
    tile_sz = tile_image_size or ig.gemini_image_size(None)
    audit_rep = audit_chapter_variations(
        images,
        slides=slides,
        min_pass_rate=min_pass_rate,
        write_report=True,
    )
    init_total, init_kept, init_rate, failed_files = _audit_scope_stats(audit_rep, slides)
    total, kept, rate = init_total, init_kept, init_rate
    regen_rounds: list[dict] = []
    stopped_reason = ""
    skipped_capped_all: list[str] = []

    vp_grid_counts: dict[int, int] = {}
    if use_variation_plan:
        _, _, vp_grid_counts = _load_variation_plan_specs(outputs, chapter)

    for r_idx in range(1, max(0, int(max_regen_rounds)) + 1):
        if total == 0 or (kept / total) >= float(min_pass_rate):
            break
        regen_targets, skipped_capped = plan_audit_regen_targets(
            images,
            audit_rep,
            slides=slides,
            variation_grids=variation_grids,
            slide_grid_counts=vp_grid_counts or None,
            max_rounds=max_rounds,
        )
        skipped_capped_all = skipped_capped
        if not regen_targets:
            stopped_reason = "round_cap_reached" if skipped_capped else "no_regen_targets"
            break
        r_items, r_fatals, r_refs = build_batch_plan(
            outputs,
            chapter,
            regen_targets,
            count=1,
            model=model,
            image_size=tile_sz,
            grid_image_size=grid_image_size,
            tile_image_size=tile_sz,
            extra=extra,
            max_rounds=max_rounds,
            variation_specs=variation_specs,
            use_variation_plan=use_variation_plan,
        )
        if r_fatals or not r_items:
            regen_rounds.append({
                "regen_round": r_idx,
                "planned_targets": len(regen_targets),
                "fatal": r_fatals,
                "skipped_capped": skipped_capped,
            })
            stopped_reason = "plan_fatal"
            break

        inferred_round = max((int(it.get("round") or 1) for it in r_items), default=r_idx + 1)
        grid_count = sum(1 for it in r_items if it.get("kind") == "variation_grid")
        tile_count = sum(1 for it in r_items if it.get("kind") == "variation_tile")
        print(
            f"[audit-gate] pass_rate={kept}/{total} ({rate * 100:.1f}% < {min_pass_rate * 100:.0f}%): "
            f"auto-regenerating {len(r_items)} target(s) ({grid_count} grid(s), {tile_count} tile(s)), "
            f"regen round {r_idx}/{max_regen_rounds}...",
            file=sys.stderr,
            flush=True,
        )
        if submit_and_collect_fn is not None:
            r_rc, r_rep = submit_and_collect_fn(r_items, r_refs, inferred_round)
        else:
            batch_sz = grid_image_size if (grid_count and not tile_count) else tile_sz
            r_entry, r_ledger = submit_plan_live(
                outputs,
                chapter,
                r_items,
                r_refs,
                model=model,
                image_size=batch_sz,
                api_key=api_key,
                base_url=base_url,
                round_num=inferred_round,
            )
            r_rc, r_rep = collect_batch_entry(
                images,
                r_ledger,
                r_entry,
                api_key=api_key,
                base_url=base_url,
                wait=True,
                poll_s=poll_s,
            )

        audit_rep = audit_chapter_variations(
            images,
            slides=slides,
            min_pass_rate=min_pass_rate,
            write_report=True,
        )
        total, kept, rate, failed_files = _audit_scope_stats(audit_rep, slides)
        round_rec = {
            "regen_round": r_idx,
            "batch_name": r_rep.get("batch_name") if isinstance(r_rep, dict) else None,
            "planned_targets": len(r_items),
            "grids": grid_count,
            "tiles": tile_count,
            "saved_count": r_rep.get("saved_count", 0) if isinstance(r_rep, dict) else 0,
            "error_count": r_rep.get("error_count", 0) if isinstance(r_rep, dict) else 0,
            "rc": r_rc,
            "kept_after": kept,
            "total_after": total,
            "pass_rate_after": rate,
            "skipped_capped": skipped_capped,
        }
        if isinstance(r_rep, dict) and r_rep.get("usage_summary"):
            round_rec["usage_summary"] = r_rep["usage_summary"]
        regen_rounds.append(round_rec)
        if r_rc != 0 and not round_rec["saved_count"]:
            stopped_reason = "batch_failed"
            break

    passed = (total == 0) or ((kept / total) >= float(min_pass_rate))
    if not passed and not stopped_reason:
        stopped_reason = "max_regen_rounds_exhausted"
    summary = {
        "min_pass_rate": float(min_pass_rate),
        "max_regen_rounds": int(max_regen_rounds),
        "scope_slides": slides,
        "initial_kept": init_kept,
        "initial_total": init_total,
        "initial_pass_rate": init_rate,
        "final_kept": kept,
        "final_total": total,
        "final_pass_rate": rate,
        "passed": passed,
        "regen_rounds_run": len(regen_rounds),
        "regen_rounds": regen_rounds,
        "remaining_failed_files": failed_files,
        **({"skipped_capped": skipped_capped_all} if skipped_capped_all else {}),
        **({"stopped_reason": stopped_reason} if stopped_reason else {}),
    }
    return passed, summary, audit_rep


# --- CLI commands -------------------------------------------------------------
def cmd_submit(args) -> int:
    if args.min_audit_pass_rate < 0.0 or args.min_audit_pass_rate > 1.0:
        print(
            f"bad invocation: --min-audit-pass-rate must be between 0.0 and 1.0 (got {args.min_audit_pass_rate})",
            file=sys.stderr,
        )
        return 2
    if args.max_audit_regen_rounds < 0:
        print(
            f"bad invocation: --max-audit-regen-rounds must be >= 0 (got {args.max_audit_regen_rounds})",
            file=sys.stderr,
        )
        return 2
    explicit_vgrids = args.variation_grids is not None
    eff_vgrids = int(args.variation_grids) if explicit_vgrids else DEFAULT_VARIATION_GRIDS
    use_vplan = not bool(getattr(args, "ignore_variation_plan", False))
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
        targets = resolve_batch_targets(
            outputs,
            args.chapter,
            sheets=args.sheets,
            sheets_missing=args.sheets_missing,
            slides=args.slides,
            all_slides=args.all_slides,
            slides_missing=args.slides_missing,
            variations=args.variations,
            variations_missing=args.variations_missing,
            variations_all=args.variations_all,
            variations_under=args.variations_under,
            redo_variations=args.redo_variations,
            variations_redo_flagged=args.variations_redo_flagged,
            variations_redo_audit_failed=args.variations_redo_audit_failed,
            variation_grids=eff_vgrids,
            explicit_variation_grids=explicit_vgrids,
            use_variation_plan=use_vplan,
            max_rounds=args.max_rounds,
        )
    except ValueError as e:
        print(f"bad invocation: {e}", file=sys.stderr)
        return 2

    if not targets:
        out_empty = {"chapter": args.chapter, "targets": 0, "note": "nothing to submit"}
        if args.variations_missing and args.min_audit_pass_rate > 0:
            images_dir = ig.images_dir(outputs, args.chapter)
            va_path = images_dir / VARIATIONS_AUDIT_FILE
            if va_path.is_file():
                try:
                    va = json.loads(va_path.read_text(encoding="utf-8"))
                    tot, kpt, pr, _ = _audit_scope_stats(va)
                    if tot > 0 and (kpt / tot) < args.min_audit_pass_rate:
                        out_empty["audit_warning"] = (
                            f"existing variations pass rate is {kpt}/{tot} ({pr * 100:.1f}% < "
                            f"{args.min_audit_pass_rate * 100:.0f}%); run with "
                            "--variations-redo-audit-failed --live --wait to regenerate failures"
                        )
                except (json.JSONDecodeError, OSError):
                    pass
        print(json.dumps(out_empty))
        return 0

    has_variation_grids = any(t.get("kind") == "variation_grid" for t in targets)
    has_variation_tiles = any(t.get("kind") == "variation_tile" for t in targets)
    is_variation_batch = all(t.get("kind") in ("variation_grid", "variation_tile") for t in targets)
    if is_variation_batch and (args.edit_from or args.edit_note or args.edits_json):
        print(
            "bad invocation: variation mode cannot be combined with "
            "--edit-from / --edit-note / --edits-json",
            file=sys.stderr,
        )
        return 2
    if args.edits_json and (args.edit_from or args.edit_note):
        print("bad invocation: --edits-json cannot be combined with --edit-from / --edit-note", file=sys.stderr)
        return 2
    if args.edit_note and not args.edit_from:
        print("bad invocation: --edit-note requires --edit-from", file=sys.stderr)
        return 2
    if args.edit_from and len(targets) != 1:
        print(
            f"bad invocation: --edit-from requires exactly 1 target (got {len(targets)})",
            file=sys.stderr,
        )
        return 2

    edit_specs = None
    if args.edits_json:
        try:
            edit_specs = parse_edit_specs(args.edits_json)
        except (ValueError, json.JSONDecodeError, OSError) as e:
            print(f"bad --edits-json: {e}", file=sys.stderr)
            return 2

    variation_specs = None
    if args.variations_json:
        try:
            variation_specs = parse_variation_specs(args.variations_json)
        except (ValueError, json.JSONDecodeError, OSError) as e:
            print(f"bad --variations-json: {e}", file=sys.stderr)
            return 2

    model = ig.gemini_image_model(args.model)
    grid_image_size = (args.image_size or "").strip() or DEFAULT_VARIATION_IMAGE_SIZE
    tile_image_size = ig.gemini_image_size(args.image_size)
    if has_variation_grids and not has_variation_tiles:
        # Variation 2x2 grids default to 2K (2752x1536 -> four ~1360x758 panels)
        # even when GEMINI_IMAGE_SIZE=1K for heroes/sheets.
        image_size = grid_image_size
    else:
        image_size = tile_image_size
    images = ig.images_dir(outputs, args.chapter)
    use_smart_count = bool(args.smart_count and args.count is None and not is_variation_batch)
    if args.count is not None:
        count = args.count
    elif targets[0]["kind"] == "sheet":
        paid = count_paid_rounds(images)
        has_prior = any(
            paid.get(("sheet", str(t.get("ref") or "")), 0) > 0 for t in targets
        )
        # Round 1 sheets default to 2 candidates; Round 2+ QA retries default to 1.
        count = 1 if has_prior else 2
    else:
        count = 1

    items, fatals, unique_refs = build_batch_plan(
        outputs,
        args.chapter,
        targets,
        count=count,
        model=model,
        image_size=image_size,
        grid_image_size=grid_image_size if is_variation_batch else None,
        tile_image_size=tile_image_size if is_variation_batch else None,
        extra=args.extra,
        allow_missing_refs=args.allow_missing_refs,
        max_rounds=args.max_rounds,
        smart_count=use_smart_count,
        edit_from=args.edit_from,
        edit_note=args.edit_note,
        edit_specs=edit_specs,
        variation_specs=variation_specs,
        use_variation_plan=use_vplan,
    )
    warnings = audit_batch_plan(images, items)
    inferred_round = args.round or max((int(it.get("round") or 1) for it in items), default=1)
    summary = {
        "chapter": args.chapter,
        "provider": "gemini-batch",
        "transport": "batchGenerateContent",
        "round": inferred_round,
        "model": model,
        "image_size": image_size,
        "targets": len(targets),
        "count_per_target": count,
        "smart_count": use_smart_count,
        "planned_requests": len(items),
        "unique_ref_uploads": len(unique_refs),
        "planned_files": [
            {
                "key": it["key"],
                "label": it["label"],
                "file": it["dest_file"],
                "round": it["round"],
                **({"image_size": it["image_size"]} if has_variation_grids and has_variation_tiles else {}),
                **({"sliced_files": it["sliced_files"]} if it.get("sliced_files") else {}),
            }
            for it in items
        ],
        "warnings": warnings,
        "fatal": fatals,
        "live": bool(args.live),
    }
    if has_variation_grids and not has_variation_tiles:
        summary["variation_grids_per_slide"] = eff_vgrids
        summary["expected_sliced_variations"] = len(items) * 4
        summary["total_images_per_slide"] = 1 + eff_vgrids * 4
    if is_variation_batch:
        summary["min_audit_pass_rate"] = args.min_audit_pass_rate
        summary["max_audit_regen_rounds"] = args.max_audit_regen_rounds
        vplan_items = sum(1 for it in items if it.get("prompt_source") == "variation_plan")
        summary["variation_plan_items"] = vplan_items
        summary["variation_plan_used"] = vplan_items > 0
    if args.edit_from:
        summary["edit_from"] = args.edit_from
        if args.edit_note:
            summary["edit_note"] = args.edit_note
    if edit_specs:
        summary["edit_targets"] = [it["key"] for it in items if it.get("edit_from")]
    print(json.dumps(summary, indent=2))
    if fatals:
        return 1
    if not args.live:
        print("dry-run clean ($0 spent; pass --live to submit Gemini Batch job)")
        return 0

    try:
        api_key, base_url = ig.gemini_credentials()
    except ig.KeyMissing as e:
        print(f"missing key: {e}", file=sys.stderr)
        return 1

    entry, ledger = submit_plan_live(
        outputs,
        args.chapter,
        items,
        unique_refs,
        model=model,
        image_size=image_size,
        api_key=api_key,
        base_url=base_url,
        round_num=inferred_round,
    )
    print(json.dumps({
        "submitted": True,
        "batch_name": entry["batch_name"],
        "round": entry["round"],
        "state": entry["state"],
        "planned_requests": len(items),
        "ledger": str(ledger_path(images)),
    }, indent=2))
    if not args.wait:
        return 0
    rc, report = collect_batch_entry(
        images,
        ledger,
        entry,
        api_key=api_key,
        base_url=base_url,
        wait=True,
        poll_s=args.poll_s,
    )
    if is_variation_batch and args.min_audit_pass_rate > 0 and report.get("saved_count", 0) > 0:
        if (
            args.variations_missing
            or args.variations_all
            or (args.variations and args.all_slides)
            or args.variations_under is not None
            or args.variations_redo_audit_failed
        ):
            scope_slides = None
        elif args.slides:
            scope_slides = sorted({int(x.strip()) for x in args.slides.split(",") if x.strip()})
        else:
            scope_slides = sorted({int(t["slide"]) for t in targets if t.get("slide") is not None})
        gate_ok, gate_summary, final_va = ensure_variation_audit_pass_rate(
            outputs,
            args.chapter,
            model=model,
            grid_image_size=grid_image_size,
            tile_image_size=tile_image_size,
            api_key=api_key,
            base_url=base_url,
            slides=scope_slides,
            min_pass_rate=args.min_audit_pass_rate,
            max_regen_rounds=args.max_audit_regen_rounds,
            variation_grids=eff_vgrids,
            max_rounds=args.max_rounds,
            extra=args.extra,
            variation_specs=variation_specs,
            use_variation_plan=use_vplan,
            poll_s=args.poll_s,
        )
        report["variation_audit"] = {
            "slides_audited": final_va["slides_audited"],
            "total_variations": final_va["total_variations"],
            "kept_count": final_va["kept_count"],
            "flagged_count": final_va["flagged_count"],
            "structural_flagged_count": final_va.get("structural_flagged_count", 0),
            "visual_flagged_count": final_va.get("visual_flagged_count", 0),
            "pass_rate": final_va.get("pass_rate", 1.0),
            "min_pass_rate": final_va.get("min_pass_rate", args.min_audit_pass_rate),
            "meets_min_pass_rate": final_va.get("meets_min_pass_rate", gate_ok),
            "audit_file": str(Path(images) / VARIATIONS_AUDIT_FILE),
        }
        report["audit_pass_rate_gate"] = gate_summary
        if not gate_ok:
            rc = 1
    out_stream = sys.stderr if rc != 0 and "saved_count" not in report else sys.stdout
    print(json.dumps(report, indent=2), file=out_stream)
    return rc


def cmd_status(args) -> int:
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
        api_key, base_url = ig.gemini_credentials()
    except (ValueError, ig.KeyMissing) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    ledger = read_ledger(images)
    if not ledger:
        print(f"no batches recorded in {ledger_path(images)}")
        return 0
    picked = [e for e in ledger if not args.batch or e["batch_name"] == args.batch]
    if not picked:
        print(f"batch not found in ledger: {args.batch}", file=sys.stderr)
        return 2
    out = []
    for e in picked:
        job = get_batch_job(e["batch_name"], api_key, base_url)
        e["state"] = batch_state(job)
        out.append({
            "batch_name": e["batch_name"],
            "kind": e.get("kind"),
            "round": e.get("round"),
            "model": e.get("model"),
            "requests": len(e.get("items") or []),
            "state": e["state"],
            "collected": e.get("collected", False),
        })
    write_ledger(images, ledger)
    print(json.dumps(out, indent=2))
    return 0


def cmd_collect(args) -> int:
    if args.min_audit_pass_rate < 0.0 or args.min_audit_pass_rate > 1.0:
        print(
            f"bad invocation: --min-audit-pass-rate must be between 0.0 and 1.0 (got {args.min_audit_pass_rate})",
            file=sys.stderr,
        )
        return 2
    if args.max_audit_regen_rounds < 0:
        print(
            f"bad invocation: --max-audit-regen-rounds must be >= 0 (got {args.max_audit_regen_rounds})",
            file=sys.stderr,
        )
        return 2
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
        api_key, base_url = ig.gemini_credentials()
    except (ValueError, ig.KeyMissing) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    ledger = read_ledger(images)
    if args.batch:
        entry = next((e for e in ledger if e["batch_name"] == args.batch), None)
    else:
        uncollected = [e for e in ledger if not e.get("collected")]
        entry = uncollected[-1] if uncollected else (ledger[-1] if ledger else None)
    if entry is None:
        print(f"no batch found to collect in {ledger_path(images)}", file=sys.stderr)
        return 2

    rc, report = collect_batch_entry(
        images,
        ledger,
        entry,
        api_key=api_key,
        base_url=base_url,
        wait=args.wait,
        poll_s=args.poll_s,
    )
    entry_items = entry.get("items") or []
    is_variation_batch = bool(entry_items) and all(
        it.get("kind") in ("variation_grid", "variation_tile") for it in entry_items
    )
    if is_variation_batch and args.min_audit_pass_rate > 0 and report.get("saved_count", 0) > 0:
        if args.wait:
            model = str(entry.get("model") or ig.gemini_image_model(None))
            gate_ok, gate_summary, final_va = ensure_variation_audit_pass_rate(
                outputs,
                args.chapter,
                model=model,
                grid_image_size=DEFAULT_VARIATION_IMAGE_SIZE,
                tile_image_size=ig.gemini_image_size(None),
                api_key=api_key,
                base_url=base_url,
                slides=None,
                min_pass_rate=args.min_audit_pass_rate,
                max_regen_rounds=args.max_audit_regen_rounds,
                max_rounds=args.max_rounds,
                poll_s=args.poll_s,
            )
            report["variation_audit"] = {
                "slides_audited": final_va["slides_audited"],
                "total_variations": final_va["total_variations"],
                "kept_count": final_va["kept_count"],
                "flagged_count": final_va["flagged_count"],
                "structural_flagged_count": final_va.get("structural_flagged_count", 0),
                "visual_flagged_count": final_va.get("visual_flagged_count", 0),
                "pass_rate": final_va.get("pass_rate", 1.0),
                "min_pass_rate": final_va.get("min_pass_rate", args.min_audit_pass_rate),
                "meets_min_pass_rate": final_va.get("meets_min_pass_rate", gate_ok),
                "audit_file": str(Path(images) / VARIATIONS_AUDIT_FILE),
            }
            report["audit_pass_rate_gate"] = gate_summary
            if not gate_ok:
                rc = 1
        elif report.get("variation_audit") and not report["variation_audit"].get("meets_min_pass_rate", True):
            va = report["variation_audit"]
            report["audit_warning"] = (
                f"variation audit pass rate is {va['kept_count']}/{va['total_variations']} "
                f"({va['pass_rate'] * 100:.1f}% < {args.min_audit_pass_rate * 100:.0f}%); "
                "run `submit --variations-redo-audit-failed --live --wait` to regenerate failures"
            )
    out_stream = sys.stderr if rc != 0 and "saved_count" not in report and report.get("state") in FAILED_STATES else sys.stdout
    print(json.dumps(report, indent=2), file=out_stream)
    return rc


def cmd_slice(args) -> int:
    """Deterministically slice existing `slide_NN_grid_G.jpg` grids in studio_images/ ($0)."""
    import re
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    wanted_slides = None
    if args.slides:
        try:
            wanted_slides = {int(x.strip()) for x in args.slides.split(",") if x.strip()}
        except ValueError:
            print(f"bad --slides: {args.slides}", file=sys.stderr)
            return 2
    sliced_all: list[dict] = []
    for p in sorted(images.glob("slide_*_grid_*.jpg")):
        m = re.match(r"^slide_(\d+)_grid_(\d+)\.jpg$", p.name)
        if not m:
            continue
        snum, gidx = int(m.group(1)), int(m.group(2))
        if wanted_slides is not None and snum not in wanted_slides:
            continue
        out = slice_grid_2x2(p, images, slide=snum, grid_index=gidx)
        sliced_all.append({
            "grid": p.name,
            "slide": snum,
            "grid_index": gidx,
            "sliced": [s["file"] for s in out],
            "dims": [s["dims"] for s in out],
        })
    audit = None
    if sliced_all:
        audit = audit_chapter_variations(
            images, slides=sorted({r["slide"] for r in sliced_all}), write_report=True
        )
    print(json.dumps({
        "chapter": args.chapter,
        "grids_sliced": len(sliced_all),
        "variations_written": len(sliced_all) * 4,
        "results": sliced_all,
        **({"variation_audit": {
            "kept_count": audit["kept_count"],
            "flagged_count": audit["flagged_count"],
            "audit_file": str(images / VARIATIONS_AUDIT_FILE),
        }} if audit else {}),
    }, indent=2))
    return 0


def cmd_audit_variations(args) -> int:
    """Run deterministic $0 perceptual distinctness check across sliced slide variations."""
    if args.min_pass_rate < 0.0 or args.min_pass_rate > 1.0:
        print(
            f"bad --min-pass-rate: must be between 0.0 and 1.0 (got {args.min_pass_rate})",
            file=sys.stderr,
        )
        return 2
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    slide_list = None
    if args.slides:
        try:
            slide_list = [int(x.strip()) for x in args.slides.split(",") if x.strip()]
        except ValueError:
            print(f"bad --slides: {args.slides}", file=sys.stderr)
            return 2
    report = audit_chapter_variations(
        images,
        slides=slide_list,
        max_struct_ncc=args.max_struct_ncc,
        max_edge_ncc=args.max_edge_ncc,
        min_pass_rate=args.min_pass_rate,
        write_report=not args.no_write,
        reset_visual_flags=args.reset_visual_flags,
    )
    print(json.dumps(report, indent=2))
    if args.enforce_pass_rate and not report.get("meets_min_pass_rate", True):
        return 1
    return 0


def cmd_variation_sheets(args) -> int:
    """Build compact contact sheets of Hero + sliced variations for low-token visual QA ($0)."""
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    slide_list = None
    if args.slides:
        try:
            slide_list = [int(x.strip()) for x in args.slides.split(",") if x.strip()]
        except ValueError:
            print(f"bad --slides: {args.slides}", file=sys.stderr)
            return 2
    out_dir = Path(args.out_dir) if args.out_dir else None
    res = build_variation_contact_sheets(
        images, out_dir=out_dir, slides=slide_list, per_sheet=args.per_sheet
    )
    print(json.dumps(res, indent=2))
    return 0


def cmd_flag_variations(args) -> int:
    """Add or clear visual QA flags in variations_audit.json ($0)."""
    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    files = [x.strip() for x in (args.files or "").split(",") if x.strip()]
    if not files:
        print("bad invocation: pass --files slide_01_var_02.jpg,...", file=sys.stderr)
        return 2
    try:
        res = flag_variations(images, files, reason=args.reason, clear=args.clear)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2))
    return 0


def cmd_qa_heroes(args) -> int:
    """Run Hero-First Gemini Decision (`gemini-decision-2`) QA on heroes BEFORE variations."""
    import gemini_decision as gd

    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    slide_list = None
    if args.slides:
        try:
            slide_list = [int(x.strip()) for x in args.slides.split(",") if x.strip()]
        except ValueError:
            print(f"bad --slides: {args.slides}", file=sys.stderr)
            return 2
    try:
        rep = gd.qa_chapter_heroes(
            images,
            slides=slide_list,
            candidates=args.candidates,
            resolution=args.resolution,
            dry_run=not args.live,
            workers=args.workers,
            model=args.model,
        )
    except (ValueError, FileNotFoundError, gd.DecisionKeyMissing) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except gd.DecisionAPIError as e:
        print(f"api error: {e}", file=sys.stderr)
        return 1
    compact = {k: v for k, v in rep.items() if k != "all_results"}
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    if not args.live:
        return 0
    s = rep["summary"]
    return 1 if (s["flagged"] or s["review"] or s["errors"]) else 0


def cmd_qa_variations(args) -> int:
    """Run Hero-First Gemini Decision (`gemini-decision-2`) visual QA on heroes and unflagged variations."""
    import gemini_decision as gd

    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    images = ig.images_dir(outputs, args.chapter)
    slide_list = None
    if args.slides:
        try:
            slide_list = [int(x.strip()) for x in args.slides.split(",") if x.strip()]
        except ValueError:
            print(f"bad --slides: {args.slides}", file=sys.stderr)
            return 2
    try:
        rep = gd.qa_chapter_variations(
            images,
            slides=slide_list,
            resolution=args.resolution,
            check_heroes=not args.no_hero_check,
            stop_on_hero_flags=args.stop_on_hero_flags,
            apply_flags=args.apply,
            include_review_in_apply=args.apply_review,
            dry_run=not args.live,
            workers=args.workers,
            model=args.model,
        )
    except (ValueError, FileNotFoundError, gd.DecisionKeyMissing) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except gd.DecisionAPIError as e:
        print(f"api error: {e}", file=sys.stderr)
        return 1
    compact = {k: v for k, v in rep.items() if k != "all_results"}
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    if not args.live:
        return 0
    s = rep["summary"]
    return 1 if (s["flagged"] or s["review"] or s["hero_flags"] or s["errors"]) else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="MythologyMuse Gemini Batch API image generator (50% off)"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sub = sub.add_parser("submit", help="prescan + submit a Gemini Batch image job")
    p_sub.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_sub.add_argument("--chapter", required=True)
    p_sub.add_argument("--sheets", default=None, help="comma-separated sheet flow_refs")
    p_sub.add_argument("--sheets-missing", action="store_true",
                       help="all chapter roster sheets currently missing a final (R1 missing + R2/R3 unfinalized)")
    p_sub.add_argument("--slides", default=None, help="comma-separated slide numbers")
    p_sub.add_argument("--all-slides", action="store_true", help="every slide in the chapter")
    p_sub.add_argument("--slides-missing", action="store_true",
                       help="slides without a slide_NN_final.jpg (R1 or R2/R3 QA fixes)")
    p_sub.add_argument("--variations", action="store_true",
                       help="generate multi-angle 2x2 variation grids for --slides / --all-slides (requires finalized hero)")
    p_sub.add_argument("--variations-missing", action="store_true",
                       help="all finalized slides missing any sliced 2x2 variation grids (default 2x 2K grids = 9 images/slide)")
    p_sub.add_argument("--variations-all", action="store_true",
                       help="all finalized slides: submit 2x2 variation grids even if slices already exist")
    p_sub.add_argument("--variations-under", type=int, default=None, metavar="N",
                       help="rescue low-yield finalized slides with <N kept variations in variations_audit.json (re-submits only weak grids with <3 kept slices)")
    p_sub.add_argument("--redo-variations", default=None, metavar="FILES",
                       help="comma-separated variation filenames (e.g. slide_04_var_02.jpg,slide_12_var_04.jpg) to redo as single 1K 16:9 tiles without overwriting sibling tiles")
    p_sub.add_argument("--variations-redo-flagged", action="store_true",
                       help="redo every variation tile flagged in studio_images/variations_decision_qa.json as a single 1K 16:9 tile (preserves sibling tiles)")
    p_sub.add_argument("--variations-redo-audit-failed", action="store_true",
                       help="regenerate every variation failing variations_audit.json (re-rolls layout_missing_divider grids at 2K and individual audit failures as 1K tiles)")
    p_sub.add_argument("--min-audit-pass-rate", type=float, default=DEFAULT_MIN_VARIATION_PASS_RATE,
                       help=f"minimum variation audit pass rate enforced after --live --wait (default: {DEFAULT_MIN_VARIATION_PASS_RATE:.2f}; 0 disables)")
    p_sub.add_argument("--max-audit-regen-rounds", type=int, default=DEFAULT_MAX_AUDIT_REGEN_ROUNDS,
                       help=f"max automatic regeneration batches when audit pass rate is below --min-audit-pass-rate (default: {DEFAULT_MAX_AUDIT_REGEN_ROUNDS})")
    p_sub.add_argument("--variation-grids", type=int, default=None,
                       help=f"override number of 2x2 grids per slide in variation mode (default: adaptive from variation_plan if present, else {DEFAULT_VARIATION_GRIDS})")
    p_sub.add_argument("--ignore-variation-plan", action="store_true",
                       help="ignore variation_plan_<chapter>.json and use generic Pack A/B prompts + fixed grid count")
    p_sub.add_argument("--variations-json", default=None,
                       help="optional JSON path or inline JSON mapping slide -> [grid1_prompt, grid2_prompt] to override default Pack A/B angles")
    p_sub.add_argument("--count", type=int, default=None,
                       help="candidates per target (default: 2 for R1 sheets, 1 for R2+ sheets, slides, and variation grids)")
    p_sub.add_argument("--smart-count", action="store_true",
                       help="allocate 2 candidates on R1 panels with >= 3 character refs, 1 on simpler panels and R2+ retries")
    p_sub.add_argument("--edit-from", default=None,
                       help="base candidate image path (or filename in studio_images/) for surgical 1-target image-to-image repair")
    p_sub.add_argument("--edit-note", default="",
                       help="targeted surgical fix instruction applied to --edit-from while preserving passing elements")
    p_sub.add_argument("--edits-json", default=None,
                       help="JSON file path or inline JSON mapping target ('13', 'slide_13', or sheet ref) -> {edit_from, edit_note?} for mixed multi-target surgical batch edits")
    p_sub.add_argument("--model", default=None,
                       help=f"Gemini image model (default: GEMINI_IMAGE_MODEL or {ig.DEFAULT_GEMINI_IMAGE_MODEL})")
    p_sub.add_argument("--image-size", default=None,
                       help="0.5K|1K|2K|4K|8K (default: 1K for sheets/heroes, 2K for variation grids)")
    p_sub.add_argument("--extra", default="")
    p_sub.add_argument("--allow-missing-refs", action="store_true")
    p_sub.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS,
                       help=f"max paid rounds per target before failing closed (default: {DEFAULT_MAX_ROUNDS}, 0=unlimited)")
    p_sub.add_argument("--round", type=int, default=None,
                       help="explicit round label recorded in batch ledger (default: auto-inferred)")
    p_sub.add_argument("--live", action="store_true", help="actually upload and submit (default: dry-run)")
    p_sub.add_argument("--wait", action="store_true",
                       help="with --live, poll until batch completes and collect images immediately")
    p_sub.add_argument("--poll-s", type=int, default=15)

    p_st = sub.add_parser("status", help="check status of submitted Gemini Batch job(s)")
    p_st.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_st.add_argument("--chapter", required=True)
    p_st.add_argument("--batch", default=None)

    p_col = sub.add_parser("collect", help="download completed Gemini Batch images into studio_images/")
    p_col.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_col.add_argument("--chapter", required=True)
    p_col.add_argument("--batch", default=None)
    p_col.add_argument("--wait", action="store_true", help="poll until the batch completes")
    p_col.add_argument("--poll-s", type=int, default=15)
    p_col.add_argument("--min-audit-pass-rate", type=float, default=DEFAULT_MIN_VARIATION_PASS_RATE,
                       help=f"with --wait on variation batches, minimum audit pass rate enforced (default: {DEFAULT_MIN_VARIATION_PASS_RATE:.2f}; 0 disables)")
    p_col.add_argument("--max-audit-regen-rounds", type=int, default=DEFAULT_MAX_AUDIT_REGEN_ROUNDS,
                       help=f"with --wait on variation batches, max automatic regeneration rounds when below --min-audit-pass-rate (default: {DEFAULT_MAX_AUDIT_REGEN_ROUNDS})")
    p_col.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS,
                       help=f"max paid rounds per target during auto-regeneration (default: {DEFAULT_MAX_ROUNDS}, 0=unlimited)")

    p_sl = sub.add_parser("slice", help="deterministically slice existing 2x2 variation grids into slide_NN_var_XX.jpg ($0)")
    p_sl.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_sl.add_argument("--chapter", required=True)
    p_sl.add_argument("--slides", default=None, help="optional comma-separated slide numbers to slice")

    p_au = sub.add_parser("audit-variations", help="run $0 structural + perceptual distinctness audit and write variations_audit.json")
    p_au.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_au.add_argument("--chapter", required=True)
    p_au.add_argument("--slides", default=None, help="optional comma-separated slide numbers to audit")
    p_au.add_argument("--max-struct-ncc", type=float, default=VARIATION_MAX_STRUCT_NCC,
                      help=f"near-duplicate grayscale structural NCC threshold (default {VARIATION_MAX_STRUCT_NCC})")
    p_au.add_argument("--max-edge-ncc", type=float, default=VARIATION_MAX_EDGE_NCC,
                      help=f"near-duplicate shift-tolerant signed-gradient NCC threshold (default {VARIATION_MAX_EDGE_NCC})")
    p_au.add_argument("--min-pass-rate", type=float, default=DEFAULT_MIN_VARIATION_PASS_RATE,
                      help=f"target minimum audit pass rate recorded in variations_audit.json (default {DEFAULT_MIN_VARIATION_PASS_RATE:.2f}; 0 disables)")
    p_au.add_argument("--enforce-pass-rate", action="store_true",
                      help="exit 1 when total_variations > 0 and pass_rate < --min-pass-rate")
    p_au.add_argument("--reset-visual-flags", action="store_true",
                      help="drop preserved visual_qa flags when re-auditing")
    p_au.add_argument("--no-write", action="store_true", help="print report without updating variations_audit.json")

    p_vs = sub.add_parser("variation-sheets", help="render compact ~1280px contact sheets of Hero + sliced variations for flash visual QA ($0)")
    p_vs.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_vs.add_argument("--chapter", required=True)
    p_vs.add_argument("--slides", default=None, help="optional comma-separated slide numbers")
    p_vs.add_argument("--out-dir", default=None, help="output dir (default: studio_images/_qa_sheets)")
    p_vs.add_argument("--per-sheet", type=int, default=4, help="slides per contact sheet (default: 4)")

    p_fl = sub.add_parser("flag-variations", help="add or clear visual_qa flags in variations_audit.json so build_video skips bad angles ($0)")
    p_fl.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_fl.add_argument("--chapter", required=True)
    p_fl.add_argument("--files", required=True, help="comma-separated variation filenames (e.g. slide_04_var_02.jpg,slide_07_var_04.jpg)")
    p_fl.add_argument("--reason", default="visual_qa", help="short defect reason recorded in variations_audit.json")
    p_fl.add_argument("--clear", action="store_true", help="clear visual_qa flag(s) instead of adding")

    p_qh = sub.add_parser("qa-heroes", help="Hero-First Gemini Decision QA gate on finalized heroes (or --candidates before critique)")
    p_qh.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_qh.add_argument("--chapter", required=True)
    p_qh.add_argument("--slides", default=None, help="optional comma-separated slide numbers")
    p_qh.add_argument("--candidates", action="store_true",
                      help="pre-screen latest unfinalized slide_NN_candidate_k.jpg renders before comic-art-critique")
    p_qh.add_argument("--resolution", choices=("low", "medium", "high"), default="medium",
                      help="image prefill resolution (default: medium, ~530 tok/img)")
    p_qh.add_argument("--workers", type=int, default=6, help="parallel request workers (default: 6)")
    p_qh.add_argument("--model", default=None, help="override Gemini Decision model (default: gemini-decision-2)")
    p_qh.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    p_qa = sub.add_parser("qa-variations", help="run Hero-First Gemini Decision (gemini-decision-2) visual QA on heroes and unflagged variations (default: dry-run)")
    p_qa.add_argument("--mythology", default="mythologies/ramayana_dutt")
    p_qa.add_argument("--chapter", required=True)
    p_qa.add_argument("--slides", default=None, help="optional comma-separated slide numbers")
    p_qa.add_argument("--resolution", choices=("low", "medium", "high"), default="medium",
                      help="image prefill resolution (default: medium, ~530 tok/img)")
    p_qa.add_argument("--no-hero-check", action="store_true", help="skip hero check (use only when qa-heroes already passed)")
    p_qa.add_argument("--stop-on-hero-flags", action="store_true",
                      help="skip evaluating variations for slides whose hero is flagged (fix hero first)")
    p_qa.add_argument("--apply", action="store_true",
                      help="auto-record `flag`-band variations into variations_audit.json")
    p_qa.add_argument("--apply-review", action="store_true",
                      help="with --apply, also record `review`-band items into variations_audit.json")
    p_qa.add_argument("--workers", type=int, default=6, help="parallel request workers (default: 6)")
    p_qa.add_argument("--model", default=None, help="override Gemini Decision model (default: gemini-decision-2)")
    p_qa.add_argument("--live", action="store_true", help="call live Decisions API (default: dry-run)")

    args = ap.parse_args(argv)
    if args.cmd == "submit":
        return cmd_submit(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "slice":
        return cmd_slice(args)
    if args.cmd == "audit-variations":
        return cmd_audit_variations(args)
    if args.cmd == "variation-sheets":
        return cmd_variation_sheets(args)
    if args.cmd == "flag-variations":
        return cmd_flag_variations(args)
    if args.cmd == "qa-heroes":
        return cmd_qa_heroes(args)
    if args.cmd == "qa-variations":
        return cmd_qa_variations(args)
    return cmd_collect(args)


if __name__ == "__main__":
    raise SystemExit(main())
