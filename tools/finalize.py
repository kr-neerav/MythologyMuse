#!/usr/bin/env python3
"""MythologyMuse — finalize a passing candidate (free and reversible).

Copies <candidate> to the <final> slot. For sheets it also writes/refreshes
the book-wide ledger entry in sheet_verdicts.json (flow_ref + roster-prompt
sha256 + final-file sha256). For panels it only copies (no ledger).

Usage:
    python3 tools/finalize.py --chapter <id> --slide <N> [--candidate 1 | --latest]
    python3 tools/finalize.py --chapter <id> --sheet <ref> [--candidate 1 | --latest] [--note "..."]

Prints one JSON line. Exit: 0 finalized, 2 bad invocation / missing file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS.parent / "studio"))

import image_gen as ig  # noqa: E402
from server import resolve_mythology  # noqa: E402


def candidate_name(kind: str, ref: str, n: int) -> str:
    if kind == "panel":
        return f"slide_{int(ref):02d}_candidate_{n}.jpg"
    return f"sheet_{ref}_candidate_{n}.jpg"


def latest_candidate_index(imgdir: Path, kind: str, ref: str) -> int | None:
    prefix = (
        f"slide_{int(ref):02d}_candidate"
        if kind == "panel"
        else f"sheet_{ig.sheet_safe(ref)}_candidate"
    )
    pat = re.compile(rf"^{re.escape(prefix)}_(\d+)\.jpg$")
    best = 0
    if imgdir.is_dir():
        for p in imgdir.iterdir():
            m = pat.match(p.name)
            if m and p.is_file():
                best = max(best, int(m.group(1)))
    return best or None


def final_name(kind: str, ref: str) -> str:
    if kind == "panel":
        return f"slide_{int(ref):02d}_final.jpg"
    return f"sheet_{ref}_final.jpg"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


_PALETTE_COLOR_FAMILIES: tuple[tuple[str, re.Pattern], ...] = (
    ("ivory_cream", re.compile(r"(?i)\b(?:ivory|cream|off-white|snow-white|white|alabaster|ecru)\b")),
    ("red_maroon", re.compile(r"(?i)\b(?:maroon|crimson|scarlet|vermilion|ruby|burgundy|deep\s+red|red)\b")),
    ("saffron_ochre", re.compile(r"(?i)\b(?:saffron|ochre|terracotta|orange|rust|turmeric|bark[- ]cloth|valkala)\b")),
    ("gold_yellow", re.compile(r"(?i)\b(?:golden|gold|yellow|amber|pitambara|mustard)\b")),
    ("blue_indigo", re.compile(r"(?i)\b(?:indigo|royal[- ]blue|cobalt|navy|sapphire|blue|slate[- ]blue)\b")),
    ("green_emerald", re.compile(r"(?i)\b(?:emerald|forest[- ]green|olive|jade|green)\b")),
    ("purple_violet", re.compile(r"(?i)\b(?:purple|violet|plum|magenta)\b")),
    ("brown_earth", re.compile(r"(?i)\b(?:brown|chestnut|umber|khaki|tan)\b")),
    ("black_charcoal", re.compile(r"(?i)\b(?:black|obsidian|charcoal|ebony)\b")),
)

_GARMENT_SLOTS: tuple[tuple[str, re.Pattern], ...] = (
    ("lower_garment", re.compile(r"(?i)\b(?:dhoti|saree|sari|antariya|trousers|kurta)\b")),
    ("upper_drape", re.compile(r"(?i)\b(?:angavastram|uttariya|shawl|scarf|stole|dupatta|drape)\b")),
)


def _extract_slot_colors(text: str) -> dict[str, set[str]]:
    """Extract primary color families attached to lower_garment / upper_drape phrases."""
    out: dict[str, set[str]] = {}
    if not text:
        return out
    for slot, gpat in _GARMENT_SLOTS:
        colors: set[str] = set()
        for m in gpat.finditer(text):
            # Look backward up to 65 chars (stopping at clause/comma boundary) for modifying colors.
            left_seg = text[max(0, m.start() - 65):m.start()]
            # Split at last comma/semicolon/period so previous garment colors don't bleed in.
            clause = re.split(r"[,.;]", left_seg)[-1]
            # Strip border/trim/brocade tails from primary color matching when another base color exists
            for fam, cpat in _PALETTE_COLOR_FAMILIES:
                if cpat.search(clause):
                    colors.add(fam)
        if colors:
            out[slot] = colors
    return out


def audit_sheet_facts_palette(
    facts: dict | None,
    reference_prompt: str,
    flow_ref: str = "",
) -> list[str]:
    """Warn at $0 when `facts.palette` garment colors conflict with a reference prompt."""
    if not isinstance(facts, dict):
        return []
    pal = str(facts.get("palette") or "").strip()
    ref_p = str(reference_prompt or "").strip()
    if not pal or not ref_p:
        return []
    f_slots = _extract_slot_colors(pal)
    r_slots = _extract_slot_colors(ref_p)
    warnings: list[str] = []
    prefix = f"{flow_ref}: " if flow_ref else ""
    for slot in ("lower_garment", "upper_drape"):
        fc = f_slots.get(slot)
        rc = r_slots.get(slot)
        if not fc or not rc:
            continue
        # Only strip gold_yellow as trim/border when BOTH sides carry a distinct
        # non-gold base color (e.g. ivory+gold vs maroon+gold); preserve gold_yellow
        # when it is the primary garment color (e.g. yellow-gold vs saffron-gold).
        fc_non_gold = {c for c in fc if c != "gold_yellow"}
        rc_non_gold = {c for c in rc if c != "gold_yellow"}
        if fc_non_gold and rc_non_gold:
            fc_cmp, rc_cmp = fc_non_gold, rc_non_gold
        else:
            fc_cmp, rc_cmp = fc, rc
        if fc_cmp.isdisjoint(rc_cmp):
            warnings.append(
                f"{prefix}sheet_facts palette mismatch on {slot}: "
                f"facts={sorted(fc_cmp)} vs repo={sorted(rc_cmp)} "
                "(verify against finalized sheet image so Stage F does not inherit swapped colors)"
            )
    return warnings


def audit_all_sheet_facts(
    myth_root: Path,
    *,
    only_refs: list[str] | set[str] | None = None,
) -> dict:
    """Audit `sheet_verdicts.json` facts against `entity_repository.json` at $0."""
    myth_root = Path(myth_root)
    led_path = myth_root / "outputs" / "sheet_verdicts.json"
    repo_path = myth_root / "entities" / "entity_repository.json"
    led = json.loads(led_path.read_text(encoding="utf-8")) if led_path.is_file() else {}
    repo = json.loads(repo_path.read_text(encoding="utf-8")) if repo_path.is_file() else {}
    entities = led.get("entities") if isinstance(led, dict) else {}
    if not isinstance(entities, dict):
        entities = {}

    repo_by_ref: dict[str, dict] = {}
    for sec in ("characters", "scenes"):
        for ent in (repo.get(sec) or {}).values():
            if isinstance(ent, dict) and ent.get("flow_ref"):
                repo_by_ref[str(ent["flow_ref"])] = ent
    for vref, vent in (repo.get("sheet_variants") or {}).items():
        if isinstance(vent, dict):
            repo_by_ref[str(vent.get("flow_ref") or vref)] = vent

    filter_set = set(only_refs) if only_refs is not None else None
    mismatches: list[str] = []
    missing_facts: list[str] = []
    checked = 0
    for ref, entry in sorted(entities.items()):
        if filter_set is not None and ref not in filter_set:
            continue
        if not isinstance(entry, dict) or entry.get("verdict") != "PASS":
            continue
        checked += 1
        facts = entry.get("facts") if isinstance(entry.get("facts"), dict) else None
        if not facts:
            missing_facts.append(ref)
            continue
        rent = repo_by_ref.get(ref) or {}
        ref_prompt = " ".join(
            str(rent.get(k) or "").strip()
            for k in ("image_prompt", "muse_prompt")
            if rent.get(k)
        )
        mismatches.extend(audit_sheet_facts_palette(facts, ref_prompt, flow_ref=ref))
    return {
        "checked": checked,
        "mismatches": mismatches,
        "missing_facts_count": len(missing_facts),
        "missing_facts": missing_facts,
    }


def build_sheet_entry(name: str, flow_ref: str, kind: str, prompt: str,
                      final_rel: str, final_sha: str, passed_on: str,
                      note: str = "", facts: dict | None = None) -> dict:
    entry = {
        "name": name,
        "flow_ref": flow_ref,
        "kind": kind,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "prompt_source": "comic_render_plan roster",
        "final": final_rel,
        "final_sha256": final_sha,
        "verdict": "PASS",
        "decided_at": int(time.time()),
        "passed_on": passed_on,
        "note": note,
    }
    if isinstance(facts, dict) and facts:
        entry["facts"] = facts
    return entry


def sync_entity_repo(
    myth_root: Path,
    *,
    flow_ref: str,
    name: str,
    kind: str,
    image_prompt: str,
    muse_prompt: str | None = None,
    facts: dict | None = None,
) -> dict:
    """Back-propagate a passing sheet prompt and fact card into `entity_repository.json`."""
    repo_path = Path(myth_root) / "entities" / "entity_repository.json"
    if not repo_path.is_file():
        return {"synced": False, "reason": "no_repo", "flow_ref": flow_ref}
    repo = json.loads(repo_path.read_text(encoding="utf-8"))

    target_ent = None
    ref_l = (flow_ref or "").lower()
    nk = _norm_key(name)
    for sec in ("characters", "scenes"):
        bucket = repo.get(sec) or {}
        for ent in bucket.values():
            if isinstance(ent, dict) and (ent.get("flow_ref") or "").lower() == ref_l:
                target_ent = ent
                break
        if target_ent is not None:
            break
    if target_ent is None and nk:
        for sec in ("characters", "scenes"):
            bucket = repo.get(sec) or {}
            for ent in bucket.values():
                if not isinstance(ent, dict):
                    continue
                ent_ref = (ent.get("flow_ref") or "").lower()
                if (not ent_ref or ent_ref == ref_l) and _norm_key(ent.get("canonical_name", "")) == nk:
                    target_ent = ent
                    break
            if target_ent is not None:
                break

    changed = False
    if target_ent is not None:
        if image_prompt and target_ent.get("image_prompt") != image_prompt:
            target_ent["image_prompt"] = image_prompt
            changed = True
        if muse_prompt is not None and target_ent.get("muse_prompt") != muse_prompt:
            target_ent["muse_prompt"] = muse_prompt
            changed = True
        if isinstance(facts, dict) and facts:
            merged_facts = dict(target_ent.get("sheet_facts") or {})
            merged_facts.update(facts)
            if merged_facts != target_ent.get("sheet_facts"):
                target_ent["sheet_facts"] = merged_facts
                changed = True
        action = "updated" if changed else "unchanged"
    else:
        variants = repo.setdefault("sheet_variants", {})
        existing = variants.get(flow_ref) if isinstance(variants.get(flow_ref), dict) else {}
        new_var = dict(existing)
        new_var.update({
            "name": name,
            "kind": kind,
            "flow_ref": flow_ref,
            "image_prompt": image_prompt,
        })
        if muse_prompt is not None:
            new_var["muse_prompt"] = muse_prompt
        if isinstance(facts, dict) and facts:
            merged_facts = dict(new_var.get("sheet_facts") or {})
            merged_facts.update(facts)
            new_var["sheet_facts"] = merged_facts
        if new_var != existing:
            variants[flow_ref] = new_var
            changed = True
            action = "variant_upserted"
        else:
            action = "unchanged"

    if changed:
        tmp = repo_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(repo, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, repo_path)
    return {"synced": True, "action": action, "flow_ref": flow_ref}


def sync_repo_from_verdicts(myth_root: Path) -> dict:
    """Reconcile `entity_repository.json` with all standing PASS entries in `sheet_verdicts.json`."""
    myth_root = Path(myth_root)
    led_path = myth_root / "outputs" / "sheet_verdicts.json"
    if not led_path.is_file():
        return {"updated": [], "variant_upserted": [], "unchanged": [], "unmatched": []}
    led = json.loads(led_path.read_text(encoding="utf-8"))
    entities = led.get("entities") if isinstance(led, dict) else {}
    if not isinstance(entities, dict):
        return {"updated": [], "variant_upserted": [], "unchanged": [], "unmatched": []}

    by_ref_hash: dict[tuple[str, str], dict] = {}
    outputs_dir = myth_root / "outputs"
    if outputs_dir.is_dir():
        for rp_path in sorted(outputs_dir.glob("*/comic_render_plan_*.json")):
            try:
                rp = json.loads(rp_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            for row in (rp.get("roster") or []) if isinstance(rp, dict) else []:
                if not isinstance(row, dict):
                    continue
                ref = row.get("flow_ref")
                pr = row.get("image_prompt") or ""
                if ref and pr:
                    by_ref_hash[(ref, hashlib.sha256(pr.encode()).hexdigest())] = row
                    by_ref_hash[(ref, hashlib.sha256(pr.strip().encode()).hexdigest())] = row

    updated, variant_upserted, unchanged, unmatched = [], [], [], []
    for ref, entry in sorted(entities.items()):
        if not isinstance(entry, dict) or entry.get("verdict") != "PASS":
            continue
        row = by_ref_hash.get((ref, entry.get("prompt_sha256", "")))
        if not row:
            unmatched.append(ref)
            continue
        res = sync_entity_repo(
            myth_root,
            flow_ref=ref,
            name=row.get("name") or entry.get("name") or ref,
            kind=row.get("kind") or entry.get("kind") or "character",
            image_prompt=row["image_prompt"],
            facts=entry.get("facts") if isinstance(entry.get("facts"), dict) else None,
        )
        act = res.get("action")
        if act == "updated":
            updated.append(ref)
        elif act == "variant_upserted":
            variant_upserted.append(ref)
        else:
            unchanged.append(ref)
    return {
        "updated": updated,
        "variant_upserted": variant_upserted,
        "unchanged": unchanged,
        "unmatched": unmatched,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", default=None)
    g = ap.add_mutually_exclusive_group(required=False)
    g.add_argument("--slide", type=int, default=None)
    g.add_argument("--sheet", default=None)
    ap.add_argument("--candidate", type=int, default=1)
    ap.add_argument("--latest", action="store_true",
                    help="finalize the highest-numbered candidate (ideal after Round 2/3 batch)")
    ap.add_argument("--note", default="")
    ap.add_argument("--facts-json", default=None,
                    help="JSON object of locked sheet facts (camera, landmarks, held_props, headgear)")
    ap.add_argument("--no-sync-repo", action="store_true",
                    help="skip back-propagating sheet prompt/facts into entity_repository.json")
    ap.add_argument("--sync-repo-from-verdicts", action="store_true",
                    help="reconcile entity_repository.json with all standing PASS entries in sheet_verdicts.json")
    ap.add_argument("--audit-facts", action="store_true",
                    help="audit sheet_verdicts.json facts against entity_repository.json for palette mismatches and missing fact cards ($0)")
    ap.add_argument("--verify-hero", action="store_true",
                    help="for --slide, run Gemini Decision hero safety gate (modesty/physics/text/anatomy) BEFORE finalizing")
    ap.add_argument("--decision-model", default=None,
                    help="override Gemini Decision model for --verify-hero")
    ap.add_argument("--force-verify", action="store_true",
                    help="with --verify-hero, finalize even if Decision flags a defect (records verdict in JSON output)")
    args = ap.parse_args(argv)

    try:
        myth_root, outputs = resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"bad mythology: {e}")
        return 2

    if args.audit_facts:
        report = audit_all_sheet_facts(myth_root)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["mismatches"] else 0

    if args.sync_repo_from_verdicts:
        summary = sync_repo_from_verdicts(myth_root)
        print(json.dumps(summary))
        return 0

    if not args.chapter or (args.slide is None and args.sheet is None):
        print("missing required --chapter and (--slide or --sheet)")
        return 2

    parsed_facts = None
    if args.facts_json:
        try:
            parsed_facts = json.loads(args.facts_json)
        except json.JSONDecodeError as e:
            print(f"invalid --facts-json: {e}")
            return 2
        if not isinstance(parsed_facts, dict):
            print("invalid --facts-json: must be a JSON object")
            return 2

    imgdir = Path(outputs) / args.chapter / "studio_images"
    kind = "panel" if args.slide is not None else "sheet"
    ref = str(args.slide) if args.slide is not None else args.sheet
    cand_num = args.candidate
    if args.latest:
        cand_num = latest_candidate_index(imgdir, kind, ref)
        if cand_num is None:
            print(f"no candidates found for {kind} {ref} in {imgdir}")
            return 2
    src = imgdir / candidate_name(kind, ref, cand_num)
    dst = imgdir / final_name(kind, ref)
    if not src.is_file():
        print(f"missing candidate: {src}")
        return 2

    hero_qa_res = None
    if kind == "panel" and args.verify_hero:
        import gemini_decision as gd  # lazy import keeps default path zero-overhead
        try:
            api_key, base_url, resolved_model = gd.resolve_credentials(model=args.decision_model)
            prompts_map = gd._load_slide_prompt_map(imgdir)
            hero_qa_res = gd.evaluate_hero_modesty(
                src,
                api_key=api_key,
                base_url=base_url,
                model=resolved_model,
                scene_prompt=prompts_map.get(int(args.slide), ""),
            )
            hero_qa_res["slide"] = int(args.slide)
        except gd.DecisionKeyMissing as e:
            hero_qa_res = {"skipped": "missing_api_key", "detail": str(e)}
        except gd.DecisionAPIError as e:
            hero_qa_res = {"error": str(e)}
        if isinstance(hero_qa_res, dict) and hero_qa_res.get("band") == "flag" and not args.force_verify:
            print(json.dumps({
                "finalized": False,
                "blocked_by": "hero_decision_qa",
                "target": {kind: ref},
                "candidate": src.name,
                "hero_decision_qa": hero_qa_res,
            }, ensure_ascii=False))
            return 1

    shutil.copy(src, dst)
    rep = {"target": {kind: ref}, "candidate": src.name, "final": str(dst), "ledger": None}
    if hero_qa_res is not None:
        rep["hero_decision_qa"] = hero_qa_res

    if kind == "sheet":
        rp_path = Path(outputs) / args.chapter / \
            f"comic_render_plan_{args.chapter}.json"
        rp = json.loads(rp_path.read_text())
        rows = [r for r in rp["roster"] if r.get("flow_ref") == ref]
        if not rows:
            print(f"no roster entry for sheet ref: {ref}")
            return 2
        row = rows[0]
        led_path = Path(outputs) / "sheet_verdicts.json"
        led = json.loads(led_path.read_text()) if led_path.is_file() else {
            "scope": "book", "entities": {}}
        prev_entry = (led.get("entities") or {}).get(ref)
        prev_facts = prev_entry.get("facts") if isinstance(prev_entry, dict) else None
        merged_facts = dict(prev_facts) if isinstance(prev_facts, dict) else {}
        if parsed_facts:
            merged_facts.update(parsed_facts)
        entry = build_sheet_entry(
            row["name"], ref, row.get("kind", "character"),
            row["image_prompt"], f"{args.chapter}/studio_images/{dst.name}",
            sha256_file(dst), passed_on=f"{args.chapter} {ref}",
            note=args.note, facts=merged_facts or None)
        led.setdefault("entities", {})[ref] = entry
        tmp_led = led_path.with_suffix(".tmp")
        tmp_led.write_text(json.dumps(led, ensure_ascii=False, indent=1))
        os.replace(tmp_led, led_path)
        rep["ledger"] = {"flow_ref": ref, "verdict": "PASS"}
        pal_warns = audit_sheet_facts_palette(merged_facts or None, row["image_prompt"], flow_ref=ref)
        if pal_warns:
            rep["palette_warnings"] = pal_warns
        if not args.no_sync_repo:
            rep["repo_sync"] = sync_entity_repo(
                myth_root,
                flow_ref=ref,
                name=row["name"],
                kind=row.get("kind", "character"),
                image_prompt=row["image_prompt"],
                facts=merged_facts or None,
            )
    print(json.dumps(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
