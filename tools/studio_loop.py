#!/usr/bin/env python3
"""MythologyMuse - one studio generation round from the CLI (loop primitive).

Resolves ONE sheet or panel target exactly like the studio server, runs the
deterministic pre-scan on the prompt, and - only with --live - spends one
generation round (loop default: 1 candidate). Default is dry-run: resolve +
pre-scan, $0.

For Gemini (`IMAGE_PROVIDER=gemini`, default): `--live` uses the 50%-off
Gemini Batch API (`:batchGenerateContent`) by default so no round ever
accidentally pays full real-time pricing. For multi-slide Round 2-3 QA fixes,
group all failed targets into a single batch with:
    python3 tools/gemini_image_batch.py submit --chapter <id> --slides-missing --live --wait
Pass `--realtime` only as an explicit full-price synchronous escape hatch.

The agent drives the closed loop under the comic-art-critique skill: at most
3 rounds per image. Every round after the first must cite the changed source
(round 2 may re-roll unchanged sources once, for pure composition luck, and
must say so).

Usage:
    python3 tools/studio_loop.py --chapter <id> --slide <N>          # dry run
    python3 tools/studio_loop.py --chapter <id> --slide <N> --live   # 1 batched round (Gemini)
    python3 tools/studio_loop.py --chapter <id> --sheet <ref> --live
    python3 tools/studio_loop.py --chapter <id> --slide <N> --live --realtime

Exit: 0 = round complete (or dry-run clean), 1 = pre-scan/generate failure,
      2 = bad invocation.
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

import server as server_mod  # noqa: E402
import image_gen as image_gen_mod  # noqa: E402

GORE = re.compile(
    r"(?i)\bblood\w*|\bslay\w*|slaughter|massacre|\bgore\w*|corpse|"
    r"severed|dismember\w*|decapitat\w*|entrails|mutilat\w*")
FACELESS = re.compile(
    r"(?i)faceless|featureless|blank fac\w*|without fac\w*|\bno fac\w*|"
    r"no distinct faces|no readable facial|only \w[^.]* visible face")
NEGATED_HEADGEAR_OR_COUNT = re.compile(
    r"(?i)\b(?:no|without)\s+(?:a\s+|any\s+)?(?:crown|mukuta|kiritamukuta|"
    r"kirita-mukuta|karanda|tiara|second\s+\w+)\b"
)
UPRIGHT_WEAPON = re.compile(
    r"(?i)\b(?:bow|kodanda|mace|gada|staff|danda|spear|axe|trident)\b[^.]{0,45}"
    r"\b(?:grounded\s+upright|resting\s+upright|standing\s+upright|"
    r"balanced\s+on\s+its\s+tip|planted\s+upright)\b|"
    r"\b(?:grounded\s+upright|resting\s+upright|standing\s+upright|"
    r"planted\s+upright)\b[^.]{0,45}"
    r"\b(?:bow|kodanda|mace|gada|staff|danda|spear|axe|trident)\b"
)
GOLDEN_CORD_TOPKNOT = re.compile(r"(?i)golden[- ]cord\s+topknot")
DARK_HAIR_COLOR = re.compile(
    r"(?i)\b(?:dark[- ]brown|jet[- ]black|black|dark|reddish[- ]brown)\s+hair\b"
)
CROWD_NOUNS = re.compile(
    r"(?i)\b(?:citizens|townsfolk|villagers|crowd|onlookers|courtiers|spectators)\b"
)
SEATED_POSE = re.compile(r"(?i)\b(?:seated|cross-legged|sits|sitting|meditat\w*|yoga|dhyana)\b")
WALKING_POSE = re.compile(r"(?i)\b(?:standing|walking|striding|traveling|wandering)\b")
SAGE_STAFF_NOUN = re.compile(
    r"(?i)\b(?:ascetic\s+staff|bamboo\s+staff|walking\s+staff|danda)\b|"
    r"\b(?:sage|rishi|valmiki|vasishtha|agastya|vishwamitra|bharadwaja)\b[^.]{0,120}\bstaff\b|"
    r"\bstaff\b[^.]{0,120}\b(?:sage|rishi|valmiki|vasishtha|agastya|vishwamitra|bharadwaja)\b"
)
AERIAL_HUMAN_PROPS = re.compile(
    r"(?i)\b(?:rice\s+baskets?|woven\s+baskets?|grain\s+baskets?|baskets?|"
    r"wealth\s+jars?|clay\s+jars?|brass\s+jars?|paddy\s+sheaves?|water\s+basins?|"
    r"palm-leaf\s+scrolls?|musicians?|dundubhis?|mridangas?|panavas?|vinas?|veenas?|"
    r"theatres?|amphitheatres?|bards?|genealogists?|"
    r"cattle|cows?|horses?|warhorses?|steeds?|elephants?|tuskers?|cavalry|riders?)\b"
)
FOREGROUND_PLANE_WORDS = re.compile(
    r"(?i)\b(?:terrace|balustrade|balcony|foreground\s+(?:open-air\s+)?(?:pillared\s+)?"
    r"(?:theatre\s+)?pavilion|foreground\s+colonnade|foreground\s+courtyard|"
    r"foreground\s+garden\s+terrace)\b"
)
AERIAL_VANTAGE_TERRACE = re.compile(
    r"(?i)\b(?:high\s+aerial\s+(?:vantage|view)|aerial\s+vantage)\b[^.]{0,60}"
    r"\boverlooking\b[^.]{0,60}\b(?:foreground\s+[^.]{0,40})?"
    r"(?:terrace|balustrade|parade\s+terrace|pavilion)\b"
)
BELOW_TERRACE_SUBJECTS = re.compile(
    r"(?i)\bbelow\s+(?:the\s+)?(?:foreground\s+)?(?:palace\s+|parade\s+|sandstone\s+)?"
    r"(?:terrace|balustrade|balcony)\b[^.]{0,160}"
    r"\b(?:horses?|warhorses?|steeds?|elephants?|tuskers?|cavalry|riders?|"
    r"cattle|cows?|baskets?|musicians?|citizens|warriors?)\b"
)
SWORD_POMMEL_TOUCH = re.compile(
    r"(?i)\b(?:hand|palm|fingers?)\s+(?:rests?|resting|laid|lays?|placed)\b[^.]{0,45}"
    r"\b(?:sword\s+pommel|pommel|sword\s+hilt|scabbard)\b|"
    r"\brest(?:s|ing)?\s+(?:lightly\s+)?on\s+(?:his|her|the)\s+"
    r"(?:sword\s+pommel|pommel|sword\s+hilt|scabbard)\b"
)
CHIN_MUDRA = re.compile(r"(?i)\bchin[- ]mudra\b")
SEATED_THRONE = re.compile(r"(?i)\b(?:throne|simhasana|dais|cushion|bench|armchair)\b")
SWORD_SCABBARD = re.compile(r"(?i)\b(?:sword|scabbard|khadga)\b")
COMBAT_WORDS = re.compile(
    r"(?i)\b(?:battle|fight|clash|duel|combat|attack|unsheathed|drawn\s+sword|wielding\s+(?:a|his)\s+sword)\b"
)
SOLO_WIDE_BENCH = re.compile(
    r"(?i)\b(?:(?:wide|long|broad|cushioned)\s+(?:cushioned\s+|carved\s+|teak\s+|timber\s+|wooden\s+|stone\s+)?bench|"
    r"sofa|settee|divan)\b"
)
MICRO_FINGER_RING = re.compile(
    r"(?i)\b(?:finger\s+rings?|ring\s+finger|signet\s+ring|"
    r"(?:copper|silver|gold|brass|iron|plain|slender|kusha(?:-grass)?)\s+rings?)\b"
)
SANDAL_DRIFT = re.compile(r"(?i)\bsandals?\b")
PADUKA_NOUN = re.compile(r"(?i)\bpadukas?\b")
PADUKA_PEG = re.compile(r"(?i)\b(?:toe-knob|toe-peg|wooden\s+peg)\b")
NON_WARRIOR_ROLE = re.compile(
    r"(?i)\b(?:sage|rishi|brahmarshi|priest|purohita|counselor|counsellor|minister|"
    r"advisor|scholar|hermit|ascetic|bard|musician|storyteller|narrator|youth|boy|girl|queen|attendant)\b"
)
COMBATANT_ROLE = re.compile(
    r"(?i)\b(?:warrior|archer|soldier|rakshasa|demon|commander|general|hunter|asura|vanara|martial)\b"
)
LOOSE_HANDHELD_PROP = re.compile(
    r"(?i)\b(?:walking\s+staff|bamboo\s+staff|ascetic\s+staff|brahma-?danda|\bdanda\b|"
    r"kamandalu|palm-leaf\s+(?:scroll|codex|treatise|ledger|scriptures?)|"
    r"rolled\s+(?:linen\s+|palm-leaf\s+)?scroll|judicial\s+rod|court\s+baton|"
    r"revenue\s+tablet|lekhani|brass\s+stylus|sruk\s+(?:ritual\s+)?(?:ghee\s+)?ladle|"
    r"achamani|\bvina\b|\bveena\b|\btambura\b|offering\s+tray)\b"
)
ABSENT_DEVICE_CAPTION = re.compile(
    r"(?i)\b(?:phone|smartphone|mobile|device|screen)\b[^.!?]{0,60}"
    r"\b(?:switched\s+off|turned\s+off|off\s+elsewhere|elsewhere|another\s+room|"
    r"put\s+away|away|aside)\b|"
    r"\b(?:leave|keep)\s+(?:your\s+|the\s+)?(?:phone|smartphone|mobile|device)\b[^.!?]{0,40}"
    r"\b(?:off|elsewhere|another\s+room|away|aside)\b"
)
DEVICE_PROMPT_NOUNS = re.compile(
    r"(?i)\b(?:smartphone|cellphone|mobile\s+phone|phone|canvas\s+pouch)\b"
)
TEXT_MAGNET_PROP = re.compile(
    r"(?i)\b(?:plan\s+sheet|numbered\s+(?:check\s*points?|items?|list|steps?|points?)|"
    r"checklist|labeled|labelled|title\s+card|written\s+(?:words?|notes?|labels?|title)|"
    r"word\s+list|chart|diagram|signpost|inscribed\s+banner)\b"
)
INWARD_ANGLE_POSE = re.compile(
    r"(?i)\b(?:angled\s+inward|three-quarter\s+bow|inward\s+three-quarter|"
    r"bowing\s+toward|facing\s+the\s+throne|facing\s+(?:and\s+looking\s+up\s+)?toward\s+the\s+king|"
    r"back\s+to\s+the\s+(?:camera|viewer)|upstage)\b"
)
FOREHEAD_MARK_NOUN = re.compile(
    r"(?i)\b(?:u-shaped\s+tilak|u-tilak|tilak|tripundra|bindi|forehead\s+mark)\b"
)


def prescan_prompt(
    prompt: str,
    aspect: str,
    *,
    num_staged_faces: int | None = None,
    max_faces: int | None = None,
    is_aerial_scene: bool = False,
    on_slide_text: str | None = None,
) -> tuple[list, list]:
    """Deterministic gate before any paid call. Returns (fatal, warnings)."""
    fatal, warnings = [], []
    if not isinstance(prompt, str) or not prompt.strip():
        fatal.append("empty prompt")
        return fatal, warnings
    if image_gen_mod.SIZE_BY_ASPECT.get(aspect) is None:
        fatal.append(f"unknown aspect {aspect!r}")
    m = GORE.search(prompt)
    if m:
        fatal.append(f"policy-lexicon hit: {m.group()!r} — rewrite, then render")
    m = FACELESS.search(prompt)
    if m:
        fatal.append(f"face-negation hit: {m.group()!r} — rewrite with backs-to-viewer/blur/distant/crop wording (never 'faceless'), then render")
    m = NEGATED_HEADGEAR_OR_COUNT.search(prompt)
    if m:
        fatal.append(
            f"negated-headgear/count hit: {m.group()!r} — use positive wording "
            "(e.g. 'bare-headed with exposed dark hair in a topknot' or 'the lone craft'), then render"
        )
    m = UPRIGHT_WEAPON.search(prompt)
    if m:
        fatal.append(
            f"unsupported-upright-weapon hit: {m.group()!r} — use an explicit physical support "
            "('gripped firmly in left/right hand', 'slung across back', or 'lying flat on the ground'), then render"
        )
    m = CHIN_MUDRA.search(prompt)
    if m:
        fatal.append(
            f"literal-token trap hit: {m.group()!r} — Gemini reads 'chin' literally and presses the hand under the chin; "
            "use 'open palm-outward gesture' or explicit jnana-mudra finger geometry instead"
        )
    if any(
        SEATED_POSE.search(sent) and SAGE_STAFF_NOUN.search(sent) and not WALKING_POSE.search(sent)
        for sent in re.split(r"[.!?]+", prompt)
    ):
        fatal.append(
            "seated-sage-staff hit: seated or meditating sage must omit staff/danda completely from the prompt"
        )
    if on_slide_text and ABSENT_DEVICE_CAPTION.search(on_slide_text):
        dm = DEVICE_PROMPT_NOUNS.search(prompt)
        if dm:
            fatal.append(
                f"absent-object contradiction: caption keeps phone/device off or elsewhere, "
                f"so omit {dm.group()!r} completely and describe the bare space positively"
            )
    if GOLDEN_CORD_TOPKNOT.search(prompt) and not DARK_HAIR_COLOR.search(prompt):
        warnings.append(
            "golden-cord topknot without explicit dark hair color risks blonde hair bleed — add 'dark-brown hair'"
        )
    if is_aerial_scene and AERIAL_HUMAN_PROPS.search(prompt) and not FOREGROUND_PLANE_WORDS.search(prompt):
        warnings.append(
            "aerial-plate scale-mismatch risk: close-up props/animals/groups on an aerial city plate "
            "without a foreground terrace/balustrade/pavilion plane - stage them on an elevated foreground plane overlooking the skyline"
        )
    if is_aerial_scene and AERIAL_VANTAGE_TERRACE.search(prompt):
        warnings.append(
            "aerial-plate camera-order risk: lead with 'From an elevated close-foreground terrace...' "
            "instead of 'From a high aerial vantage overlooking a terrace' so the camera stays on the terrace deck"
        )
    if is_aerial_scene and BELOW_TERRACE_SUBJECTS.search(prompt):
        warnings.append(
            "aerial-plate placement risk: subjects staged 'below the terrace' land on the miniature city plate "
            "and trigger scale mismatch or smeared faces - stage foreground animals/props/people ON the terrace instead"
        )
    if SWORD_POMMEL_TOUCH.search(prompt):
        warnings.append(
            "sword-pommel collision risk: resting a hand on a belted sword pommel or scabbard during a "
            "non-combat pose triggers hip-swap/floating-scabbard bleed - keep both hands empty (e.g. flat on rail) and omit occluded scabbard words"
        )
    if any(
        SEATED_POSE.search(sent)
        and SEATED_THRONE.search(sent)
        and SWORD_SCABBARD.search(sent)
        and not COMBAT_WORDS.search(sent)
        for sent in re.split(r"[.!?]+", prompt)
    ):
        warnings.append(
            "seated-throne sword collision risk: seated non-combat royals mentioning sword/scabbard bleed clipping "
            "scabbards through throne armrests - omit sword/scabbard wording and rest both hands on armrests or in anjali"
        )
    if num_staged_faces == 1 and SOLO_WIDE_BENCH.search(prompt):
        warnings.append(
            "solo-wide-bench duplication risk: seating 1 character on a wide/cushioned bench can spawn a duplicate "
            "side-by-side figure - use a single-seat armchair or compact chair at a small table"
        )
    tm = TEXT_MAGNET_PROP.search(prompt)
    if tm:
        warnings.append(
            f"text-magnet prop risk: {tm.group()!r} invites on-image printed words or digits - "
            "replace with unlabelled paper and plain horizontal ink strokes (no letters or numbers)"
        )
    for sent in re.split(r"[.!?]+", prompt):
        if (
            INWARD_ANGLE_POSE.search(sent)
            and FOREHEAD_MARK_NOUN.search(sent)
            and not SEATED_THRONE.search(sent)
        ):
            fm = FOREHEAD_MARK_NOUN.search(sent)
            warnings.append(
                f"inward-angle forehead-mark risk: pairing an inward/bowing pose with {fm.group()!r} "
                "forces the figure square toward the camera - omit forehead marks on angled-inward or bowing figures"
            )
            break
    if num_staged_faces is not None and max_faces is not None and num_staged_faces >= max_faces:
        cm = CROWD_NOUNS.search(prompt)
        if cm:
            warnings.append(
                f"crowd noun {cm.group()!r} at face cap ({num_staged_faces}/{max_faces}) "
                "risks unscripted 5th face or smeared background faces — omit crowd or crop to architectural edges"
            )
    if "photoreal" in prompt.lower():
        warnings.append("prompt mentions photorealism; style strips it")
    if len(prompt) > 1600:
        warnings.append(
            f"prompt length ({len(prompt)} chars > 1600) risks attention dilution "
            "on multi-ref 1K panels - keep muse_prompt concise (~900-1,300 chars) "
            "and rely on the attached finalized place sheet"
        )
    return fatal, warnings


def prescan_sheet_prompt(
    prompt: str,
    entity_type: str = "character",
    role: str = "",
) -> tuple[list, list]:
    """Deterministic $0 gate for Stage P / Batch entity model-sheet prompts."""
    fatal, warnings = [], []
    if not isinstance(prompt, str) or not prompt.strip():
        fatal.append("empty sheet prompt")
        return fatal, warnings
    m = GORE.search(prompt)
    if m:
        fatal.append(f"policy-lexicon hit: {m.group()!r}")
    m = FACELESS.search(prompt)
    if m:
        fatal.append(f"face-negation hit: {m.group()!r}")
    m = CHIN_MUDRA.search(prompt)
    if m:
        fatal.append(
            f"literal-token trap hit: {m.group()!r} - replace with 'open palm-outward gesture' or relaxed empty hands"
        )
    if (entity_type or "").strip().lower() == "character":
        rm = MICRO_FINGER_RING.search(prompt)
        if rm:
            warnings.append(
                f"micro-finger-ring risk ({rm.group()!r}): tiny finger rings at 1K full-body scale cause mismatched "
                "ring counts or dropped fingers - omit finger rings and keep hands bare/unadorned"
            )
        sm = SANDAL_DRIFT.search(prompt)
        if sm:
            warnings.append(
                f"footwear-drift risk ({sm.group()!r}): 'sandals' renders modern V-strap thong sandals - "
                "default barefoot or describe strapless toe-knob padukas without 'sandals'"
            )
        elif PADUKA_NOUN.search(prompt) and not PADUKA_PEG.search(prompt):
            warnings.append(
                "footwear-drift risk ('padukas' without toe-knob/toe-peg): specify 'toe-knob' / 'toe-peg' geometry or default barefoot"
            )
        ctx = f"{role} {prompt[:260]}"
        if NON_WARRIOR_ROLE.search(ctx) and not COMBATANT_ROLE.search(ctx):
            pm = LOOSE_HANDHELD_PROP.search(prompt)
            if pm:
                warnings.append(
                    f"non-warrior-prop risk ({pm.group()!r}): keep non-warrior standing model-sheets empty-handed "
                    "(omit loose handheld staffs, scrolls, codices, styluses, batons, ladles, kamandalus, vinas) so props never bleed into panels"
                )
    return fatal, warnings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--slide", type=int, default=None)
    g.add_argument("--sheet", default=None)
    ap.add_argument("--live", action="store_true",
                    help="spend one generation round (default: dry-run)")
    ap.add_argument("--count", type=int, default=1,
                    help="candidates per round (loop default 1 to save spend)")
    ap.add_argument("--extra", default="")
    ap.add_argument("--provider", default=None, choices=("meta", "gemini"),
                    help="image backend override (default: IMAGE_PROVIDER env, else meta)")
    ap.add_argument("--model", default=None,
                    help="Gemini image model override (e.g. gemini-nano-banana-3)")
    ap.add_argument("--image-size", default=None,
                    help="Gemini image size override (0.5K|1K|2K|4K|8K)")
    ap.add_argument("--allow-missing-refs", action="store_true",
                    help="Gemini batch: allow panels whose ref sheets are not yet finalized")
    ap.add_argument("--max-rounds", type=int, default=3,
                    help="Gemini batch: max paid rounds per target (default 3, 0=unlimited)")
    ap.add_argument("--no-wait", action="store_true",
                    help="Gemini batch: submit async and return batch_name immediately")
    ap.add_argument("--poll-s", type=int, default=15,
                    help="Gemini batch: poll interval in seconds when waiting")
    ap.add_argument("--realtime", action="store_true",
                    help="opt out of 50%%-off Gemini Batch API and call synchronous :generateContent")
    args = ap.parse_args(argv)

    try:
        _, outputs = server_mod.resolve_mythology(args.mythology)
    except ValueError as e:
        print(f"bad mythology: {e}")
        return 2
    h = server_mod.Handler.__new__(server_mod.Handler)
    target = {"kind": "panel", "slide": args.slide} if args.slide else \
        {"kind": "sheet", "ref": args.sheet}
    try:
        resolved = h._resolve_target(outputs, args.chapter, target)
    except (ValueError, KeyError) as e:
        print(f"unresolvable target: {e}")
        return 2

    prov = image_gen_mod.image_provider(args.provider)
    model_name = (
        image_gen_mod.gemini_image_model(args.model)
        if prov == "gemini"
        else image_gen_mod.DEFAULT_MODEL
    )
    use_gemini_batch = (prov == "gemini" and not args.realtime)
    transport = (
        "batchGenerateContent" if use_gemini_batch
        else ("generateContent" if prov == "gemini" else "responses")
    )

    fatal, warnings = prescan_prompt(resolved.get("prompt", ""),
                                     resolved.get("aspect", ""))
    items, unique_refs = [], {}
    if use_gemini_batch and not fatal:
        import gemini_image_batch as gib  # lazy import avoids circular dependency
        img_size = image_gen_mod.gemini_image_size(args.image_size)
        items, b_fatals, unique_refs = gib.build_batch_plan(
            outputs,
            args.chapter,
            [target],
            count=args.count,
            model=model_name,
            image_size=img_size,
            extra=args.extra,
            allow_missing_refs=args.allow_missing_refs,
            max_rounds=args.max_rounds,
        )
        fatal.extend(b_fatals)
        warnings.extend(gib.audit_batch_plan(
            image_gen_mod.images_dir(outputs, args.chapter), items
        ))

    print(json.dumps({"target": target, "label": resolved.get("label"),
                      "provider": prov, "model": model_name,
                      "transport": transport,
                      "aspect": resolved.get("aspect"),
                      "ref_names": resolved.get("ref_names",
                                                [resolved.get("sheet_ref")]),
                      "omitted": resolved.get("omitted", 0),
                      "fatal": fatal, "warnings": warnings,
                      "live": args.live}, indent=1))
    if fatal:
        return 1
    if not args.live:
        print("dry-run clean ($0 spent)")
        return 0

    if use_gemini_batch:
        import gemini_image_batch as gib  # noqa: E402
        print(
            "tip: for multiple QA fixes, batch them together in one job via "
            f"`tools/gemini_image_batch.py submit --chapter {args.chapter} "
            "--slides-missing --live --wait`",
            file=sys.stderr,
        )
        try:
            api_key, base_url = image_gen_mod.gemini_credentials()
            img_size = image_gen_mod.gemini_image_size(args.image_size)
            entry, ledger = gib.submit_plan_live(
                outputs,
                args.chapter,
                items,
                unique_refs,
                model=model_name,
                image_size=img_size,
                api_key=api_key,
                base_url=base_url,
            )
            if args.no_wait:
                print(json.dumps({
                    "submitted": True,
                    "batch_name": entry["batch_name"],
                    "round": entry["round"],
                    "state": entry["state"],
                    "transport": "batchGenerateContent",
                }, indent=1))
                return 0
            images = image_gen_mod.images_dir(outputs, args.chapter)
            rc, report = gib.collect_batch_entry(
                images,
                ledger,
                entry,
                api_key=api_key,
                base_url=base_url,
                wait=True,
                poll_s=args.poll_s,
            )
        except Exception as e:  # noqa: BLE001 - paid attempt failed loudly
            print(f"round failed: {e}")
            return 1
        if rc != 0:
            print(json.dumps(report, indent=1))
            return 1
        print(json.dumps({
            "candidates": [s["path"] for s in report.get("saved") or []],
            "refs": resolved.get("ref_names", []),
            "omitted_refs": 0,
            "transport": "batchGenerateContent",
            "batch_name": entry["batch_name"],
            "round": entry["round"],
            "fallback": False,
            "fallback_reason": "",
        }, indent=1))
        return 0

    try:
        out = image_gen_mod.generate_sync(
            prompt=resolved["prompt"], aspect=resolved["aspect"],
            file_prefix=resolved["prefix"],
            dest_dir=image_gen_mod.images_dir(outputs, args.chapter),
            extra=args.extra, kind=resolved.get("kind", "panel"),
            sheet_ref=resolved.get("sheet_ref"),
            style_which=resolved.get("style_which", "characters"),
            cast=resolved.get("cast", []),
            candidates=args.count,
            log={"slide": resolved.get("slide")}
            if resolved.get("slide") else None,
            provider=prov,
            model=args.model,
            image_size=args.image_size)
    except Exception as e:  # noqa: BLE001 - paid attempt failed loudly
        print(f"round failed: {e}")
        return 1
    lin = out["lineage"]
    print(json.dumps({"candidates": [c["image_path"] for c in out["candidates"]],
                      "refs": lin.get("refs"), "omitted_refs": lin.get("omitted_refs"),
                      "transport": lin.get("transport", transport),
                      "fallback": lin.get("fallback"),
                      "fallback_reason": lin.get("fallback_reason", "")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
