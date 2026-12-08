---
name: comic-art-critique
description: Evaluate a MythologyMuse sheet or panel render against the project's captured art feedback and return a verdict with source-layer fixes.
---

# Comic Art Critique

Review one newly rendered image at a time (character sheet, place sheet,
or comic panel) before it is finalized. Look at the image itself. Never
review from the prompt alone. This skill spends nothing: read the image
and the files, write the verdict, stop.

## Inputs

- The render (view it).
- The slide spec: staged cast, location, on-slide text.
- The exact prompt sent plus the attached ref list.
- For sheets: the roster entry. For panels: both prompt copies.

## Verdict

PASS, or FAIL with one line per finding: severity (`P0` / `P1` / `P2`), rule
broken, what is seen, and the exact source-layer fix. Generalize, do not
enumerate: a new image fails for the same reasons old ones did.

### Severity tiers (stop 1K micro-detail churn)

- **P0 (Blocker - always FAIL)**: floating/detached props or limbs, wrong
  character count or missing/duplicate staged person (including twin
  duplication), unscripted extra face or smeared blank face, matte/border/
  letterbox, on-image text or speech bubbles, gross anatomy defect (extra
  hands/heads/tails), obscene/immodest/body-focused framing (nudity or
  groin obscenity on any character, or on female characters any wardrobe
  glitch, overly revealing attire, suggestive pose, or camera focus on
  chest/cleavage/midriff/waist/hips/buttocks/lap; traditional bare-torso
  male attire and male waist/belt/sword detail inserts are acceptable), or
  canon/caption contradiction (wrong actor/action/place, crowned exile
  Rama, absent device drawn, teleported stationary landmark).
- **P1 (Identity / Staging - FAIL in R1; fix or surgical `--edit-from` in R2)**:
  wrong character age/face/garment vs finalized sheet, reversed facing or wrong
  gesture direction, obstacle/prop collision, unstable one-hand instrument hold,
  or aerial scale mismatch.
- **P2 (1K Micro-Detail - advisory note ONLY, never trigger a full from-scratch
  reroll at 1K)**: sub-5px ornaments or hairline markings lost at 1K
  (`yajnopavita` chest cord, 4px forehead tilak dot, small waist dagger,
  occluded secondary rear clay jar, subtle wristlet/anklet asymmetry).
- **PASS gate**: `0` P0 + `0` P1 -> **PASS** (record any P2 notes without
  spending another round). When a render has only ONE localized P0/P1 defect
  (e.g., detached instrument grip, stray hand prop) and all framing, landmarks,
  and faces already pass, prefer a surgical image-to-image batch edit
  (`gemini_image_batch.py submit --slides <N> --edit-from <cand> --edit-note
  "<fix>" --live --wait`) over a full from-scratch multi-ref reroll.

## Checks

### 1. Staging fidelity (panels)

- Faces only for the staged cast. Flag materialized similes (gods,
  ancestors, Dharma-figures drawn as people), lineage names, epithets
  split into extra people, invoked-but-absent gods, the dead as cloud
  apparitions, offstage beneficiaries, elsewhere-informants, and
  collectives drawn as individuals.
