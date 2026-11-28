#!/usr/bin/env python3
"""MythologyMuse — build a self-contained critique packet for a worker.

A worker (subagent) needs everything to judge one image without holding the
whole chapter in context: the candidate, a cheap thumbnail for staging/frame
checks, the slide spec, both prompt copies, the staged roster rows, and
ledger standing. This script assembles that packet (read-only, except for
thumbnails it writes).

Usage:
    python3 tools/critique_packet.py --chapter <id> --slide <N> [--candidate <path>]
    python3 tools/critique_packet.py --chapter <id> --sheet <ref> [--candidate <path>]

When `--candidate` is omitted, automatically picks the highest-numbered
candidate file in `studio_images/` (e.g. `slide_03_candidate_2.jpg` after
Round 2).

Options: --thumb-dir DIR (default /tmp/<chapter>_thumbs, 768px max side),
--out PATH (default /tmp/critique_<chapter>_<target>.json).

Prints the packet path. Exit: 0 ok, 2 bad invocation / missing input.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "studio"))

import image_gen as ig  # noqa: E402
from server import resolve_mythology  # noqa: E402

THUMB_MAX = 768


def latest_candidate(imgdir: Path, kind: str, ref: str) -> Path | None:
    """Return the highest-numbered candidate file for a panel or sheet."""
    prefix = (
        f"slide_{int(ref):02d}_candidate"
        if kind == "panel"
        else f"sheet_{ig.sheet_safe(ref)}_candidate"
    )
    pat = re.compile(rf"^{re.escape(prefix)}_(\d+)\.jpg$")
    best_n, best_p = 0, None
    if imgdir.is_dir():
        for p in imgdir.iterdir():
            m = pat.match(p.name)
            if m and p.is_file():
                n = int(m.group(1))
                if n > best_n:
                    best_n, best_p = n, p
    return best_p


def load_json(path: Path, default):
    return json.loads(path.read_text()) if path.is_file() else default


def make_thumb(candidate: Path, thumb_dir: Path) -> str | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    thumb_dir.mkdir(parents=True, exist_ok=True)
    out = thumb_dir / (candidate.stem + "_thumb.jpg")
    im = Image.open(candidate).convert("RGB")
    im.thumbnail((THUMB_MAX, THUMB_MAX))
    im.save(out)
    return str(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--slide", type=int, default=None)
    g.add_argument("--sheet", default=None)
    ap.add_argument("--candidate", default=None,
                    help="path to candidate image (default: latest candidate in studio_images/)")
    ap.add_argument("--thumb-dir", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    try:
        _, outputs = resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"bad mythology: {e}")
        return 2
    chdir = Path(outputs) / args.chapter
    if args.candidate:
        cand = Path(args.candidate)
    else:
        kind = "panel" if args.slide is not None else "sheet"
        ref = str(args.slide) if args.slide is not None else args.sheet
        cand = latest_candidate(chdir / "studio_images", kind, ref)
        if cand is None:
            print(f"no candidates found for {kind} {ref} in {chdir / 'studio_images'}")
            return 2
    if not cand.is_file():
        print(f"missing candidate: {cand}")
        return 2
    thumb_dir = Path(args.thumb_dir) if args.thumb_dir \
        else Path(f"/tmp/{args.chapter}_thumbs")

    led = load_json(Path(outputs) / "sheet_verdicts.json", {"entities": {}})
    entities_led = led.get("entities") if isinstance(led.get("entities"), dict) else {}
    standing = {
        k: v.get("verdict")
        for k, v in entities_led.items()
        if isinstance(v, dict)
    }

    if args.slide is not None:
        tag = f"slide_{args.slide}"
        sb = load_json(chdir / f"comic_storyboard_{args.chapter}.json", [])
        hi = load_json(chdir / f"comic_storyboard_hindi_{args.chapter}.json", [])
        rp = load_json(chdir / f"comic_render_plan_{args.chapter}.json", {"roster": [], "slides": []})
        mp = load_json(chdir / f"comic_muse_prompts_{args.chapter}.json", [])
        spec = next((s for s in sb if str(s.get("slide")) == str(args.slide)), None)
        hindi = next((s for s in hi if str(s.get("slide")) == str(args.slide)), None)
        plan = next((s for s in rp.get("slides", []) if str(s.get("slide")) == str(args.slide)), None)
        muse = next((s for s in mp if str(s.get("slide")) == str(args.slide)), None)
        if spec is None or plan is None:
            print(f"no spec for slide {args.slide}")
            return 2
        staged = (spec.get("characters") or []) + ([spec.get("location")] if spec.get("location") else [])
        roster = [r for r in rp.get("roster", [])
                  if r.get("flow_ref") in staged or r.get("name") in staged]
        imgdir = chdir / "studio_images"
        place_sheet_final = None
        place_sheet_thumb = None
        for r in roster:
            if r.get("kind") == "scene":
                fin = ig.sheet_final(imgdir, r.get("flow_ref") or r.get("name", ""))
                if fin is not None:
                    place_sheet_final = str(fin)
                    place_sheet_thumb = make_thumb(fin, thumb_dir)
                    break
        staged_refs: list[str] = []
        staged_char_refs: list[str] = []
        for sub in (plan or {}).get("subjects") or []:
            if not isinstance(sub, dict):
                continue
            ref = str(sub.get("sheet") or sub.get("ref") or sub.get("name") or "").strip()
            if not ref:
                continue
            if ref not in staged_refs:
                staged_refs.append(ref)
            if str(sub.get("kind") or "").strip().lower() != "scene" and ref not in staged_char_refs:
                staged_char_refs.append(ref)
        for r in roster:
            ref = str(r.get("flow_ref") or r.get("name") or "").strip()
            if not ref:
                continue
            if ref not in staged_refs:
                staged_refs.append(ref)
            if str(r.get("kind") or "").strip().lower() != "scene" and ref not in staged_char_refs:
                staged_char_refs.append(ref)
        staged_sheet_facts: dict[str, dict] = {}
        for ref in staged_refs:
            ent = entities_led.get(ref)
            if isinstance(ent, dict) and isinstance(ent.get("facts"), dict) and ent["facts"]:
                staged_sheet_facts[ref] = ent["facts"]
        staged_character_thumbs: dict[str, str] = {}
        for ref in staged_char_refs:
            fin = ig.sheet_final(imgdir, ref)
            if fin is not None:
                thumb = make_thumb(fin, thumb_dir)
                if thumb:
                    staged_character_thumbs[ref] = thumb
        prev_same_loc_slide = None
        prev_same_loc_image = None
        loc = spec.get("location")
        if loc:
            for prev_s in reversed(sb):
                psn = prev_s.get("slide")
                if psn is None or int(psn) >= args.slide:
                    continue
                if prev_s.get("location") == loc:
                    prev_same_loc_slide = int(psn)
                    prev_fin = imgdir / f"slide_{prev_same_loc_slide:02d}_final.jpg"
                    prev_cand = prev_fin if prev_fin.is_file() else latest_candidate(
                        imgdir, "panel", str(prev_same_loc_slide)
                    )
                    if prev_cand is not None:
                        prev_same_loc_image = str(prev_cand)
                    break
        body = {"spec": spec, "hindi": hindi,
                "prompt_render_plan": (plan or {}).get("muse_prompt"),
                "prompt_muse_copy": (muse or {}).get("muse_prompt"),
                "subjects": (plan or {}).get("subjects"),
                "staged_roster": roster,
                "staged_sheet_facts": staged_sheet_facts,
                "staged_character_thumbnails": staged_character_thumbs,
                "place_sheet_final": place_sheet_final,
                "place_sheet_thumbnail": place_sheet_thumb,
                "prev_same_location_slide": prev_same_loc_slide,
                "prev_same_location_image": prev_same_loc_image}
    else:
        tag = f"sheet_{args.sheet}"
        rp = load_json(chdir / f"comic_render_plan_{args.chapter}.json", {"roster": []})
        rows = [r for r in rp.get("roster", []) if r.get("flow_ref") == args.sheet]
        if not rows:
            print(f"no roster entry for sheet: {args.sheet}")
            return 2
        sheet_ent = entities_led.get(args.sheet)
        sheet_facts = (
            sheet_ent.get("facts")
            if isinstance(sheet_ent, dict) and isinstance(sheet_ent.get("facts"), dict)
            else {}
        )
        body = {"roster": rows[0], "sheet_facts": sheet_facts}

    packet = {"chapter": args.chapter, "target": tag,
              "candidate": str(cand),
              "thumbnail": make_thumb(cand, thumb_dir),
              "ledger_standing": standing,
              **body}
    out = Path(args.out) if args.out \
        else Path(f"/tmp/critique_{args.chapter}_{tag}.json")
    out.write_text(json.dumps(packet, ensure_ascii=False, indent=1))
    print(str(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
