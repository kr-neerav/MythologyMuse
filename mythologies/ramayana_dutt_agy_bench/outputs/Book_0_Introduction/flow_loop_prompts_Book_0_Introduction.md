# Google Flow Seamless Loop Prompts: `Book_0_Introduction` (Chapter 0: Introduction)

## Recommended Google Flow Settings (Apply to All 11 Slides)

- **Mode:** `Video -> Frames to Video` (First Frame + Last Frame)
- **Start Frame AND End Frame:** Upload the **exact same** `studio_images/slide_XX_final.jpg` image into **both** `+ Add start frame` and `+ Add end frame`.
- **Duration:** **8 seconds** (maximum single-pass duration in Google Flow / Veo).
  - Why 8s: Narration slides hold **27.3s-40.2s** (3.5-5 loops at 8s) and discussion slides hold **66.3s-75.4s** (8-9.5 loops at 8s). Using 8s halves the number of loop seams vs 4s while giving slow ambient physics (diyas, water ripples, mist, breeze) room to breathe.
  - Why not Flow `Extend`: Extending breaks the return-to-Frame-0 lock, so clips would jump hard when looped for English vs Hindi audio.
- **Aspect Ratio:** `16:9` widescreen (matches the rendered `1376x768` / `1346x741` slides).
- **Audio:** Mute or ignore Flow-generated audio during video assembly (our Gemini TTS WAVs + music bed replace it).
- **Suggested Output Naming:** Save downloaded MP4s to `studio_videos/slide_01.mp4` through `studio_videos/slide_11.mp4` inside `mythologies/ramayana_dutt_agy_bench/outputs/Book_0_Introduction/`.

## Motion Rules Used Across These Prompts

1. **Tripod lock-off camera on every slide:** No camera pans or zooms inside Flow, so the loop return to Frame 0 stays invisible (and ffmpeg can optionally add subtle framing or clean cross-dissolves later).
2. **Anchored to actual rendered pixels:** Every prompt was written directly from inspecting `slide_01_final.jpg`..`slide_11_final.jpg` (correct hand sides, exact props, real diya positions, no hallucinated objects).
3. **Zero text-warping risk:** None of Chapter 0's 11 slides contain embedded text.
4. **Tiered motion intensity:**
   - **Slides 1-8 (Narration, 27-40s, ~4-5 loops):** Living-illustration ambience plus subtle, calm human life (natural breathing, soft blinks, tiny returnable pen-tip trace or breeze in hair/scarf).
   - **Slides 9-11 (Discussion / Insight, 66-75s, ~8-9.5 loops):** Ultra-calm meditative cinemagraph pacing (90% water ripples, diya flicker, sunrise mist; zero big gestures that would feel repetitive over 75 seconds).
5. **Silent lip-sync guardrail:** Mouths stay closed or softly smiling so motion never clashes with English or Hindi voiceover.

---

## Slide-by-Slide Overview

| Slide | Title | Kind | Image | EN / HI Hold | Flow Length | Loops (EN / HI) | Motion Tier |
|---|---|---|---|---|---|---|---|
| 01 | A Living Mirror | Narration | `studio_images/slide_01_final.jpg` | 28.5s / 32.4s | 8s | 3.6x / 4.0x | Ambient + gentle presence |
| 02 | Seven Books of Dharma | Narration | `studio_images/slide_02_final.jpg` | 38.2s / 40.2s | 8s | 4.8x / 5.0x | Ambient + subtle pen trace |
| 03 | True to the Source | Narration | `studio_images/slide_03_final.jpg` | 33.4s / 35.4s | 8s | 4.2x / 4.4x | Ambient + warm dust beam |
| 04 | Story First, Then Reflection | Narration | `studio_images/slide_04_final.jpg` | 31.8s / 34.8s | 8s | 4.0x / 4.3x | Ambient + twilight town breeze |
| 05 | Made for Every Generation | Narration | `studio_images/slide_05_final.jpg` | 27.3s / 31.2s | 8s | 3.4x / 3.9x | Multi-diya glow + starry sky |
| 06 | Valmiki's Opening Map | Narration | `studio_images/slide_06_final.jpg` | 31.7s / 33.4s | 8s | 4.0x / 4.2x | Morning mist + subtle map trace |
| 07 | Real Lenses for Daily Life | Narration | `studio_images/slide_07_final.jpg` | 32.2s / 34.9s | 8s | 4.0x / 4.4x | Teacup steam + dappled lattice sun |
| 08 | Across the Threshold to Chapter 1 | Narration | `studio_images/slide_08_final.jpg` | 28.3s / 31.3s | 8s | 3.5x / 3.9x | Shimmering river + dawn mist |
| 09 | Why Pause to Reflect? | Discussion | `studio_images/slide_09_final.jpg` | 66.3s / 68.4s | 8s | 8.3x / 8.6x | Meditative cinemagraph (lotus pond) |
| 10 | Mirror, Not a Pedestal | Discussion | `studio_images/slide_10_final.jpg` | 68.7s / 75.4s | 8s | 8.6x / 9.4x | Meditative cinemagraph (water vessel) |
| 11 | See the Whole Map First | Discussion | `studio_images/slide_11_final.jpg` | 74.6s / 74.8s | 8s | 9.3x / 9.4x | Meditative cinemagraph (sunrise valley) |

