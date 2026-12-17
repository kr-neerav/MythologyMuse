---
name: comic-art-critique
description: Evaluate a MythologyMuse sheet or hero panel render against the project's captured art feedback and return a verdict with source-layer fixes.
---

# Comic Art Critique (Hero-First Visual Gate + Source-Layer Repair)

Review one newly rendered image at a time (character sheet, place sheet, or hero comic panel) before it is finalized. Always look at the image itself, never review from the prompt alone.

## Hard Ordering Rule: Hero-First Before Variations

1. **Sheets first** -> critique, finalize with `--facts-json` Sheet Fact Cards, and sync `sheet_verdicts.json` / `entity_repository.json`.
2. **Hero panels second** -> critique every hero candidate (`comic-art-critique`), repair failing slides at the source layer (at most 3 batched 50%-off rounds), finalize every PASS.
3. **Mandatory Decision Hero Safety Gate BEFORE variations** -> once chapter heroes are finalized (`slide_NN_final.jpg`), run `gemini-decision-2` (`tools/gemini_image_batch.py qa-heroes --chapter <id> --live`, `~$0.003/ch`) BEFORE generating or evaluating multi-angle variation grids (`variation-video`). Any flagged hero is visually diagnosed here to write an exact anatomical/geometric `--edit-note`, repaired via 50%-off `--edit-from`, re-finalized, and re-verified clean first.

## Inputs & Hybrid Decision Pre-Screen

- **Packet**: build via `tools/critique_packet.py --chapter <id> --slide <N>` (or `--sheet <ref>`) and view the 768px thumbnail alongside `staged_sheet_facts`, `staged_character_thumbnails`, `place_sheet_thumbnail`, and `prev_same_location_image`. Open full-res only to zoom prop-support zones (hands, hips, ground contact, vanara ears).
- **Optional R1 Decision Pre-Screen (`~$0.005/ch`)**: before fanning out Round 1 panel critique workers, run `tools/gemini_image_batch.py qa-heroes --chapter <id> --candidates --live`. Pass any `focus_hints` (`physics_anomaly`, `anatomy_or_prop`, `text_leak`, `hero_modesty_violation`, `cast_or_face_defect`) into that slide's worker brief so the worker zooms straight to suspected P0 defects.

## Verdict & Severity Tiers

Return `PASS`, or `FAIL` with one line per finding: severity (`P0` / `P1` / `P2`), rule broken, what is seen, and the exact source-layer fix.

- **P0 (Blocker - always FAIL)**: floating/detached props or limbs, broken/disconnected bowstring or weapon geometry, wrong character count or missing/duplicate staged person (including twin duplication), unscripted extra face or smeared/blank face, matte/border/letterbox, on-image text or speech bubbles, gross anatomy defect (extra hands/heads/tails, misplaced animal/bird limb or extra talon, or twisted/reversed anatomy where head/neck and legs/feet/talons face opposite directions), obscene/immodest/body-focused framing (nudity or groin obscenity on any character; on female characters any wardrobe glitch, overly revealing attire, suggestive pose, or camera focus on chest/cleavage/midriff/waist/hips/buttocks/lap; traditional bare-torso male attire and male waist/belt/sword detail inserts pass), or canon/caption contradiction (wrong actor/action/place, crowned exile Rama, absent device drawn, teleported stationary landmark).
- **P1 (Identity / Staging - FAIL in R1; fix or surgical `--edit-from` in R2)**: wrong character age/face/garment vs finalized sheet and `staged_sheet_facts`, reversed facing or wrong gesture direction, obstacle/prop collision, unstable one-hand stringed-instrument hold, or aerial scale mismatch.
- **P2 (1K Micro-Detail - advisory note ONLY, never trigger a full reroll at 1K)**: sub-5px ornaments or hairline markings lost at 1K (`yajnopavita` chest cord, 4px forehead tilak dot, small waist dagger, occluded rear clay jar, subtle wristlet/anklet asymmetry).
- **PASS gate**: `0` P0 + `0` P1 -> **PASS** (log any P2 notes without spending another round). When a render has only 1-2 localized P0/P1 defects (detached grip, stray scabbard, broken bowstring, missing sky motif) and framing/landmarks/faces already pass, prefer a 50%-off surgical image-to-image batch edit (`--edit-from <cand> --edit-note "<exact visual fix>"`) over a full multi-ref reroll.