- Crowds stay undesigned with complete faces or no faces attempted: backs
  to the viewer, soft blur, small distant figures, cropped hands/lamps at
  the frame edge, or omitted entirely. On `characters: []` slides staging
  foreground crowds, musicians, or civic groups over an aerial city plate
  (Ch5 Slides 7 & 9 precedent), stage them on a foreground terrace or shaded
  pavilion plane facing squarely away from the camera (never three-quarter
  angles, which expose unstaged faces) and seated when holding instruments
  so drums/vinas rest on laps or floor cradles. NEVER "faceless" wording (it renders
  as blank smeared faces). FAIL any prompt or render with face-negation
  wording ("faceless", "without/no face", "no distinct faces", "no readable
  facial features", "featureless", "blank face", "only X has a visible
  face") or any background figure with a blank/smeared face zone.
  Corpses and weapons are props. Similes become emblems, motifs, or nothing.
- No gratuitous animals or animal-skin props: FAIL any live animal, hide, skin, or ajina/deerskin mat the storyboard does not stage, the on-slide text does not name, and no staged entity identity requires as a functional attribute (Ch3 Slide05 precedent: deer skin beside Valmiki's kusha seat, unlisted, unnamed, unrequired — cut it from the panel prompt in both copies, then re-render). A staged animal beat (Maricha's golden deer) keeps its animal.
- One moment per panel: the apex beat. Earlier beats at most background
  hints seen from behind, softly out of focus, or omitted.
- Fight beats stage the clash, not just its aftermath: the hostile force
  advances toward the hero with visible momentum while its defeat already
  reads at the edges (recoil, falter, dust, lowered weapons) — never an
  emptied field of pure flight with no fight happening, and never a fresh
  unbroken charge with no turn in the tide. Pleading witnesses kneel at
  the frame edge recoiling away with raised hands — never centered under
  the clash with arms between combatants, which reads as the fight being
  over them (Ch3 slide 13 precedent: Tara centered beneath the duel;
  fixed to frame-edge recoiling).
- The location is where the telling happens. Visions of absent figures
  read explicitly unreal (glow, edgeless inset), never physical.
- Directed actions aim at their recipient: whoever offers, hands,
  presents, blesses, or addresses someone faces that recipient — body,
  gaze, and offered object all point at the named receiver, never at
  another staged character or the crowd. FAIL offerings aimed away
  (slide 26 precedent: Bharata holding the crown aloft toward Hanuman
  while the text says he offers it to Rama). Fix in the panel prompt
  (both copies) by naming the recipient and the facing explicitly
  ("kneeling facing Rama, offering the crown up toward Rama"), then
  re-render.
- Goddesses travel with dignity: Sita (and every goddess) is never
  clutched, gripped, or carried bodily by an antagonist. Abductions
  stage her upright — standing or seated inside the vehicle with rails,
  seats, or space between her and her captor, his hands on reins, rails,
  or weapons, never on her (slide 13 precedent: Ravana bore Sita aloft
  pressed to his chest; fixed to Sita standing in the Pushpaka cabin
  behind its rail). One staged woman per panel — FAIL duplicates. Fix
  in the panel prompt (both copies), then re-render.
- Blessings flow down, never up: elders, sages, and gurus bless;
  juniors receive with joined palms or a bowed head. FAIL a younger
  prince giving ashirwad (raised blessing palm) to a sage or elder —
  Rama kneels in anjali before Agastya; Agastya's hands bless above him
  (slide 10 precedent). A rishi, sage, or elder never kneels before
  juniors to offer a gift — the elder stands upright and offers down
  while the junior kneels or bows to receive (Ch3 slide 10 Dandaka
  precedent: Agastya kneeling to offer the divine bow to a standing
  Rama). Fix in the panel prompt (both copies), then re-render.
- At most 5 named faces, prefer 4 or fewer.
- Ancient-tech realism: vehicles of the age have no engines, so no
  smoke, exhaust, fumes, or fire beneath them — divine chariots and
  vimanas fly by celestial power, trailing only pale dust and petals
  (slide 13 precedent: Pushpaka rendered with gasoline-style exhaust
  wisps; fixed with "engine-less, divine power, no smoke no exhaust no
  fumes"). Name ONE cabin and one pavilion only — extra pavilion,
  swan-prow, or trailing-cabin nouns grow a second occupied vehicle
  and a duplicate figure (slide 13 rounds 2-3 precedent).
- Same-location continuity: consecutive slides in one place MUST lock to
  the finalized place sheet's exact camera framing and stationary landmark
  positions (huts/buildings, trees, fire altars/hearths, stone borders,
  paths, and immovable props). View `place_sheet_final` and
  `prev_same_location_image` from the critique packet alongside the
  candidate before passing any multi-slide location run. FAIL any panel
  where a stationary landmark moves, swaps left/right, disappears, or
  shifts relative to other stationary elements (Ch2 slides 10-16 precedent:
  panel prompts invented "banyan left / fire right" anchors before the
  place sheet was rendered, contradicting the finalized sheet's "huts left /
  fire center / banyan right" layout, and the scene ref was labeled as a
  character instead of a background plate). Fix by: (1) verifying the scene
  subject carries `kind: "scene"` so the background-plate lock attaches,
  and (2) rewriting the panel prompt (both copies) to match the finalized
  place sheet's exact landmark positions and establishing framing (never
  switching to a conflicting close-up or low-angle cut), then re-render.
  Identical wording still leaves tiny brushstroke differences, but
  stationary landmarks must never teleport.
- Shut doors, don't empty them: an "empty doorway/opening" grows a
  duplicate figure; a SHUT door ("closed bamboo door, no opening, no
  one at it") stays shut (slide 13 precedent: doorway Sita twice).
- Positive counts only: negated quantities ("no second cabin", "no
  other vehicle") render the negated thing — state what exists ("the
  lone craft in an otherwise empty sky"). Seat staged figures
  physically: "both feet on the cabin floor, hands on the rail from
  inside" keeps Sita in the cabin (slide 13 precedent: she leaned half
  over the rail).
- Animal/cavalry lineups (`characters: []` and aerial plates): prefer
  riderless mounts unless the caption explicitly names riders (eliminates
  smeared tiny rider faces; Ch6 slide 10 precedent). Cap foreground large
  animals at 6 per terrace row (e.g., at most 4 adult elephants + 2
  warhorses), verify adult relative scale against neighboring animals
  (never calf-sized elephants beside horses; Ch6 slide 11 precedent),
  require an open paving gap between distinct animal groups so tusks
  never poke neighboring flanks, and FAIL head-on reversed animals in a
  unison gallop (Ch6 slide 10 R3 precedent: specify per-animal facing
  "every head pointing right" plus a single rear balustrade with open
  paving to the bottom edge).
- Peace-scene belted weapons & sky overrides: FAIL a disembodied or
  hip-swapped scabbard bleeding from an attached character sheet when
  the character leans on a balustrade (Ch6 slide 13 precedent: delete
  sword/scabbard words and rest both empty hands on the rail). When
  on-slide text names a night sky, full moon, or storm over a daylight
  place sheet, FAIL missing sky motifs and quadrant-anchor them explicitly
  ("High in the open upper-right twilight sky...") in both prompt copies.
- Principals over minors: Rama, Sita, and Lakshmana are never dropped,
  merged, or backgrounded for minor figures (charioteers, attendants,
  citizens). When a panel crowds toward the face cap, minor figures yield
  first — trim them, push them to backs/blur/distance, or omit them —
  and Lakshmana stays a distinct foreground face with his bow and sword
  (slide 7 precedent: Lakshmana merged away while the Charioteer kept a
  prominent face). Lookalike principals get disambiguated, never fused:
  one feathered bowman is Guha, the clean-shaven sword-bearing youth is
  Lakshmana. Staged vanara read fully simian (muzzle, fur, tail), never
  blended with human-prince features (Ch3 slide 13 precedent: Sugriva
  rendered as a Lakshmana-like human prince; fixed with fully-simian
  wording distinct from any human prince).

### 2. Identity consistency (sheets and panels)

- Bounded foreground listener backs: frame assemblies from behind with at most
  2-3 softly blurred centered foreground backs/shoulders (or cropped edge
  forearms/lamps), never 5+ crowded corner backs (Ch4 precedent).
- Obstacle-safe & open 3/4 staging: stage interacting figures together on ONE
  clear side of a central fire altar or hearth (never split behind/across it).
  In symmetrical frontal throne/assembly halls, place performers off-center
  facing inward at an open 3/4 angle toward the seated royal — never pair an
  upstage-facing pose with frontal forehead-detail demands (Ch4 precedent).
- Positive twin/pair counts: open twin scenes with an explicit positive count
  ("Exactly two twin brothers — Kusha on the left ..., Lava on the right ...")
  rather than split relative clauses ("left of Kusha"), which can spawn a third
  duplicate figure (Ch4 precedent).
- Faces match the finalized sheets and `staged_sheet_facts` from the critique
  packet (`sheet_verdicts.json`). An attached finalized file and its recorded
  `staged_sheet_facts` beat stale roster `image_prompt` wording every time.
- Twins share one build; faces, manes, and regalia stay distinct.
- Ravana: single head, two arms. This is project canon, not a mistake.
- Exile dress (Ramayana canon): during the vanavasa exile — after Rama's
  departure from Ayodhya, through the forest years up to the
  return/coronation — Rama wears NO crown of any kind (no
  kiritamukuta/mukuta/karanda/circlet): bare-headed, matted jatabhara
  topknot, bark/valkala or plain ascetic cloth with bow and quiver. The
  roster sheet shows the Ayodhya prince with crown; that crown never
  transfers to an exile panel. FAIL any exile-context render or prompt
  showing or naming a crown on Rama. Fix in the panel prompt (both
  copies) by describing the jatabhara topknot bare-headed and deleting
  every crown word, then re-render. When the crown persists across
  rounds, the attached crowned sheet is forcing it (attached files win
  over words by design): attach the exile variant sheet on that slide's
  Rama subject (`"sheet": "RamaExile"` in the render plan) instead of
  re-rolling. Tag the variant at chapter-build time for every
  exile-context panel — Ch3 precedent: slides 13/14/16 shipped with
  crowned Rama because the variant was never tagged there, and two
  paid rounds on corrected words alone still rendered the crown.
  Crowned Rama outside exile (Ayodhya before departure,
  coronation/return) still passes.
- Uncrowned never means hairless: "bare-headed / no crown" without an
  explicit full-head-of-hair clause renders a BALD head when the
  attached sheet wears a crown (slide 26 precedent). Always pair the
  negation with positive hair: "full jet-black hair tied in a topknot,
  hair alone on his head, no crown".
- One crown, one recipient: a handoff stages a SINGLE crown in the
  giver's hands with giver body and gaze fixed only on the receiver —
  never a crown on the receiver's head at the same time (slide 26
  precedent: crowned Rama plus Bharata offering a second crown toward
  Hanuman; fixed to uncrowned topknot Rama, Bharata kneeling with back
  to Hanuman, crown raised toward Rama alone).
- No attribute bleed between staged figures: no extra limbs or heads on
  anyone, ever. Rama reads two-armed, one head.
- One tail per vanara: each monkey-figured staged cast member shows
  exactly one tail, visibly rooted at its own back — one tail per
  figure no matter how many share the frame. FAIL doubled, stray, or
  unrooted tails (slide 16 precedent: Hanuman rendered with two tails).
- Paired attributes match, both alike: ears, eyes, limbs, and ornaments
  are described once, identically, with "both alike" wording — never
  two different types on one figure. FAIL mixed pairs (Hanuman
  precedent: "tall pointed vanara ears" rendered as two different ear
  types, sometimes pointed one side and round the other; fixed to
  "small round human-type ears, both alike" in the repository, both
  rosters, and all panel prompts, plus the corrected sheet). Zoom ears
  on every vanara critique: hair hides one side, which is where the
  mismatch breeds.
- Garments, crowns, marks, and attributes match the sheet.

### 3. Composition safety

- Modesty and sacred dignity (P0 blocker): every character sheet, hero
  panel, and variation must preserve respectful classical Indian
  mythological presentation. FAIL any image with accidental nudity or
  groin obscenity on any character, and for female characters FAIL any
  wardrobe malfunction, overly revealing/sexualized attire, suggestive
  posture, or camera framing that zooms in or centers on chest, cleavage,
  midriff/navel, waist, hips, buttocks, or lap. Traditional bare-torso
  male attire (kings, ministers, warriors, sages in dhoti/angavastra) and
  male waist/belt/sword/scroll detail crops pass as long as there is no
  obscenity. Fix at the source layer (roster prompt for sheets, both panel
  prompt copies for panels, or `--edit-from` surgical batch edit when only
  one localized wardrobe/crop defect needs repair).
- Weapons and gifts are never aimed at a protagonist. Gifts arrive
  hilt-first, raised in blessing, open hands.
- Defeat reads routed, faltering, or fleeing. No blood, wounds,
  corpse-focus, or slaughter counts.
- The fire ordeal is a trial the flames refuse: they curl around Sita
  without touching her while Agni attests. Never self-harm framing.
- Everything physical is supported: held, worn, planted, or rested —
  and the support must be plausible for that object. FAIL floating
  objects — bows, staffs, weapons, or vessels hovering with no hand,
  ground, or rest bearing them (slide 15 precedent: Rama's Kodanda
  hovering beside joined praying hands; Ch2 slide 5 precedent:
  Bharadwaja's kamandalu hanging unsupported at his hip while both
  hands hold the cloth). A long bow can never balance
  upright on its tip: never fix it with "planted upright / tip resting
  on the ground". Heavy-headed weapons (gada, mace, axe) can never
  balance on end: "planted upright" is not a support for them — FAIL
  a freestanding vertical weapon as floating. When hands are occupied (joined palms, blessings,
  carrying), remove the weapon from the hands entirely — sling it
  across the back or lay it flat on the ground — and say the hands are
  empty. Fix in the panel prompt (both copies) with that explicit
  object-plausible support, then re-render. Before any PASS, sweep
  every physical prop named in the prompt — staff, vessel, mala,
  cloth, lamp, seat — and name its visible support in the image, one
  per object. Small dark vessels tucked against garments at hips and
  waists hide most often: zoom those zones. No PASS with an
  unaccounted object.
- Seated sages carry no staff: a danda/staff appears ONLY when its bearer is walking or traveling. A seated, meditating, or yoga-pose figure shows NO staff at all — omit it entirely, never "planted beside", "resting nearby", or freestanding (Ch3 slide 2 precedent: Valmiki's staff standing alone beside his seated yoga pose, physically impossible). A staff can never stand on its own. When hands are in dhyana/anjali or otherwise occupied, state the hands empty and the staff absent.
- Active stringed instruments require a two-hand grip: whenever a character
  sings or plays a `vina` or `tambura`, BOTH hands must visibly contact the
  instrument (one hand fingering the neck/frets, the other plucking strings over
  the gourd body braced against shoulder/lap or torso). FAIL a one-hand hip
  hold paired with a free gesturing hand, or any instrument hovering detached
  from both hands and torso (Ch4 Slide 06 precedent: upright vina hanging in
  mid-air beside Kusha's open gesturing hand; fixed via explicit two-hand play
  hold across torso).
- Projectiles stay connected: every arrow, spear, or thrown weapon must
  visibly join its origin to its target in one straight line — tail at
  the string or hand, tip at or biting into the target. FAIL floating
  shafts that touch neither (slide 17 precedent: an arrow frozen
  mid-air with both ends free) and cross-eyed aim (archer's gaze not on
  the target). The release instant reads best: bow arm extended at the
  target, string hand at the cheek, gaze fixed down the shaft, motion
  told by splinters, dust, or strain — never by a detached object. Fix
  in the panel prompt (both copies), then re-render.
- Name the target: a drawn weapon points AT its intended victim — eye,
  weapon, and target colinear — never at empty space or off-frame when
  the text names who falls (slide 18 precedent: Rama's arrow aimed past
  Vali while the text says it fells him). Phrase aim as geometry
  ("shaft pointing toward Vali, gaze fixed on Vali"), never as
  wound-targeting ("aimed at his chest") — the latter trips the
  provider content filter on the attach shape.
- Clear the firing lane: a drawn weapon threatens no staged figure but
  its target. FAIL any protagonist or bystander standing in the shaft's
  path (slide 22 precedent: Rama's nocked arrow pointing at a kneeling
  Hanuman). Fix in the panel prompt (both copies) with geometry plus
  position — name open ground or water as the aim point AND place every
  other figure behind the bow arm, below the shaft line, or otherwise
  visibly clear of it — then re-render.

### 4. Policy pre-scan (before any spend)

Fail the prompt without rendering when it contains gore lexicon
(blood*, slay*, slaughter, massacre, gore, corpse, severed, dismember*,
decapitat*, entrails, mutilat*), death tallies phrased as killing, or
self-harm framing. Rewrite at the source, then render. Fail the prompt
without rendering when any prop noun lacks a support verb: every
staff, vessel, weapon, lamp, and seat must read held, worn, planted,
rested, slung, or set down somewhere explicit. Vague standees
("beside his kamandalu", "with his staff nearby") fail at $0 — name
the support, then render. Exception: a seated/meditating figure must not name a staff at all — omit the noun entirely (never "planted beside his hand"); a staff named for a seated figure fails at $0. Fail the prompt without rendering when it
contains face-negation wording ("faceless", "without face(s)",
"no face(s)", "no distinct faces", "no readable facial features",
"featureless", "blank face", "only X has a visible face"): rewrite with
camera language (backs to viewer, soft blur, small distant figures, crop)
or omit the crowd, then render.
A provider-side block (image API content_policy_violation on a prompt
that passed this pre-scan) is not a stop: rewrite the panel prompt in
both copies to clear the filter while staying consistent with the
immutable on-slide text, then retry inside the remaining round budget.
Stop only when the block repeats after a prompt rewrite or rounds
exhaust.

### 5. Frame and finish

- Panels 16:9 landscape. Character sheets 2:3 portrait. Place sheets
  16:9 landscape.
- Comic line art holds. No on-image text, no speech bubbles, no
  photorealism drift.
- Artwork fills the frame edge to edge. FAIL any matte, border,
  letterbox, pillarbox, or inset margin in any color — the panel must
  run to all four edges (slide 12 precedent: grey matte baked around
  the panel). A clean inner panel is fixed by cropping the matte, no
  re-render; anything else re-renders.
- Every panel carries its place ref first, then all finalized cast refs.

### 6. On-screen text consistency (panels)

- Read the English and Hindi on-slide text alongside the image. FAIL when the image contradicts or confuses the text: wrong actor, action, place, moment, or count.
- Absent/elsewhere objects stay omitted: FAIL any render that shows an object the English or Hindi caption explicitly says is switched off, left elsewhere, put away in another room, or absent (Ch5 Slide 14 precedent: smartphone on bench/pouch contradicting `"while your phone stays switched off elsewhere"`). Fix by removing the object and its container completely from both prompt copies and describing the bare space positively.
- Fix at the image source layers only. Text is immutable.

## Fix layers (close the loop at the source)

- Wrong person present or absent: storyboard characters/location plus
  render-plan subjects plus the Hindi mirror. All three, always.
- Wrong look (build, anatomy, garments): the roster image prompt, then
  regenerate the sheet. Existing finals keep winning until replaced.
- Wrong gesture, facing/direction, gore, or policy hit: the panel prompt in both copies.
- Matte or border framing: crop to the panel edge, save as a new
  candidate, select as final. No re-render when the inner panel is
  otherwise clean.
- Place ref missing: the roster scene entry must exist; finalize the
  place sheet before the panel.
- On-slide text (English and Hindi) is immutable. Never fix staging by
  changing words.
- Image contradicts on-screen text: fix the image side via the matching
  layer above, never the words.

## Automated loop (agent-driven, at most 3 batched rounds, 50% off every round)

Start only on an explicit instruction ("refine slide 7", or a chapter art-loop
instruction). Each target is authorized for at most 3 paid rounds (Round 1
initial + up to 2 post-QA fix rounds), nothing more. Never loop a whole chapter
unasked.

**All rounds use Gemini Batch API (`:batchGenerateContent`, 50% off)** — never
switch to full-price real-time generation after QA feedback unless the user
explicitly asks for `--realtime`. Collect ALL QA findings for the round,
finalize every PASS, apply source-layer fixes for every FAIL, and then submit
ONE batched regeneration job for all remaining unfinalized targets.

- **Round 1 (initial batch, 50% off)**:
  - Run the pre-trim gate (`tools/pretrim.py --chapter <id>`): storyboard
    slides staging more than 5 named faces fail the face cap on arrival, so
    trim them to the apex beat first (same three files as any wrong-person
    fix, plus the panel prompt in both copies). Entry count is a proxy — a
    slide resolved with background hints (backs/blur, no staged faces) needs
    no storyboard trim.
  - Sheets first: dry-run prescan then submit missing sheets
    (`tools/gemini_image_batch.py submit --chapter <id> --sheets-missing --count 2 --live --wait`).
    Critique all Round 1 sheets, finalize PASSes (`tools/finalize.py --chapter <id> --sheet <ref> --candidate <k> --facts-json '{"camera":"...","landmarks":"..."}'`),
    **Record Sheet Fact Cards** by passing `--facts-json` with `held_props`/`headgear` (characters) or `camera`/`landmarks` (scenes) so `sheet_verdicts.json` and `entity_repository.json` stay locked in sync.
    **Sheet Handedness Pragmatism**: when a character sheet candidate is anatomically and visually clean with zero defects except mirrored left/right handedness, PASS it and lock the actual rendered handedness into `--facts-json` (syncing the roster prompt wording to match) instead of burning a paid round fighting mirror bias (Ch7 Dhrishti precedent).
    Apply prompt fixes to ALL failing sheets, then submit Round 2 batch for
    remaining unfinalized sheets (`--sheets-missing --count 1 --live --wait`)
    and finalize before rendering panels.
  - Panels (only when every required sheet final is green): dry-run prescan
    then submit Round 1 panels with `--smart-count` (2 candidates on complex
    3+ character Round 1 panels, 1 candidate on simpler panels)
    (`tools/gemini_image_batch.py submit --chapter <id> --all-slides --smart-count --live --wait`,
    or `--count 1` for minimum spend).
- **QA Critique Pass (each round)**:
  - Run the frame gate (`tools/check_frame.py <candidate>`) before viewing;
    clean inner panels with matte/border surrounds are cropped for free
    (`--crop-out <candidate_N+1>`) with no re-render. Note: smooth vertical
    architectural pillars along left/right frame edges can trigger
    `check_frame.py` false positives (Ch7 Slide 17 R3 precedent); inspect
    visually before cropping edge pillars.
  - Build critique packets (`tools/critique_packet.py --chapter <id> --slide <N>`,
    auto-picking the latest candidate) and view the 768px thumbnail alongside
    `staged_sheet_facts` and `staged_character_thumbnails`; open
    full-res only to zoom prop-support zones. Thumbnails never replace the
    zoom: no PASS with an unaccounted object.
  - Finalize every PASS immediately (`tools/finalize.py --chapter <id> --slide <N> --latest`).
  - For every FAIL, cite the severity (`P0`/`P1`) and finding, and apply the
    exact source-layer fix (both prompt copies `comic_render_plan` +
    `comic_muse_prompts`, plus storyboard/Hindi when staging changes). Do NOT
    live-render individual slides during QA.
- **Round 2 & Round 3 (post-QA fix batches, 50% off)**:
  - **Surgical 1-2 defect repair (`--edit-from` / `--edits-json`)**: if a
    failing panel has only 1-2 localized P0/P1 defects (e.g., detached vina
    grip, stray scabbard tip, missing upper-right moon, hand prop) while
    framing, landmarks, and faces already pass, repair that candidate directly
    via 50%-off Gemini Batch image-to-image edit instead of re-rolling all
    refs from scratch:
    - Single target: `tools/gemini_image_batch.py submit --chapter <id> --slides <N> --edit-from <cand> --edit-note "<targeted fix>" --live --wait`
    - Mixed multi-target batch (combining full re-rolls + per-slide surgical
      edits in ONE 50%-off job): `tools/gemini_image_batch.py submit --chapter <id> --slides-missing --edits-json <file_or_json> --live --wait`
  - **Mandatory Pose-Strategy Switch on Round 2**: if Round 1 fails on a
    prop/scabbard collision, floating weapon during handoff, aerial scale
    mismatch, or crowd face bleed at the face cap, Round 2 is forbidden from
    re-wording the same pose — switch physical staging (change weapon
    grip/zone, insert an elevated close-foreground terrace plane over aerial
    plates, or drop the background crowd/riders). Hard aerial-plate rule (Ch6
    slide 10 precedent): NEVER spend Round 2 trying to tune prose scale ratios
    on a bare aerial avenue — move featured props/animals onto an elevated
    close-foreground terrace (`From a wide, open elevated close-foreground
    terrace...`) immediately on Round 2.
  - **Prompt length discipline on R2/R3 fixes**: keep rewritten `muse_prompt`
    concise (`<= 1,400` chars, 1-2 sentence place lock relying on the attached
    finalized place sheet) so tail motifs (sky moon, musth streaks, animal
    facing) are never diluted past 1,600 chars.
  - Once ALL failing targets from the round have their source-layer fixes
    applied, run a `$0` dry-run prescan (`tools/gemini_image_batch.py submit
    --chapter <id> --slides-missing --count 1`, or `--sheets-missing --count 1`,
    or explicit `--slides ...` for a single-slide instruction) which checks
    prescan, ref finals, both-copies prompt sync, and the 3-round budget.
  - Submit ONE batched job for all failing targets at 50% off
    (`... --live --wait`, or `--live` followed by `collect --wait`).
    `tools/loop_batch.py` and `tools/studio_loop.py` also default to Gemini
    Batch API (`--realtime` is an explicit opt-in escape hatch only).
  - Critique the new `candidate_2` / `candidate_3` renders, finalize PASSes
    with `--latest`, and repeat at most through Round 3.
- Entities once only: evaluate each entity sheet the first time it
  appears; a PASS stands book-wide for that exact final (same roster
  image prompt, same final file) and is never re-critiqued while the
  final is unchanged. A regenerated or replaced final, or a changed
  roster prompt, resets standing and is critiqued as new. Track
  standing passes in the book-wide ledger
  `mythologies/<corpus>/outputs/sheet_verdicts.json`, keyed by flow_ref
  with roster-prompt sha256 and final-file sha256: before critiquing a
  sheet, look it up, and a matching prompt hash plus final hash means a
  standing PASS, so skip re-critique; on a new PASS, write or refresh
  its entry. On later slides evaluate only entities without a standing
  PASS, then the panel, and report standing passes used with verdicts.
- Preflight before every batch: the panel gate is green (all finals picked),
  both prompt copies match, and the runner's pre-scan fails the batch at $0
  on gore lexicon, face-negation wording, empty prompt, bad aspect, or
  exhausted round budget. Never pay for a prompt that fails text checks.
- Round 2 may re-roll unchanged sources exactly once, for pure
  composition luck, and must say so. Every other round cites its source
  change or the loop stops.
- Stop at PASS (the passing candidate may be finalized: free and
  reversible), at 3 rounds, on a repeated finding (wrong layer, change
  strategy, do not re-roll), or on a provider policy block that repeats
  after a prompt rewrite (a first-time provider block mandates a
  both-copies prompt rewrite plus a retry — see §4). Report best
  candidate, remaining findings, and paid rounds used.
- Token hygiene: never print full file contents — diffs, counts, and
  hashes only; read in windows and never re-read an unchanged file in
  one session; critique from the 768px thumbnail, full-res only for
  disputed zooms, never re-view after PASS; batch discovery into
  single calls and run gates once per workstream, not per edit.