---

## Slide 01 - A Living Mirror
- **Image (Start & End Frame):** `studio_images/slide_01_final.jpg`
- **Save Output As:** `studio_videos/slide_01.mp4`
- **Duration:** `8s` (EN 28.5s / HI 32.4s -> ~3.6-4.0 loops)
- **Narration Mood:** `<enthusiastic>` Warm welcome, framing the Ramayana as a living mirror.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Inside the dusk veranda study, the lit brass oil diya flame on the arched window sill flickers softly, casting gentle pulsing amber highlights across the wooden desk and creating faint golden shimmers across the still water surface inside the shallow brass bowl on the right. Outside the arched window, the hanging banyan vines and green tree leaves sway smoothly in a calm evening breeze against the amber twilight sky. Kavya remains seated holding her open lotus-embossed book steadily with both hands, breathing naturally with soft eye blinks, a warm subtle smile, and faint movement in the tips of her dark wavy hair and saffron-gold scarf. Mouth stays calmly closed with no talking lip-sync, crisp ink linework and painted textures fully preserved, smooth cyclic return to the exact starting state.
```

---

## Slide 02 - Seven Books of Dharma
- **Image (Start & End Frame):** `studio_images/slide_02_final.jpg`
- **Save Output As:** `studio_videos/slide_02.mp4`
- **Duration:** `8s` (EN 38.2s / HI 40.2s -> ~4.8-5.0 loops)
- **Narration Mood:** `<narrative>` Grand overview of the seven Kandas and human crossroads.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Across the carved twilight study desk, the lit brass oil diya on the stone coaster at far right flickers gently, bathing the wooden table edge and unrolled parchment map in soft breathing amber warmth. Through the arched window behind Kavya, small early stars softly twinkle in the indigo dusk sky while the dark green forest treetops sway lightly in the evening air. Looking thoughtfully down at the weighted map with her left hand steadying its upper edge, Kavya guides her brass pen tip in a very slow, tiny, graceful trace beside the central gold lotus medallion before gliding seamlessly back to its exact resting spot, accompanied by calm breathing, soft natural blinks, and a whisper of breeze brushing her dark hair. Mouth closed and serene with no talking lip-sync, clean ink linework preserved, continuous cyclic motion returning cleanly to the exact starting frame.
```

---

## Slide 03 - True to the Source
- **Image (Start & End Frame):** `studio_images/slide_03_final.jpg`
- **Save Output As:** `studio_videos/slide_03.mp4`
- **Duration:** `8s` (EN 33.4s / HI 35.4s -> ~4.2-4.4 loops)
- **Narration Mood:** `<formal>` Sincere pledge of fidelity to Valmiki and Manmatha Nath Dutt's prose translation.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. On the left side of the carved wooden desk, the lit brass oil diya flame dances softly, sending warm amber light ripples across the sandstone pillar, the open cream notebook, and the thick gold-embossed antique book cradled steadily in Kavya's upturned hands. Faint golden dust motes drift slowly through the diagonal dusk sunbeam entering from the double arched windows on the right, where distant tree leaves stir lightly in the warm twilight air. Kavya holds the heavy volume calmly without turning or lifting it, meeting the viewer with composed sincerity, gentle natural breathing, soft blinks, and subtle micro-sway in her silver jhumka earrings and dark hair ends. Mouth remains closed and serene with no talking lip-sync, crisp 2D comic linework and proportions locked, smooth cyclic return to the exact starting frame.
```

---

## Slide 04 - Story First, Then Reflection
- **Image (Start & End Frame):** `studio_images/slide_04_final.jpg`
- **Save Output As:** `studio_videos/slide_04.mp4`
- **Duration:** `8s` (EN 31.8s / HI 34.8s -> ~4.0-4.3 loops)
- **Narration Mood:** `<clear>` Explaining the two-part structure: vivid story first, grounded reflection second.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. On the right corner of the wooden desk, the lit brass oil diya flickers steadily, casting warm dancing amber light across the wood grain, the open lined notebook under Kavya's left hand, and the open gilded storybook under her right hand. Directly behind her through the wide carved veranda arch, an indigo evening breeze softly rustles the dark tree canopies along the balustrade while the warm yellow lights inside the modern town rooftop windows glow steadily against the twilight sky. Kavya faces forward with calm warmth, breathing naturally with gentle eye blinks, a tiny composed poise shift of her right hand resting the brass pen tip on the gilded page and settling back, and light evening air touching her hair and saffron scarf. Mouth closed in a serene smile with no talking lip-sync, clean ink linework preserved, seamless cyclic return to the exact starting frame.
```