## Visual Inspection Checks

### 1. Staging Fidelity & Composition (Panels)

- **Staged cast only (max 5 faces, prefer <= 4)**: faces only for the staged cast. Flag materialized similes (gods/ancestors/Dharma drawn as people), epithets split into extra people, invoked-but-absent gods, cloud apparitions of the dead, offstage characters, or collectives drawn as individuals. Principals (Rama, Sita, Lakshmana) never drop, merge, or background for minor attendants. Lookalikes stay distinct (Guha = feathered bowman, Lakshmana = clean-shaven sword-bearing youth); vanara stay fully simian (muzzle, fur, tail), never human-prince blends.
- **Crowds & background figures**: backs to viewer, soft blur, small distant figures, edge-cropped hands/lamps, or omitted. On `characters: []` slides over an aerial city plate, stage foreground crowds/musicians on an elevated close-foreground terrace facing squarely away from camera (never 3/4 angles exposing unstaged faces), seated when holding instruments. FAIL any smeared/blank background face. Cap foreground listener backs at 2-3 centered blurred shoulders.
- **Animal/cavalry lineups & no gratuitous animals**: FAIL any live animal or animal-skin/deerskin mat not staged by the storyboard or caption. On `characters: []` aerial plates, prefer riderless mounts, cap large animals at 6 per terrace row with true adult relative scale (never calf-sized elephants beside horses), keep an open paving gap between groups, and enforce unison facing.
- **One apex moment & fight clarity**: stage the single apex beat. Fights show active clash (hostile momentum advancing while defeat reads at edges - recoil, dust, lowered weapons), never an empty aftermath or unbroken charge. Pleading witnesses kneel at the frame edge recoiling away, never centered under the clash. Visions of absent figures must read clearly unreal (glow/edgeless inset).
- **Directed actions, dignity & hierarchy**:
  - Whoever offers, hands, blesses, or addresses a recipient faces that recipient (body, gaze, offered object aligned to the named receiver).
  - **Body-to-target directional alignment (people & creatures)**: when a character or creature attacks, leaps toward, or confronts a target (e.g., Jatayu attacking Ravana in the Pushpaka chariot), its head/neck, chest/torso, AND legs/talons/feet must all orient in the SAME direction aimed toward that target. FAIL if head/beak faces the target while legs/talons curl in the opposite direction, or if the whole creature faces away from the target toward background scenery. Check the target's actual screen quadrant before writing a pose or `--edit-note`.
  - Goddesses travel with dignity: Sita/goddesses are never clutched or carried bodily by an antagonist; stage abductions upright inside a cabin/rail with space between her and the captor (hands on reins/rails/weapons, never on her; feet on cabin floor, hands on rail from inside). One staged woman per panel (FAIL duplicates).
  - Blessings flow down, never up: elders/sages stand upright and bless or gift down; juniors kneel/bow in anjali to receive. Never a prince blessing a sage or a sage kneeling to offer to a prince.
- **Ancient-tech realism & doors**: divine chariots/vimanas have no engines (no smoke, exhaust, fumes, or fire underneath - pale dust/petals only). Name one cabin/pavilion only; keep doors explicitly shut (an "empty doorway" spawns duplicate figures).
- **Same-location continuity**: compare against `place_sheet_final` and `prev_same_location_image`. FAIL if stationary landmarks (huts, trees, fire altars, stone borders, paths) teleport, swap left/right, disappear, or shift framing. Verify the scene subject carries `kind: "scene"` and both prompt copies match the place sheet's exact landmark layout.
- **Obstacle-safe & peace-scene staging**: place interacting figures on ONE clear side of a fire altar/hearth. Keep seated throne/balustrade royals free of sword/scabbard bleed (empty hands on rail/armrests). When captions specify night/moon/storm over a daylight place sheet, verify quadrant-anchored sky motifs are actually visible.

