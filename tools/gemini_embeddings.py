#!/usr/bin/env python3
"""MythologyMuse - Gemini Embedding 2 multimodal vector CLI and library.

Wraps Google's natively multimodal embedding endpoint
(`POST /v1beta/models/gemini-embedding-2:embedContent`, stdlib urllib only,
zero extra dependencies) to map text, images, and audio into a single
768-dim (Matryoshka-truncated) vector space at $0.20 / 1M input tokens
($0 output tokens).

API notes baked into this module:
  - `gemini-embedding-2` does NOT accept `taskType`; any retrieval framing
    goes inside the text part.
  - Supports `outputDimensionality` (768 default, 1536, or 3072) and L2
    normalization of truncated vectors.

Provides three project workflows:
  1. `index-insights`: incrementally embeds all Antigravity chapter insights
     into `quizzes/insight_embeddings.json` and surfaces top cross-chapter
     synthesis pairs for `quizzes/quiz_cli.py synthesis`.
  2. `check-variations`: embeds Hero + sliced 2x2 variation images directly
     to flag near-duplicate slices or off-style drift before paid Decision QA,
     writing `studio_images/variations_embed_audit.json`.
  3. `align-av`: cross-modal text+image cosine alignment between script
     segments and storyboard slides (used by `tools/av_map_stage.py --embed`).

Key config (checked in order, env or repo-root `.env`):
  GEMINI_EMBEDDING_API_KEY, GEMINI_DECISION_API_KEY, GEMINI_API_KEY,
  GEMINI_IMAGE_API_KEY, GEMINI_TTS_API_KEY
  GEMINI_EMBEDDING_MODEL  (default: gemini-embedding-2)
  GEMINI_EMBEDDING_DIM    (default: 768)
  GEMINI_BASE_URL         (default: https://generativelanguage.googleapis.com/v1beta)

Usage:
    python3 tools/gemini_embeddings.py index-insights --dry-run
    python3 tools/gemini_embeddings.py index-insights --top 5
    python3 tools/gemini_embeddings.py check-variations --mythology mythologies/ramayana_dutt_agy_bench --chapter Book_1_Bala_Kanda_Chapter_10 --dry-run
    python3 tools/gemini_embeddings.py align-av --mythology mythologies/ramayana_dutt_agy_bench --chapter Book_1_Bala_Kanda_Chapter_10 --dry-run

Exit codes:
    0  success
    1  API failure / audit flags found
    2  bad invocation / missing key or inputs
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import math
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_client import PROJECT_ROOT, assert_inside, resolve_mythology_root  # noqa: E402

DEFAULT_MODEL = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-2")
DEFAULT_DIM = int(os.getenv("GEMINI_EMBEDDING_DIM", "768"))
DEFAULT_BASE_URL = os.getenv(
    "GEMINI_BASE_URL",
    "https://generativelanguage.googleapis.com/v1beta",
).rstrip("/")
DEFAULT_TIMEOUT_S = int(os.getenv("GEMINI_EMBEDDING_TIMEOUT", "90"))
MAX_RETRIES = 3

# Published Gemini Embedding 2 text rate ($0.20 / 1M input tokens, $0 output).
INPUT_USD_PER_MTOK = 0.20
EST_IMAGE_TOKENS = 258

DEFAULT_DUP_THRESHOLD = 0.96
DEFAULT_DRIFT_THRESHOLD = 0.60

_SLIDE_FINAL_RE = re.compile(r"^slide_(\d+)_final\.jpg$")
_SLIDE_VAR_RE = re.compile(r"^slide_(\d+)_var_(\d+)\.jpg$")
_EMOTION_TAG_RE = re.compile(r"\s*<[a-zA-Z0-9_-]+>\s*$")


class EmbeddingKeyMissing(RuntimeError):
    """Raised when no Gemini API key is configured for embeddings."""


class EmbeddingAPIError(RuntimeError):
    """Raised when the embedContent API fails after retries."""


def load_dotenv(env_path: Path | None = None) -> None:
    """Load repo-root .env into os.environ without overwriting existing vars."""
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
    """Return (api_key, base_url) for Gemini Embedding 2."""
    load_dotenv()
    base_url = os.getenv("GEMINI_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    for env_name in (
        "GEMINI_EMBEDDING_API_KEY",
        "GEMINI_DECISION_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_IMAGE_API_KEY",
        "GEMINI_TTS_API_KEY",
    ):
        val = os.getenv(env_name, "").strip()
        if val and not val.startswith("your_"):
            return val, base_url
    raise EmbeddingKeyMissing(
        "missing GEMINI_EMBEDDING_API_KEY (or GEMINI_API_KEY / GEMINI_IMAGE_API_KEY): "
        "add it to .env or pass --dry-run"
    )


def l2_normalize(vec: list[float]) -> list[float]:
    """Return unit-length copy of vector (zero vector stays zero)."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        return [0.0 for _ in vec]
    return [x / norm for x in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity in [-1, 1] using stdlib math only."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    val = dot / (na * nb)
    return max(-1.0, min(1.0, val))


def build_embed_request(
    parts: list[dict[str, Any]],
    *,
    model: str = DEFAULT_MODEL,
    output_dimensionality: int = DEFAULT_DIM,
) -> dict[str, Any]:
    """Build an embedContent REST payload for gemini-embedding-2.

    Note: omits `taskType`, which gemini-embedding-2 does not accept.
    """
    mdl = model if model.startswith("models/") else f"models/{model}"
    payload: dict[str, Any] = {
        "model": mdl,
        "content": {"parts": parts},
    }
    if output_dimensionality and output_dimensionality > 0:
        payload["outputDimensionality"] = int(output_dimensionality)
    return payload


def image_part(image_path: Path) -> dict[str, Any]:
    """Encode a local image file as a Gemini inlineData part."""
    if not image_path.is_file():
        raise FileNotFoundError(f"image not found: {image_path}")
    mime, _ = mimetypes.guess_type(str(image_path))
    if not mime or not mime.startswith("image/"):
        mime = "image/jpeg"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return {"inlineData": {"mimeType": mime, "data": b64}}


def embed_content(
    parts: list[dict[str, Any]],
    *,
    model: str | None = None,
    output_dimensionality: int | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: int | None = None,
) -> list[float]:
    """Call POST /v1beta/models/<model>:embedContent and return L2-normalized vector."""
    if api_key is None or base_url is None:
        key, base = resolve_credentials()
        api_key = api_key or key
        base_url = base_url or base
    mdl = (model or os.getenv("GEMINI_EMBEDDING_MODEL", DEFAULT_MODEL)).strip()
    dim = int(output_dimensionality or os.getenv("GEMINI_EMBEDDING_DIM", str(DEFAULT_DIM)))
    req_timeout = timeout_s if timeout_s is not None else DEFAULT_TIMEOUT_S

    short_mdl = mdl[len("models/"):] if mdl.startswith("models/") else mdl
    url = f"{base_url.rstrip('/')}/models/{short_mdl}:embedContent"
    body = json.dumps(
        build_embed_request(parts, model=short_mdl, output_dimensionality=dim)
    ).encode("utf-8")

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
            emb = data.get("embedding") or {}
            vals = emb.get("values")
            if not isinstance(vals, list) or not vals:
                raise ValueError(f"missing embedding.values in response: {str(data)[:300]}")
            return l2_normalize([float(v) for v in vals])
        except urllib.error.HTTPError as e:
            raw = ""
            try:
                raw = e.read().decode("utf-8", errors="replace")[:400]
            except OSError:
                pass
            detail = f"HTTP {e.code}: {raw or e.reason}"
            last_err = EmbeddingAPIError(detail)
            if e.code not in (429, 500, 502, 503, 504) or attempt == MAX_RETRIES:
                raise last_err from e
            wait_s = float(3 * attempt if e.code == 429 else 2 ** attempt)
            time.sleep(wait_s)
        except (urllib.error.URLError, TimeoutError, ValueError,
                http.client.HTTPException, OSError) as e:
            last_err = EmbeddingAPIError(str(e))
            if attempt == MAX_RETRIES:
                raise last_err from e
            time.sleep(float(2 ** attempt))
    raise EmbeddingAPIError(f"embedContent failed after retries: {last_err}")


def embed_text(
    text: str,
    *,
    model: str | None = None,
    output_dimensionality: int | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> list[float]:
    return embed_content(
        [{"text": text}],
        model=model,
        output_dimensionality=output_dimensionality,
        api_key=api_key,
        base_url=base_url,
    )


def embed_image(
    path: Path,
    *,
    caption: str = "",
    model: str | None = None,
    output_dimensionality: int | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> list[float]:
    parts: list[dict[str, Any]] = []
    if caption.strip():
        parts.append({"text": caption.strip()})
    parts.append(image_part(path))
    return embed_content(
        parts,
        model=model,
        output_dimensionality=output_dimensionality,
        api_key=api_key,
        base_url=base_url,
    )


def _content_hash(model: str, dim: int, text: str = "", path: Path | None = None) -> str:
    h = hashlib.sha256()
    h.update(f"{model}\0{dim}\0{text}".encode("utf-8"))
    if path is not None and path.is_file():
        h.update(b"\0file:")
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()[:16]


def _write_atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _est_text_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


# ---------------------------------------------------------------------------
# Workflow 1: Cross-chapter insight index & synthesis pairs (quizzes/)
# ---------------------------------------------------------------------------

def _natural_sort_key(name: str) -> list[tuple[int, int | str]]:
    tokens = re.split(r"(\d+)", name)
    return [
        (0, int(tok)) if tok.isdigit() else (1, tok.lower())
        for tok in tokens
        if tok
    ]


def discover_agy_insights(
    mythologies_dir: Path,
    *,
    mythology_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Discover chapter insights from Antigravity ('agy') output folders."""
    if not mythologies_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for myth_dir in sorted((d for d in mythologies_dir.iterdir() if d.is_dir()),
                           key=lambda p: p.name.lower()):
        if "agy" not in myth_dir.name.lower():
            continue
        if mythology_filter and mythology_filter.lower() not in myth_dir.name.lower():
            continue
        outputs_dir = myth_dir / "outputs"
        if not outputs_dir.is_dir():
            continue
        for ch_dir in sorted((d for d in outputs_dir.iterdir() if d.is_dir()),
                             key=lambda p: _natural_sort_key(p.name)):
            disc_path = ch_dir / f"discussion_{ch_dir.name}.json"
            if not disc_path.is_file():
                continue
            try:
                rows = json.loads(disc_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(rows, list):
                continue
            for idx, item in enumerate(rows, 1):
                if not isinstance(item, dict):
                    continue
                text_en = _EMOTION_TAG_RE.sub("", str(item.get("text_en", ""))).strip()
                if not text_en:
                    continue
                q_idx = text_en.find("?")
                opening = text_en[: q_idx + 1].strip() if q_idx != -1 else text_en[:160].strip()
                out.append({
                    "insight_id": f"{myth_dir.name}:{ch_dir.name}:I{idx:02d}",
                    "mythology": myth_dir.name,
                    "chapter": ch_dir.name,
                    "insight_index": idx,
                    "opening_question": opening,
                    "text_en": text_en,
                })
    return out


def index_insights(
    mythologies_dir: Path,
    index_path: Path,
    *,
    mythology_filter: str | None = None,
    model: str | None = None,
    dim: int | None = None,
    dry_run: bool = False,
    redo: bool = False,
) -> dict[str, Any]:
    """Incrementally embed all AGY chapter insights into index_path."""
    mdl = (model or os.getenv("GEMINI_EMBEDDING_MODEL", DEFAULT_MODEL)).strip()
    out_dim = int(dim or os.getenv("GEMINI_EMBEDDING_DIM", str(DEFAULT_DIM)))
    insights = discover_agy_insights(mythologies_dir, mythology_filter=mythology_filter)

    prev_items: dict[str, dict[str, Any]] = {}
    if index_path.is_file() and not redo:
        try:
            loaded = json.loads(index_path.read_text(encoding="utf-8"))
            if (isinstance(loaded, dict)
                    and loaded.get("model") == mdl
                    and loaded.get("dim") == out_dim):
                for rec in loaded.get("items") or []:
                    if isinstance(rec, dict) and rec.get("insight_id") and rec.get("vector"):
                        prev_items[rec["insight_id"]] = rec
        except (json.JSONDecodeError, OSError):
            prev_items = {}

    to_embed: list[tuple[dict[str, Any], str, str]] = []
    reused: list[dict[str, Any]] = []
    for ins in insights:
        embed_input = f"Mythology chapter insight ({ins['chapter']}): {ins['text_en']}"
        h = _content_hash(mdl, out_dim, text=embed_input)
        old = prev_items.get(ins["insight_id"])
        if old and old.get("hash") == h and isinstance(old.get("vector"), list):
            reused.append(old)
        else:
            to_embed.append((ins, embed_input, h))

    est_tokens = sum(_est_text_tokens(txt) for _, txt, _ in to_embed)
    est_usd = round((est_tokens / 1_000_000.0) * INPUT_USD_PER_MTOK, 6)

    if dry_run:
        return {
            "dry_run": True,
            "model": mdl,
            "dim": out_dim,
            "index_path": str(index_path),
            "total_insights": len(insights),
            "cached": len(reused),
            "to_embed": len(to_embed),
            "est_input_tokens": est_tokens,
            "est_usd": est_usd,
        }

    api_key, base_url = ("", DEFAULT_BASE_URL)
    if to_embed:
        api_key, base_url = resolve_credentials()

    items_by_id: dict[str, dict[str, Any]] = {r["insight_id"]: r for r in reused}
    for ins, embed_input, h in to_embed:
        vec = embed_text(
            embed_input,
            model=mdl,
            output_dimensionality=out_dim,
            api_key=api_key,
            base_url=base_url,
        )
        items_by_id[ins["insight_id"]] = {
            "insight_id": ins["insight_id"],
            "mythology": ins["mythology"],
            "chapter": ins["chapter"],
            "insight_index": ins["insight_index"],
            "opening_question": ins["opening_question"],
            "hash": h,
            "vector": [round(x, 6) for x in vec],
        }

    ordered = [items_by_id[ins["insight_id"]] for ins in insights if ins["insight_id"] in items_by_id]
    payload = {
        "model": mdl,
        "dim": out_dim,
        "count": len(ordered),
        "items": ordered,
    }
    _write_atomic_json(index_path, payload)
    return {
        "dry_run": False,
        "model": mdl,
        "dim": out_dim,
        "index_path": str(index_path),
        "total_insights": len(ordered),
        "cached": len(reused),
        "embedded_now": len(to_embed),
        "est_input_tokens": est_tokens,
        "est_usd": est_usd,
    }


def find_synthesis_pairs(
    index_path: Path,
    *,
    top_k: int = 5,
    min_sim: float = 0.55,
    max_sim: float = 0.97,
    chapter_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Return top cross-chapter insight pairs ranked by cosine similarity."""
    if not index_path.is_file():
        raise FileNotFoundError(
            f"insight embedding index not found: {index_path} "
            f"(run: python3 tools/gemini_embeddings.py index-insights)"
        )
    data = json.loads(index_path.read_text(encoding="utf-8"))
    items = [r for r in (data.get("items") or []) if isinstance(r, dict) and r.get("vector")]
    pairs: list[dict[str, Any]] = []
    n = len(items)
    for i in range(n):
        a = items[i]
        for j in range(i + 1, n):
            b = items[j]
            if a.get("chapter") == b.get("chapter"):
                continue
            if chapter_filter:
                cf = chapter_filter.lower()
                if (cf not in str(a.get("chapter", "")).lower()
                        and cf not in str(b.get("chapter", "")).lower()):
                    continue
            sim = cosine_similarity(a["vector"], b["vector"])
            if sim < min_sim or sim > max_sim:
                continue
            pairs.append({
                "similarity": round(sim, 4),
                "a": {
                    "insight_id": a["insight_id"],
                    "chapter": a["chapter"],
                    "opening_question": a.get("opening_question", ""),
                },
                "b": {
                    "insight_id": b["insight_id"],
                    "chapter": b["chapter"],
                    "opening_question": b.get("opening_question", ""),
                },
            })
    pairs.sort(key=lambda r: r["similarity"], reverse=True)
    return pairs[: max(1, top_k)]


# ---------------------------------------------------------------------------
# Workflow 2: Pre-QA visual embedding audit for Hero + 2x2 variation slices
# ---------------------------------------------------------------------------

def discover_slide_variations(studio_dir: Path) -> list[dict[str, Any]]:
    """Group slide_XX_final.jpg with its slide_XX_var_N.jpg slices."""
    if not studio_dir.is_dir():
        return []
    heroes: dict[int, Path] = {}
    vars_by_slide: dict[int, list[tuple[int, Path]]] = {}
    for p in sorted(studio_dir.iterdir()):
        if not p.is_file():
            continue
        m_h = _SLIDE_FINAL_RE.match(p.name)
        if m_h:
            heroes[int(m_h.group(1))] = p
            continue
        m_v = _SLIDE_VAR_RE.match(p.name)
        if m_v:
            vars_by_slide.setdefault(int(m_v.group(1)), []).append((int(m_v.group(2)), p))

    groups: list[dict[str, Any]] = []
    for slide_num in sorted(heroes.keys()):
        vlist = sorted(vars_by_slide.get(slide_num, []), key=lambda x: x[0])
        if not vlist:
            continue
        groups.append({
            "slide": slide_num,
            "hero": heroes[slide_num],
            "variations": [{"variation": vnum, "path": vp} for vnum, vp in vlist],
        })
    return groups


def check_chapter_variations(
    myth_root: Path,
    chapter: str,
    *,
    dup_threshold: float = DEFAULT_DUP_THRESHOLD,
    drift_threshold: float = DEFAULT_DRIFT_THRESHOLD,
    model: str | None = None,
    dim: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Embed Hero + variation slices to flag near-duplicates and style drift."""
    mdl = (model or os.getenv("GEMINI_EMBEDDING_MODEL", DEFAULT_MODEL)).strip()
    out_dim = int(dim or os.getenv("GEMINI_EMBEDDING_DIM", str(DEFAULT_DIM)))
    ch_dir = assert_inside(myth_root, Path("outputs") / chapter)
    studio_dir = ch_dir / "studio_images"
    groups = discover_slide_variations(studio_dir)

    total_images = sum(1 + len(g["variations"]) for g in groups)
    est_tokens = total_images * EST_IMAGE_TOKENS
    est_usd = round((est_tokens / 1_000_000.0) * INPUT_USD_PER_MTOK, 6)
    report_path = studio_dir / "variations_embed_audit.json"

    if dry_run:
        return {
            "dry_run": True,
            "chapter": chapter,
            "model": mdl,
            "dim": out_dim,
            "slides_with_variations": len(groups),
            "images_planned": total_images,
            "est_input_tokens": est_tokens,
            "est_usd": est_usd,
            "report_file": str(report_path),
        }

    if not groups:
        out = {
            "dry_run": False,
            "chapter": chapter,
            "model": mdl,
            "dim": out_dim,
            "dup_threshold": dup_threshold,
            "drift_threshold": drift_threshold,
            "summary": {"slides": 0, "variations": 0, "flagged_dup": 0, "flagged_drift": 0},
            "slides": [],
            "report_file": str(report_path),
        }
        _write_atomic_json(report_path, out)
        return out

    api_key, base_url = resolve_credentials()
    slide_reports: list[dict[str, Any]] = []
    flagged_dup = 0
    flagged_drift = 0
    total_vars = 0

    for g in groups:
        hero_vec = embed_image(
            g["hero"], model=mdl, output_dimensionality=out_dim,
            api_key=api_key, base_url=base_url,
        )
        var_vecs: list[tuple[int, Path, list[float]]] = []
        for v in g["variations"]:
            vec = embed_image(
                v["path"], model=mdl, output_dimensionality=out_dim,
                api_key=api_key, base_url=base_url,
            )
            var_vecs.append((v["variation"], v["path"], vec))

        var_rows: list[dict[str, Any]] = []
        for idx_i, (vnum, vpath, vec_i) in enumerate(var_vecs):
            total_vars += 1
            hero_sim = cosine_similarity(hero_vec, vec_i)
            peer_sims = [
                cosine_similarity(vec_i, vec_j)
                for idx_j, (_, _, vec_j) in enumerate(var_vecs)
                if idx_j != idx_i
            ]
            max_peer = max(peer_sims) if peer_sims else 0.0
            flags: list[str] = []
            if hero_sim >= dup_threshold:
                flags.append("near_hero_duplicate")
            if max_peer >= dup_threshold:
                flags.append("near_peer_duplicate")
            if hero_sim < drift_threshold:
                flags.append("style_or_subject_drift")
            if any("duplicate" in f for f in flags):
                flagged_dup += 1
            if "style_or_subject_drift" in flags:
                flagged_drift += 1
            var_rows.append({
                "variation": vnum,
                "file": vpath.name,
                "hero_similarity": round(hero_sim, 4),
                "max_peer_similarity": round(max_peer, 4),
                "flags": flags,
            })

        slide_reports.append({
            "slide": g["slide"],
            "hero": g["hero"].name,
            "variations": var_rows,
        })

    out = {
        "dry_run": False,
        "chapter": chapter,
        "model": mdl,
        "dim": out_dim,
        "dup_threshold": dup_threshold,
        "drift_threshold": drift_threshold,
        "summary": {
            "slides": len(slide_reports),
            "variations": total_vars,
            "flagged_dup": flagged_dup,
            "flagged_drift": flagged_drift,
        },
        "slides": slide_reports,
        "report_file": str(report_path),
    }
    _write_atomic_json(report_path, out)
    return out


# ---------------------------------------------------------------------------
# Workflow 3: Monotonic cross-modal AV-map alignment (tools/av_map_stage.py)
# ---------------------------------------------------------------------------

def monotonic_assign(
    sim_matrix: list[list[float]],
    slide_nums: list[int],
) -> list[list[int]]:
    """Order-preserving max-similarity assignment of segments to slides.

    Matches av_map_stage.distribute's structural guarantees:
      - When slides >= segments: contiguous partition so EVERY slide is used
        exactly once, choosing cut points that maximize total cosine similarity.
      - When segments > slides: non-decreasing slide assignment with endpoints
        pinned (first segment -> first slide, last -> last) maximizing total
        segment-to-slide similarity.
    """
    n_seg = len(sim_matrix)
    n_slides = len(slide_nums)
    if n_seg <= 0:
        return []
    if n_slides <= 0:
        return [[] for _ in range(n_seg)]
    if n_seg == 1:
        return [list(slide_nums)]

    if n_slides >= n_seg:
        # DP: dp[i][j] = max score assigning first i segments to first j slides
        # (each segment gets >= 1 contiguous slide, total slides covered = j).
        neg_inf = float("-inf")
        dp = [[neg_inf] * (n_slides + 1) for _ in range(n_seg + 1)]
        parent = [[-1] * (n_slides + 1) for _ in range(n_seg + 1)]
        dp[0][0] = 0.0

        # Prefix sums of sim_matrix[i][k] over slides k for O(1) range sum.
        pref = []
        for row in sim_matrix:
            p = [0.0] * (n_slides + 1)
            for k in range(n_slides):
                p[k + 1] = p[k] + row[k]
            pref.append(p)

        for i in range(1, n_seg + 1):
            # segment i-1 must leave at least (n_seg - i) slides for remaining segments
            min_j = i
            max_j = n_slides - (n_seg - i)
            for j in range(min_j, max_j + 1):
                # previous boundary prev_j in [i-1 .. j-1]
                lo = i - 1
                if i == 1:
                    prev_candidates = [0]
                else:
                    prev_candidates = range(lo, j)
                best_val = neg_inf
                best_prev = -1
                for prev_j in prev_candidates:
                    if dp[i - 1][prev_j] == neg_inf:
                        continue
                    # Mean similarity of slides [prev_j .. j-1] to segment i-1
                    span = j - prev_j
                    seg_score = (pref[i - 1][j] - pref[i - 1][prev_j]) / span
                    cand = dp[i - 1][prev_j] + seg_score
                    if cand > best_val:
                        best_val = cand
                        best_prev = prev_j
                dp[i][j] = best_val
                parent[i][j] = best_prev

        cuts: list[tuple[int, int]] = []
        cur_j = n_slides
        for i in range(n_seg, 0, -1):
            prev_j = parent[i][cur_j]
            cuts.append((prev_j, cur_j))
            cur_j = prev_j
        cuts.reverse()
        return [slide_nums[a:b] for a, b in cuts]

    # Case n_seg > n_slides: non-decreasing slide index per segment, endpoints pinned
    # (seg 0 -> slide 0, seg n_seg-1 -> slide n_slides-1, step by 0 or +1).
    neg_inf = float("-inf")
    dp = [[neg_inf] * n_slides for _ in range(n_seg)]
    parent = [[-1] * n_slides for _ in range(n_seg)]
    dp[0][0] = sim_matrix[0][0]
    for i in range(1, n_seg):
        for s in range(n_slides):
            # Stay on s or step from s-1
            best_val = dp[i - 1][s]
            best_prev = s
            if s > 0 and dp[i - 1][s - 1] > best_val:
                best_val = dp[i - 1][s - 1]
                best_prev = s - 1
            if best_val != neg_inf:
                dp[i][s] = best_val + sim_matrix[i][s]
                parent[i][s] = best_prev

    chosen: list[int] = [0] * n_seg
    cur_s = n_slides - 1
    for i in range(n_seg - 1, -1, -1):
        chosen[i] = slide_nums[cur_s]
        if i > 0:
            cur_s = parent[i][cur_s]
    return [[s] for s in chosen]


def align_av_embeddings(
    chapter_dir: Path,
    script: list[dict[str, Any]],
    board: list[dict[str, Any]],
    narr_idx: list[int],
    disc_idx: list[int],
    *,
    model: str | None = None,
    dim: int | None = None,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """Compute cross-modal embedding alignment for narration->scene and discussion->insight."""
    mdl = (model or os.getenv("GEMINI_EMBEDDING_MODEL", DEFAULT_MODEL)).strip()
    out_dim = int(dim or os.getenv("GEMINI_EMBEDDING_DIM", str(DEFAULT_DIM)))
    studio_dir = chapter_dir / "studio_images"

    scene_slides = [s for s in board if s.get("type") != "insight"]
    insight_slides = [s for s in board if s.get("type") == "insight"]
    if not narr_idx:
        insight_slides = list(board)
        scene_slides = []
    elif not disc_idx:
        scene_slides = list(board)
        insight_slides = []

    def seg_text(idx: int) -> str:
        s = script[idx]
        raw = str(s.get("text_en") or s.get("text") or "")
        return _EMOTION_TAG_RE.sub("", raw).strip()

    def slide_payload(slide_obj: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        snum = int(slide_obj["slide"])
        img_p = studio_dir / f"slide_{snum:02d}_final.jpg"
        desc = " | ".join(
            str(slide_obj.get(k) or "").strip()
            for k in ("title", "visual", "on_slide_text", "question", "answer")
            if slide_obj.get(k)
        )
        parts: list[dict[str, Any]] = []
        if desc:
            parts.append({"text": f"Storyboard slide {snum}: {desc}"})
        used_img = False
        if img_p.is_file():
            parts.append(image_part(img_p))
            used_img = True
        if not parts:
            parts.append({"text": f"Storyboard slide {snum}"})
        return parts, used_img

    est_tokens = sum(_est_text_tokens(seg_text(i)) for i in range(len(script)))
    n_slide_imgs = 0
    for sl in board:
        snum = int(sl["slide"])
        if (studio_dir / f"slide_{snum:02d}_final.jpg").is_file():
            n_slide_imgs += 1
            est_tokens += EST_IMAGE_TOKENS
        est_tokens += _est_text_tokens(str(sl.get("title", "")) + " " + str(sl.get("visual", "")))
    est_usd = round((est_tokens / 1_000_000.0) * INPUT_USD_PER_MTOK, 6)

    meta = {
        "dry_run": dry_run,
        "model": mdl,
        "dim": out_dim,
        "segments": len(script),
        "slides": len(board),
        "slide_images_used": n_slide_imgs,
        "est_input_tokens": est_tokens,
        "est_usd": est_usd,
    }
    if dry_run:
        return None, meta

    api_key, base_url = resolve_credentials()

    seg_vecs: dict[int, list[float]] = {}
    for i in range(len(script)):
        seg_vecs[i] = embed_text(
            f"Narration segment: {seg_text(i)}",
            model=mdl, output_dimensionality=out_dim,
            api_key=api_key, base_url=base_url,
        )

    slide_vecs: dict[int, list[float]] = {}
    for sl in board:
        snum = int(sl["slide"])
        parts, _ = slide_payload(sl)
        slide_vecs[snum] = embed_content(
            parts, model=mdl, output_dimensionality=out_dim,
            api_key=api_key, base_url=base_url,
        )

    by_script_idx: dict[int, dict[str, Any]] = {}
    for kind, idxs, group_slides in (
        ("narration", narr_idx, scene_slides),
        ("discussion", disc_idx, insight_slides),
    ):
        if not idxs:
            continue
        snums = [int(s["slide"]) for s in group_slides]
        sim_mat = [
            [cosine_similarity(seg_vecs[i], slide_vecs[sn]) for sn in snums]
            for i in idxs
        ]
        assigned = monotonic_assign(sim_mat, snums)
        for seg_i, chosen_slides in zip(idxs, assigned):
            by_script_idx[seg_i] = {
                "chunk": 0,
                "kind": kind,
                "script_index": seg_i,
                "slides": chosen_slides,
            }

    chunks = [by_script_idx[i] for i in sorted(by_script_idx.keys())]
    for n, c in enumerate(chunks, 1):
        c["chunk"] = n
    return chunks, meta


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("index-insights", help="Embed AGY chapter insights and find synthesis pairs.")
    p_ins.add_argument("--mythologies-dir", default=str(PROJECT_ROOT / "mythologies"))
    p_ins.add_argument("--index-path", default=str(PROJECT_ROOT / "quizzes" / "insight_embeddings.json"))
    p_ins.add_argument("--mythology", default=None)
    p_ins.add_argument("--top", type=int, default=5, help="Top cross-chapter synthesis pairs to show.")
    p_ins.add_argument("--min-sim", type=float, default=0.55)
    p_ins.add_argument("--model", default="")
    p_ins.add_argument("--dim", type=int, default=0)
    p_ins.add_argument("--redo", action="store_true")
    p_ins.add_argument("--dry-run", action="store_true")

    p_var = sub.add_parser("check-variations", help="Embed Hero + variation slices to flag duplicates/drift.")
    p_var.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_var.add_argument("--chapter", required=True)
    p_var.add_argument("--dup-threshold", type=float, default=DEFAULT_DUP_THRESHOLD)
    p_var.add_argument("--drift-threshold", type=float, default=DEFAULT_DRIFT_THRESHOLD)
    p_var.add_argument("--model", default="")
    p_var.add_argument("--dim", type=int, default=0)
    p_var.add_argument("--dry-run", action="store_true")

    p_av = sub.add_parser("align-av", help="Preview cross-modal embedding alignment for a chapter.")
    p_av.add_argument("--mythology", default="mythologies/ramayana_dutt_agy_bench")
    p_av.add_argument("--chapter", required=True)
    p_av.add_argument("--model", default="")
    p_av.add_argument("--dim", type=int, default=0)
    p_av.add_argument("--dry-run", action="store_true")

    args = ap.parse_args(argv)

    try:
        if args.command == "index-insights":
            idx_path = Path(args.index_path)
            res = index_insights(
                Path(args.mythologies_dir),
                idx_path,
                mythology_filter=args.mythology,
                model=args.model or None,
                dim=args.dim or None,
                dry_run=args.dry_run,
                redo=args.redo,
            )
            if not args.dry_run and idx_path.is_file():
                res["top_synthesis_pairs"] = find_synthesis_pairs(
                    idx_path, top_k=args.top, min_sim=args.min_sim,
                )
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

        if args.command == "check-variations":
            myth_root = resolve_mythology_root(args.mythology)
            res = check_chapter_variations(
                myth_root,
                args.chapter,
                dup_threshold=args.dup_threshold,
                drift_threshold=args.drift_threshold,
                model=args.model or None,
                dim=args.dim or None,
                dry_run=args.dry_run,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if args.dry_run:
                return 0
            s = res.get("summary") or {}
            return 1 if (s.get("flagged_dup") or s.get("flagged_drift")) else 0

        if args.command == "align-av":
            import av_map_stage as ams
            myth_root = resolve_mythology_root(args.mythology)
            ch_dir = assert_inside(myth_root, Path("outputs") / args.chapter)
            script, board, narr_count = ams.load_inputs(ch_dir, args.chapter)
            if not script or not board:
                print(f"missing script or storyboard in {ch_dir}", file=sys.stderr)
                return 2
            narr_idx, disc_idx = ams.split_script(script, narr_count)
            chunks, meta = align_av_embeddings(
                ch_dir, script, board, narr_idx, disc_idx,
                model=args.model or None, dim=args.dim or None, dry_run=args.dry_run,
            )
            out = {"meta": meta, "chunks": chunks}
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
    except (EmbeddingKeyMissing, FileNotFoundError, ValueError) as e:
        print(f"embeddings error: {e}", file=sys.stderr)
        return 2
    except EmbeddingAPIError as e:
        print(f"embeddings API error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