---

## Slide 05 - Made for Every Generation
- **Image (Start & End Frame):** `studio_images/slide_05_final.jpg`
- **Save Output As:** `studio_videos/slide_05.mp4`
- **Duration:** `8s` (EN 27.3s / HI 31.2s -> ~3.4-3.9 loops)
- **Narration Mood:** `<happy>` Warm multi-generational invitation into the bilingual courtyard circle.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Under the deep indigo starry night sky, all six clay diyas lined along the sandstone parapet and both brass diyas on the low wooden chowki flicker softly in organic, unsynchronized rhythms, sending warm golden candlelight ripples across the courtyard flagstones, woven rugs, bolsters, and open notebooks. Above the silhouetted palace domes, scattered stars subtly twinkle in the clear night sky. Standing on the sandstone veranda step with her notebook held in her right arm, Kavya breathes warmly with soft blinks as a gentle night breeze lightly ripples the hanging fabric of her saffron-gold scarf and loose strands of hair, while her extended left hand makes a very subtle, graceful welcoming breath-rise and settles smoothly back to its exact starting pose. Mouth closed in a warm smile with no talking lip-sync, crisp ink linework preserved, seamless cyclic return to the exact starting frame.
```

---

## Slide 06 - Valmiki's Opening Map
- **Image (Start & End Frame):** `studio_images/slide_06_final.jpg`
- **Save Output As:** `studio_videos/slide_06.mp4`
- **Duration:** `8s` (EN 31.7s / HI 33.4s -> ~4.0-4.2 loops)
- **Narration Mood:** `<narrative>` Explaining Valmiki's fast-paced opening overview in Bala Kanda.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Across the sunlit sandstone veranda, warm morning light shimmers gently while fine golden dust motes float lazily above the carved teakwood table. Beyond the stone parapet, lush green treetops across the sunlit hills sway softly in a morning breeze and faint translucent mist drifts slowly past the distant sandstone temple spires. On the far left edge of the table, the lit brass diya flame trembles lightly in the morning air. Standing at the right end of the table with her left hand resting on her closed notebook, Kavya breathes calmly, blinks naturally, her dark hair and saffron scarf sway lightly in the breeze, and her right hand glides the brass pen tip subtly along the bend of the golden map trail before returning cleanly to its exact starting spot. Mouth closed and attentive with no talking lip-sync, crisp 2D comic linework preserved, seamless cyclic return to the exact starting frame.
```

---

