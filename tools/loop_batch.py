#!/usr/bin/env python3
"""MythologyMuse - multi-target image generation batch runner.

For Gemini (`IMAGE_PROVIDER=gemini`, default): submits ALL targets in ONE
50%-off Gemini Batch API job (`:batchGenerateContent`, via
`tools/gemini_image_batch.py`), both for Round 1 and for Round 2-3 post-QA
regeneration passes. Pass `--no-wait` to submit asynchronously without polling;
pass `--realtime` only as an explicit full-price synchronous escape hatch.

For legacy Meta (`--provider meta`) or `--realtime`: runs one sequential
`studio_loop.py` round per target.

Same exit contract (0 ok, 1 pre-scan/generate/batch failure, 2 bad invocation).

Usage:
    python3 tools/loop_batch.py --chapter <id> --slides 1,2,3 [--live]
    python3 tools/loop_batch.py --chapter <id> --slides-missing [--live] [--no-wait]
    python3 tools/loop_batch.py --chapter <id> --sheets Rama,Ayodhya [--live]
    python3 tools/loop_batch.py --chapter <id> --sheets-missing [--live]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
STUDIO = TOOLS.parent / "studio"
for _p in (str(TOOLS), str(STUDIO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gemini_image_batch as gib  # noqa: E402
import image_gen as image_gen_mod  # noqa: E402
import server as server_mod  # noqa: E402
import studio_loop as loop  # noqa: E402

CAND_RE = re.compile(r"(?:slide_\d+|sheet_.+?)_candidate_\d+\.jpg")


def parse_targets(slides: str | None, sheets: str | None) -> list:
    if bool(slides) == bool(sheets):
        raise ValueError("pass exactly one of --slides / --sheets")
    if slides:
        return [{"kind": "panel", "slide": int(x)} for x in slides.split(",") if x.strip()]
    return [{"kind": "sheet", "ref": x} for x in sheets.split(",") if x.strip()]


def run_one(chapter: str, mythology: str, target: dict, live: bool,
            provider: str | None = None, model: str | None = None,
            image_size: str | None = None, count: int | None = None,
            extra: str = "", realtime: bool = False) -> dict:
    argv = ["--mythology", mythology, "--chapter", chapter]
    argv += ["--slide", str(target["slide"])] if "slide" in target \
        else ["--sheet", target["ref"]]
    if provider:
        argv += ["--provider", provider]
    if model:
        argv += ["--model", model]
    if image_size:
        argv += ["--image-size", image_size]
    if count is not None:
        argv += ["--count", str(count)]
    if extra:
        argv += ["--extra", extra]
    if realtime:
        argv.append("--realtime")
    if live:
        argv.append("--live")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = loop.main(argv)
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 2
    out = buf.getvalue()
    cands = sorted(set(CAND_RE.findall(out)))
    return {"target": target, "rc": rc, "candidates": cands, "live": live}


def _target_id(t: dict) -> tuple[str, str]:
    if t.get("kind") == "panel":
        return ("panel", str(int(t["slide"])))
    return ("sheet", str(t.get("ref") or ""))


def _run_gemini_batch(args, outputs: Path, targets: list[dict]) -> int:
    model = image_gen_mod.gemini_image_model(args.model)
    image_size = image_gen_mod.gemini_image_size(args.image_size)
    images = image_gen_mod.images_dir(outputs, args.chapter)
    if args.count is not None:
        count = args.count
    elif targets[0]["kind"] == "sheet":
        paid = gib.count_paid_rounds(images)
        has_prior = any(
            paid.get(("sheet", str(t.get("ref") or "")), 0) > 0 for t in targets
        )
        count = 1 if has_prior else 2
    else:
        count = 1

    items, fatals, unique_refs = gib.build_batch_plan(
        outputs,
        args.chapter,
        targets,
        count=count,
        model=model,
        image_size=image_size,
        extra=args.extra,
        allow_missing_refs=args.allow_missing_refs,
        max_rounds=args.max_rounds,
    )
    warnings = gib.audit_batch_plan(images, items)

    if fatals or not args.live:
        items_by_tid: dict[tuple[str, str], list[dict]] = {}
        for it in items:
            tid = gib._target_key(it["kind"], it.get("slide"), it.get("sheet_ref"))
            items_by_tid.setdefault(tid, []).append(it)
        for t in targets:
            tid = _target_id(t)
            planned = items_by_tid.get(tid, [])
            t_rc = 0 if planned else 1
            print(json.dumps({
                "target": t,
                "rc": t_rc,
                "candidates": [],
                "planned_files": [p["dest_file"] for p in planned],
                "round": planned[0]["round"] if planned else None,
                "transport": "batchGenerateContent",
                "live": False,
            }))
        if warnings:
            print(json.dumps({"warnings": warnings}), file=sys.stderr)
        if fatals:
            print(json.dumps({"fatal": fatals}), file=sys.stderr)
            return 1
        return 0

    try:
        api_key, base_url = image_gen_mod.gemini_credentials()
    except image_gen_mod.KeyMissing as e:
        print(f"missing key: {e}", file=sys.stderr)
        return 1

    if warnings:
        print(json.dumps({"warnings": warnings}), file=sys.stderr)

    entry, ledger = gib.submit_plan_live(
        outputs,
        args.chapter,
        items,
        unique_refs,
        model=model,
        image_size=image_size,
        api_key=api_key,
        base_url=base_url,
    )
    if args.no_wait:
        print(json.dumps({
            "submitted": True,
            "batch_name": entry["batch_name"],
            "round": entry["round"],
            "state": entry["state"],
            "planned_requests": len(items),
            "transport": "batchGenerateContent",
            "collect_cmd": (
                f"python3 tools/gemini_image_batch.py collect "
                f"--chapter {args.chapter} --batch {entry['batch_name']} --wait"
            ),
        }))
        return 0

    rc, report = gib.collect_batch_entry(
        images,
        ledger,
        entry,
        api_key=api_key,
        base_url=base_url,
        wait=True,
        poll_s=args.poll_s,
    )
    if "saved" not in report:
        print(json.dumps(report), file=sys.stderr)
        return 1

    key_to_tid = {
        it["key"]: gib._target_key(it["kind"], it.get("slide"), it.get("sheet_ref"))
        for it in items
    }
    saved_by_tid: dict[tuple[str, str], list[str]] = {}
    for s in report.get("saved") or []:
        tid = key_to_tid.get(s.get("key"))
        if tid:
            saved_by_tid.setdefault(tid, []).append(s["file"])
    err_by_tid: dict[tuple[str, str], list[str]] = {}
    for e in report.get("errors") or []:
        tid = key_to_tid.get(e.get("key"))
        if tid:
            err_by_tid.setdefault(tid, []).append(str(e.get("error", "")))

    worst = rc
    for t in targets:
        tid = _target_id(t)
        cands = sorted(saved_by_tid.get(tid, []))
        errs = err_by_tid.get(tid, [])
        t_rc = 0 if (cands and not errs) else 1
        worst = max(worst, t_rc)
        rec = {
            "target": t,
            "rc": t_rc,
            "candidates": cands,
            "live": True,
            "transport": "batchGenerateContent",
            "batch_name": entry["batch_name"],
            "round": entry["round"],
        }
        if errs:
            rec["errors"] = errs
        print(json.dumps(rec))
    return worst


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", required=True)
    ap.add_argument("--slides", default=None)
    ap.add_argument("--all-slides", action="store_true")
    ap.add_argument("--slides-missing", action="store_true")
    ap.add_argument("--sheets", default=None)
    ap.add_argument("--sheets-missing", action="store_true")
    ap.add_argument("--count", type=int, default=None)
    ap.add_argument("--extra", default="")
    ap.add_argument("--allow-missing-refs", action="store_true")
    ap.add_argument("--max-rounds", type=int, default=gib.DEFAULT_MAX_ROUNDS)
    ap.add_argument("--provider", default=None, choices=("meta", "gemini"))
    ap.add_argument("--model", default=None)
    ap.add_argument("--image-size", default=None)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--no-wait", action="store_true",
                    help="Gemini batch: submit async and return batch_name immediately")
    ap.add_argument("--poll-s", type=int, default=15)
    ap.add_argument("--realtime", action="store_true",
                    help="opt out of 50%%-off Gemini Batch API and run sequential real-time calls")
    args = ap.parse_args(argv)

    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"bad mythology: {e}")
        return 2

    selector_count = sum(bool(x) for x in (
        args.slides, args.all_slides, args.slides_missing,
        args.sheets, args.sheets_missing,
    ))
    if selector_count != 1:
        print("bad invocation: pass exactly one of --slides, --all-slides, "
              "--slides-missing, --sheets, or --sheets-missing")
        return 2
    if not (outputs / args.chapter).is_dir():
        print(f"unknown chapter: {args.chapter}")
        return 2

    try:
        targets = gib.resolve_batch_targets(
            outputs,
            args.chapter,
            sheets=args.sheets,
            sheets_missing=args.sheets_missing,
            slides=args.slides,
            all_slides=args.all_slides,
            slides_missing=args.slides_missing,
        )
    except ValueError as e:
        print(f"bad invocation: {e}")
        return 2
    if not targets:
        if args.slides_missing or args.sheets_missing:
            print(json.dumps({"chapter": args.chapter, "targets": 0, "note": "nothing to submit"}))
            return 0
        print("bad invocation: empty target list")
        return 2

    prov = image_gen_mod.image_provider(args.provider)
    if prov == "gemini" and not args.realtime:
        return _run_gemini_batch(args, outputs, targets)

    worst = 0
    for t in targets:
        rep = run_one(args.chapter, args.mythology, t, args.live,
                      provider=prov, model=args.model,
                      image_size=args.image_size, count=args.count,
                      extra=args.extra, realtime=args.realtime)
        worst = max(worst, rep["rc"])
        print(json.dumps(rep))
    return worst


if __name__ == "__main__":
    sys.exit(main())