### 2. Identity Consistency (Sheets & Panels)

- **Sheet finals & fact cards win**: faces, ages, garments, marks, and props must match finalized sheets and `staged_sheet_facts` from `sheet_verdicts.json` (which override stale roster prompt text). Twins share one build with distinct faces/regalia; open twin prompts with an explicit positive count (`Exactly two twin brothers...`).
- **Ramayana canon locks**:
  - **Ravana**: single head, two arms (project canon).
  - **Exile dress (vanavasa)**: after leaving Ayodhya until coronation, Rama wears NO crown (`bare-headed with full dark hair in a jatabhara topknot`, bark/ascetic cloth). If an attached crowned sheet keeps forcing a crown, attach `"sheet": "RamaExile"` in the render plan instead of rerolling words alone. Never write bare-headed without positive hair wording (otherwise renders bald).
  - **One crown, one recipient**: crown handoffs show one crown in the giver's hands, none on the receiver's head.
  - **Anatomical parity**: no attribute bleed or extra limbs/heads; exactly one visibly rooted tail per vanara; paired ears/eyes/limbs/ornaments match both alike (zoom vanara ears under hair).
- **Sheet handedness pragmatism**: if a character sheet candidate is clean with zero defects except mirrored left/right handedness, PASS it and lock actual rendered handedness into `--facts-json` (syncing roster prompt wording) rather than burning a paid round fighting mirror bias.

### 3. Physical Support, Weapons & Safety

- **Modesty & sacred dignity (P0)**: zero nudity/obscenity on any character; zero female wardrobe glitches, overly revealing attire, suggestive poses, or objectifying crops on chest/cleavage/midriff/waist/hips/buttocks/lap.
- **Everything physical is supported (mandatory prop sweep)**: before any PASS, sweep every prop named in the prompt (bow, weapon, staff, vessel, mala, lamp, cloth, seat) and verify visible physical contact in the image (zoom dark waist/hip zones for floating vessels). Heavy weapons (mace/gada/axe) and long bows cannot balance upright on tips; when hands are joined/occupied, sling weapons across the back or lay flat on the ground.
- **Seated sages carry no staff**: a seated/meditating/yoga figure must show NO staff/danda at all (omit completely, never freestanding nearby).
- **Active stringed instruments**: `vina`/`tambura` being played requires BOTH hands visibly contacting neck/strings over a braced gourd body (FAIL one-hand hip hold + free gesturing hand).
- **Weapons, projectiles & firing lanes**: gifts/weapons never point at protagonists (gifts arrive hilt-first). Projectiles visibly join origin to target (or draw at cheek with gaze colinear to target; FAIL mid-air frozen arrows and cross-eyed aim). Keep bystanders/protagonists visibly clear of the shaft firing lane. No blood, wounds, corpse focus, or self-harm framing (Agni fire ordeal curls around Sita untouched).

### 4. Pre-Render Gates, Frame Finish & Text Consistency

- **Deterministic `$0` pre-scan**: `tools/pretrim.py` (face cap > 5) and `tools/studio_loop.py::prescan_prompt` / `prescan_sheet_prompt` (gore, face-negation, negated headgear/counts, upright weapons, `chin-mudra`, seated sage staff, absent-device contradictions, aerial terrace traps, sword-pommel/throne collision, solo wide bench, text-magnet props, inward-angle forehead marks, >1,600-char bloat) fail bad prompts at `$0` before spend. On a provider-side `content_policy_violation` after clean prescan, rewrite both prompt copies to clear the filter while preserving immutable on-slide text and retry once inside the round budget; stop only if it repeats.
- **Frame & finish**: panels/place sheets `16:9`, character sheets `2:3`; comic line art (no photorealism drift); zero on-image text or speech bubbles; artwork runs edge to edge. Run `tools/check_frame.py <candidate>` before viewing: crop clean inner mattes for free (`--crop-out`) without re-rendering (verify edge pillars visually before cropping false positives). Every panel attaches its place ref first, then all finalized cast refs.
- **On-screen text consistency**: read English and Hindi `on_slide_text` alongside the render. FAIL any actor/action/place/count contradiction or any drawn object the caption states is off/absent/elsewhere (e.g. phone switched off elsewhere). On-slide text is immutable: fix at image source layers only.

