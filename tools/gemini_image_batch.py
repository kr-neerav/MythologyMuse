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
import json
import os
import sys
import time
import urllib.error
import urllib.request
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
    tmp = p.with_suffix(".tmp")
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
def _target_key(kind: str, slide, sheet_ref) -> tuple[str, str]:
    if kind == "panel" and slide is not None:
        return ("panel", str(int(slide)))
    return ("sheet", str(sheet_ref or ""))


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
            tk = _target_key(it.get("kind", "panel"), it.get("slide"), it.get("sheet_ref"))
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
            tk = _target_key(it.get("kind", "panel"), it.get("slide"), it.get("sheet_ref"))
            if tk[1] and it.get("prompt"):
                last[tk] = str(it["prompt"])
    return last


def audit_batch_plan(images: Path, items: list[dict]) -> list[str]:
    """Return non-fatal advisory warnings (e.g. unchanged prompt on Round 2+)."""
    prev_prompts = last_rendered_prompts(images)
    warnings: list[str] = []
    seen: set[tuple[str, str]] = set()
    for it in items:
        tk = _target_key(it.get("kind", "panel"), it.get("slide"), it.get("sheet_ref"))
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


def resolve_batch_targets(
    outputs: Path,
    chapter: str,
    *,
    sheets: str | None = None,
    sheets_missing: bool = False,
    slides: str | None = None,
    all_slides: bool = False,
    slides_missing: bool = False,
) -> list[dict]:
    """Resolve CLI target selectors into studio target dicts."""
    modes = sum(bool(x) for x in (sheets, sheets_missing, slides, all_slides, slides_missing))
    if modes != 1:
        raise ValueError(
            "pass exactly one of --sheets, --sheets-missing, --slides, "
            "--all-slides, or --slides-missing"
        )
    b = bundle_mod.chapter_bundle(outputs, chapter)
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
    extra: str = "",
    allow_missing_refs: bool = False,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    smart_count: bool = False,
    edit_from: Path | str | None = None,
    edit_note: str = "",
    edit_specs: dict[str, dict] | None = None,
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
    rp_path = Path(outputs) / chapter / f"comic_render_plan_{chapter}.json"
    if rp_path.is_file():
        try:
            rp_raw = json.loads(rp_path.read_text(encoding="utf-8"))
            for s in (rp_raw.get("slides") or []) if isinstance(rp_raw, dict) else []:
                if isinstance(s, dict) and s.get("slide") is not None and s.get("muse_prompt"):
                    plan_prompts[int(s["slide"])] = str(s["muse_prompt"])
        except (json.JSONDecodeError, OSError):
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
        saved.append({
            "key": key,
            "label": meta["label"],
            "file": meta["dest_file"],
            "path": str(dest),
        })
        if meta.get("kind") == "panel" and meta.get("slide") is not None:
            ref_names = [n for n, _ in meta.get("refs") or []]
            log_rec = {
                "at": time.time(),
                "provider": "gemini",
                "model": entry.get("model"),
                "size": entry.get("image_size"),
                "aspect": meta.get("aspect"),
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
            if meta.get("edit_from"):
                log_rec["edit_from"] = meta["edit_from"]
                if meta.get("edit_note"):
                    log_rec["edit_note"] = meta["edit_note"]
            ig.log_panel(Path(images), int(meta["slide"]), log_rec)
    return {"saved": saved, "errors": errors}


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
    return (0 if not res["errors"] else 1), report


# --- CLI commands -------------------------------------------------------------
def cmd_submit(args) -> int:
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
        )
    except ValueError as e:
        print(f"bad invocation: {e}", file=sys.stderr)
        return 2

    if not targets:
        print(json.dumps({"chapter": args.chapter, "targets": 0, "note": "nothing to submit"}))
        return 0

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

    model = ig.gemini_image_model(args.model)
    image_size = ig.gemini_image_size(args.image_size)
    images = ig.images_dir(outputs, args.chapter)
    use_smart_count = bool(args.smart_count and args.count is None)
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
        extra=args.extra,
        allow_missing_refs=args.allow_missing_refs,
        max_rounds=args.max_rounds,
        smart_count=use_smart_count,
        edit_from=args.edit_from,
        edit_note=args.edit_note,
        edit_specs=edit_specs,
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
            {"key": it["key"], "label": it["label"], "file": it["dest_file"], "round": it["round"]}
            for it in items
        ],
        "warnings": warnings,
        "fatal": fatals,
        "live": bool(args.live),
    }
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
    out_stream = sys.stderr if rc != 0 and "saved_count" not in report and report.get("state") in FAILED_STATES else sys.stdout
    print(json.dumps(report, indent=2), file=out_stream)
    return rc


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
    p_sub.add_argument("--count", type=int, default=None,
                       help="candidates per target (default: 2 for R1 sheets, 1 for R2+ sheets and all slides)")
    p_sub.add_argument("--smart-count", action="store_true",
                       help="allocate 2 candidates on R1 panels with >= 3 character refs, 1 on simpler panels and R2+ retries")
    p_sub.add_argument("--edit-from", default=None,
                       help="base candidate image path (or filename in studio_images/) for surgical 1-target image-to-image repair")
    p_sub.add_argument("--edit-note", default="",
                       help="targeted surgical fix instruction applied to --edit-from while preserving passing elements")
    p_sub.add_argument("--edits-json", default=None,
                       help="JSON file path or inline JSON mapping target ('13', 'slide_13', or sheet ref) -> {edit_from, edit_note?} for mixed multi-target surgical batch edits")
    p_sub.add_argument("--model", default=None,
                       help="Gemini image model (default: GEMINI_IMAGE_MODEL or gemini-3.1-flash-image)")
    p_sub.add_argument("--image-size", default=None, help="0.5K|1K|2K|4K (default: 1K)")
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

    args = ap.parse_args(argv)
    if args.cmd == "submit":
        return cmd_submit(args)
    if args.cmd == "status":
        return cmd_status(args)
    return cmd_collect(args)


if __name__ == "__main__":
    raise SystemExit(main())