## Slide 07 - Real Lenses for Daily Life
- **Image (Start & End Frame):** `studio_images/slide_07_final.jpg`
- **Save Output As:** `studio_videos/slide_07.mp4`
- **Duration:** `8s` (EN 32.2s / HI 34.9s -> ~4.0-4.4 loops)
- **Narration Mood:** `<narrative>` Grounding Rama, Bharata, Sita, and Hanuman's virtues as practical weekly habits.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. On the left side of the rosewood desk, faint delicate wisps of warm steam curl slowly upward from the terracotta teacup and dissolve gently in the late-afternoon light. On the far right desk corner, the tall lit brass oil lamp flickers steadily, casting warm subtle highlights across the four carved brass emblem tiles arranged along the front edge. Outside the arched wooden lattice window and upper right corner, leafy green branches sway softly in the golden afternoon breeze, gently dappling the sunlit diamond-lattice shadows on the sandstone wall as fine dust motes drift through the sunbeam. Kavya gazes serenely toward the warm window light with calm natural breathing, soft blinks, faint breeze stirring her hair and scarf, and her hands resting steadily on her brass pen and the third brass tile. Mouth closed and relaxed with no talking lip-sync, crisp ink linework preserved, seamless cyclic return to the exact starting frame.
```

---

## Slide 08 - Across the Threshold to Chapter 1
- **Image (Start & End Frame):** `studio_images/slide_08_final.jpg`
- **Save Output As:** `studio_videos/slide_08.mp4`
- **Duration:** `8s` (EN 28.3s / HI 31.3s -> ~3.5-3.9 loops)
- **Narration Mood:** `<enthusiastic>` Teasing Valmiki's question to Narada and stepping into Chapter 1.

```text
Static tripod lock-off camera, seamless 8-second looping animation starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Beyond the open brass-studded teak doors, radiant sunrise light shimmers continuously in liquid golden ripples across the river water on the left, thin wisps of morning mist drift lazily beneath the giant banyan tree and thatched riverside hermitage on the right, and hanging banyan vines, leaves, and pathside grass sway smoothly in the dawn breeze. In the foreground, both lit brass oil diyas resting on the left and right sandstone plinths flicker softly, casting warm pulsing glow over the carved lotus stonework. Standing centered on the sunlit threshold with her right hand steady on the open door and her notebook cradled in her left arm, Kavya breathes naturally with warm gentle blinks as the dawn breeze lightly flutters her dark wavy hair and saffron-gold scarf. Mouth closed in a welcoming smile with no talking lip-sync, clean ink linework preserved, seamless cyclic return to the exact starting frame.
```

---

## Slide 09 - Why Pause to Reflect? *(Discussion - Ultra-Calm Loop)*
- **Image (Start & End Frame):** `studio_images/slide_09_final.jpg`
- **Save Output As:** `studio_videos/slide_09.mp4`
- **Duration:** `8s` (EN 66.3s / HI 68.4s -> ~8.3-8.6 loops)
- **Discussion Mood:** `<clear>` Meditative stillness for shravana + manana reflection (zero repetitive big gestures).

```text
Static tripod lock-off camera, ultra-calm meditative seamless 8-second looping cinemagraph starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Behind the carved sandstone pillars on the left, gentle indigo water ripples shimmer continuously across the tranquil twilight pond beneath the domed courtyard pavilion while pink lotus blossoms and green lily pads bob almost imperceptibly. On the low carved wooden table, the lit brass oil diya flame dances slowly and steadily, bathing the open cream journal pages, stacked antique books, and sandstone floor tiles in soft pulsing amber glow. Seated quietly on the cushioned bench, Kavya remains deeply poised and serene with subtle natural breathing, occasional quiet eye blinks, tiny unhurried micro-movements of her brass pen tip resting on the open notebook page before smoothly returning to its exact starting spot, and faint evening air brushing the draped hem of her saffron scarf. Zero abrupt gestures, mouth closed and calm with no talking lip-sync, crisp 2D comic linework preserved, effortless invisible loop return.
```

---

## Slide 10 - Mirror, Not a Pedestal *(Discussion - Ultra-Calm Loop)*
- **Image (Start & End Frame):** `studio_images/slide_10_final.jpg`
- **Save Output As:** `studio_videos/slide_10.mp4`
- **Duration:** `8s` (EN 68.7s / HI 75.4s -> ~8.6-9.4 loops)
- **Discussion Mood:** `<narrative>` Hypnotic contemplative water-mirror stillness (zero repetitive big gestures).

```text
Static tripod lock-off camera, ultra-calm meditative seamless 8-second looping cinemagraph starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Inside the hammered brass water vessel in the foreground, soft concentric golden ripples shimmer continuously across the glowing amber water surface as the floating pink lotus blossoms and petals drift micro-millimeters and return cleanly to position. Beside the vessel on the sandstone ledge, the lit brass oil diya flame flickers gently, casting warm breathing golden reflections along the hammered brass rim and carved lotus columns. Cool indigo dusk air faintly stirs the dark treetops peeking above the far courtyard wall and lightly brushes the tips of Kavya's dark hair and saffron scarf edge. Standing serenely on the right gazing down into the water, Kavya remains peacefully still with slow natural breathing, occasional soft blinks, and her right fingertips poised gently at the vessel rim without moving away. Zero abrupt gestures, mouth closed and serene with no talking lip-sync, crisp 2D ink linework preserved, effortless invisible loop return.
```

---

## Slide 11 - See the Whole Map First *(Discussion - Ultra-Calm Loop)*
- **Image (Start & End Frame):** `studio_images/slide_11_final.jpg`
- **Save Output As:** `studio_videos/slide_11.mp4`
- **Duration:** `8s` (EN 74.6s / HI 74.8s -> ~9.3-9.4 loops)
- **Discussion Mood:** `<neutral>` Wide-horizon morning patience closing reflection (zero repetitive big gestures).

```text
Static tripod lock-off camera, ultra-calm meditative seamless 8-second looping cinemagraph starting and ending on the exact same frame in warm 2D Indian comic ink-and-paint art style. Beyond the carved sandstone balustrade, soft golden sunrise mist glides slowly across the distant layered hills, warm morning sunlight shimmers continuously along the winding river valley below, and lush riverbank treetops sway faintly in the dawn breeze. On the far right corner of the stone-weighted parchment map, the lit brass oil diya flame dances gently in the morning air while fine golden dust motes drift slowly across the warm sunlit veranda. Seated calmly at the carved teakwood desk, Kavya stays peacefully focused on her open bound notebook with subtle natural breathing, occasional soft eye blinks, tiny composed micro-movement of her brass pen tip on the page returning cleanly to its starting spot, and faint dawn air brushing her dark hair and saffron scarf. Zero abrupt gestures, mouth closed in a quiet smile with no talking lip-sync, crisp 2D ink linework preserved, effortless invisible loop return.
```