## Fix Layers (Close the Loop at the Source)

- **Wrong person present/absent**: update storyboard (`characters`/`location`) + render-plan `subjects` + Hindi mirror + both prompt copies (`comic_render_plan` and `comic_muse_prompts`).
- **Wrong character/place look**: edit roster `image_prompt` and regenerate the sheet; existing finals win until replaced.
- **Wrong pose/facing/prop/policy**: edit BOTH prompt copies (`comic_render_plan` + `comic_muse_prompts`), keeping R2/R3 prompts concise (`<= 1,400` chars).
- **Matte/border on clean inner art**: crop with `check_frame.py --crop-out`, save as next candidate, finalize (no re-render).
- **1-2 localized P0/P1 defects on an otherwise passing panel**: use 50%-off surgical `--edit-from` / `--edits-json` with an exact anatomical/geometric `--edit-note`:
  - Prefix anatomical limb removals or directional re-orientations with `GEMINI_IMAGE_THINKING_LEVEL=HIGH` (`MINIMAL` thinking often echoes the source pixels unchanged).
  - Before finalizing any surgical edit, visually verify **(a) exact limb/talon count** (erasing one misplaced limb can leave or add a stray 3rd limb), **(b) head-vs-legs directional alignment**, and **(c) facing toward the intended target** (if attacker and target crowd the same half of the frame, mirror/reposition the attacker to the open side facing toward the target rather than tweaking in place).
  - Whenever a hero is re-finalized, sync `studio_images/slide_NN_final.jpg` to `final_slides/slide_NN_final.jpg` if `final_slides/` exists.

## Closed Art Loop Rules (Max 3 Paid 50%-Off Batch Rounds)

Start only on an explicit art-loop/refine instruction. Full CLI batch recipes live in `docs/RUNBOOK.md` ("Chapter art loop").

1. **Always 50%-off Gemini Batch API** (`tools/gemini_image_batch.py submit ... --live --wait`): group ALL unfinalized targets per round into ONE batch job (never single live `--realtime` calls unless explicitly requested). Cap at **3 paid rounds** per target (R1 + at most 2 fix rounds).
2. **Entities once only**: look up `sheet_verdicts.json` (keyed by `flow_ref` with prompt + final sha256). Matching hashes = standing PASS, skip re-critique. Finalize new passing sheets with `--facts-json` so Stage F and panels lock to real sheet facts.
3. **Mandatory R2 pose-strategy switch**: if R1 fails on prop/scabbard collision, floating weapon during handoff, aerial scale mismatch, or crowd face bleed at the face cap, R2 MUST change physical staging (switch grip/zone, move onto an elevated close-foreground terrace over aerial plates, or drop background crowd/riders) instead of re-wording the same pose.
4. **R2/R3 discipline**: R2 may re-roll unchanged sources once for pure composition luck (state so explicitly); every other retry must cite its source-layer fix. Stop at PASS, 3 rounds, repeated same-layer failure, or repeated provider block.
5. **Post-PASS Hero Safety Gate (REQUIRED before `variation-video`)**: once all chapter slides are finalized (`slide_NN_final.jpg`), run:
   ```bash
   python3 tools/gemini_image_batch.py qa-heroes --mythology <myth> --chapter <id>
   python3 tools/gemini_image_batch.py qa-heroes --mythology <myth> --chapter <id> --live
   ```
   (Or pass `--verify-hero` to `tools/finalize.py` per slide.) Inspect any `flagged` hero here, repair via 50%-off `--edit-from` with an exact visual diagnosis, re-finalize, and confirm `0` hero flags before generating variations.
6. **Token hygiene**: never dump full JSONs in chat; critique from 768px thumbnails and zoom full-res only on prop-support/ear/defect zones; never re-view after PASS.
