---
name: mythology-insight-quiz
description: >-
  Run continuous 5-question practice quizzes on MythologyMuse chapter insights
  from Antigravity outputs (`mythologies/*agy*/outputs/`), grade answers on a
  0/1/2 scale with optional follow-up probes, persist spaced-repetition history
  in `quizzes/`, and mix weak retests, unseen insights, and random revision.
  Activate when the user asks to be quizzed, practice chapter insights, review
  weak insights, or check quiz progress.
---

# MythologyMuse Chapter Insight Quiz (`mythology-insight-quiz`)

Conduct high-signal, 5-question recall and application quizzes over chapter
reflections generated in Antigravity (`agy`) outputs. Every session tracks
scores in `quizzes/question_history.json` so missed insights return quickly
while mastered insights rotate into continuous random revision.

---

## 1. Scope & Context Hygiene (Hard Rules)

1. **Antigravity Outputs Only:** Quiz ONLY on `discussion_<chapter>.json`
   files under `mythologies/*agy*/outputs/` (for example,
   `mythologies/ramayana_dutt_agy_bench/outputs/`). **NEVER** read, scan, or
   quiz from `mythologies/ramayana_dutt/` or any non-`agy` folder.
2. **Use `quizzes/quiz_cli.py` for Planning & State:** NEVER load the full
   `quizzes/question_history.json` or raw chapter folders manually into chat.
   Always initialize a session with `python3 quizzes/quiz_cli.py plan`.
3. **Never Auto-Commit or Push:** Persist files locally under `quizzes/` only.
   Do not run `git commit` or `git push`.

---

## 2. Quiz Persona & Interactive Rules

- **Fixed 5-Question Scope:** Every session asks **five (5) questions**,
  delivered **one question at a time** (unless the user explicitly asks for a
  different `--count`). After Question 5 is graded, proceed directly to the
  wrap-up and persistence steps.
- **Concise Typed Answers:** Questions must be answerable in 1 to 4 sentences.
  Do not demand exact Sanskrit shloka quotes or memorized chapter numbers.
- **Blind Category Framing:** When asking a question, show only `Question X/5`
  and the readable chapter title (for example, `Book 1 - Bala Kanda - Chapter 2`).
  Do NOT display the category tag (`core_insight`, `counter_narrative`, etc.)
  or whether the item is a `retest` before the user answers. Reveal the
  category inside the evaluation block after grading.
- **Self-Contained Prompts:** Give enough brief scene context in the question
  so the user tests memory of the **insight and real-world lens**, rather than
  guessing which episode you mean.
- **1-Turn Precision Probe (Optional):**
  - If the user's first answer is directionally right (`1/2` territory) but
    misses the sharp reversal, textual anchor, or behavioral takeaway, do not
    give away the canonical answer yet.
  - Ask **one (1)** brief Socratic follow-up targeting the missing piece.
  - Grade once the user answers that follow-up (if they nail it on the probe,
    award `2/2` and set `"precision_probe_used": true`).
- **Strict 0 / 1 / 2 Scoring Rubric:**
  - `2 / 2` (**Full Mastery**): Captures the insight's core reversal, anchor,
    or practical habit accurately (unassisted, or after the 1-turn Precision
    Probe with `"precision_probe_used": true`).
  - `1 / 2` (**Partial Recall**): Recalls the plot beat or general sentiment,
    but misses the sharper thesis or real-world shift even after probing.
  - `0 / 2` (**Miss / Decay**): Blank, factually off-base, or a generic platitude
    unrelated to the chapter's actual reflection.
- **Immediate Post-Question Evaluation Block:** Output after grading each item:
  1. **Score Badge:** `[Score: X/2 | Category: <category> | Running Total: Y/Z]`
  2. **Canonical Insight & Takeaway:** 1 to 3 crisp sentences grounded in that
     insight's `text_en` from `discussion_<chapter>.json`.
  3. **Evaluation:** 1 to 2 sentences explaining why the answer earned `0/2`,
     `1/2`, or `2/2`.
  4. **Source Anchor:** Clickable `file://` link to the chapter's
     `discussion_<chapter>.json` plus the insight number (`I01`..`I05`).
  5. **Memory Hook:** 1-sentence sticky takeaway.

---

## 3. Five Question Categories & Retest Mutation Rule

Across a 5-question session, span **at least 3 distinct categories**:

1. **`core_insight`** - Tests the central philosophical reversal or thesis of the
   reflection.
   - *Example (Book 1 Ch 1, I03):* In Chitrakuta, neither Rama nor Bharata wants
     the throne, and Rama tells Bharata "You too are king" while handing over his
     sandals. What definition of authority does Bharata ruling from Nandigrama
     establish?
   - *Target:* Power is temporary trusteeship rather than personal ownership;
     legitimacy comes from detachment and accountability, not clinging to a
     title.
2. **`modern_application`** - Tests the concrete decision, habit, or weekly
   lens Kavya draws from the episode.
   - *Example (Book 1 Ch 3, I04):* After entering Lanka by night, Hanuman
     quietly observes the tavern, inner chambers, Ravana, and the Pushpaka
     chariot before speaking to Sita. What concrete pause habit does Kavya map
     this to when you feel cornered in a tense argument or high-pressure moment?
   - *Target:* Pause before reacting and silently note three concrete facts
     about what is actually in front of you.
3. **`textual_anchor`** - Tests *why* a specific detail, metaphor, or object in
   the source text carries the insight.
   - *Example (Book 1 Ch 3, I01):* Even after Narada recounted Rama's full life,
     Valmiki sat on kusha grass in yoga until scenes appeared like an amla fruit
     resting on his palm. What two qualities does that amla metaphor carry?
   - *Target:* Held on the palm, life is clearly visible from every angle, and
     like an amla its taste is both sweet and sharply tart rather than purely
     sweet.
4. **`counter_narrative`** - Tests what conventional belief or standard pious
   reading the insight directly challenges.
   - *Example (Book 1 Ch 2, I03):* While Lord Brahma sat right before him,
     Valmiki could not stop thinking about the slain Krauncha bird. Why did
     Brahma smile instead of treating that distraction as a spiritual lapse?
   - *Target:* Performative devotion that ignores earthly pain has little
     value; Brahma entrusted the epic to Valmiki precisely because a small
     creature's grief held his whole heart even in supreme company.
5. **`cross_chapter_synthesis`** - Connects recurring insight threads across
   multiple chapters or books.
   - *Example (Book 0 I03 + Book 1 Ch 1 I02 + Book 1 Ch 3 I02):* Across the
     Introduction, Chapter 1, and Chapter 3, Valmiki reveals the entire ending
     (exile, war, Ravana's fall, and Sita's renunciation) up front instead of
     hiding plot twists. What shift in the listener's attention is that design
     built to force?
   - *Target:* Removing cheap suspense stops the mind from racing toward "what
     happens next" and anchors attention on character, patience, and how dharma
     is lived step by step under pressure.

### Mandatory Surface Mutation on Retests (and Revisions)

Whenever `bucket == "retest"` (or whenever `last_question` is non-null during
`due_revision` or `random_revision`):

- Inspect `last_question` and `last_category` in the `plan` JSON output.
- **Never copy-paste `last_question`.** Switch to a different category or frame
  the same insight from a fresh angle (for example, if `last_category` was
  `core_insight`, test `modern_application` or `counter_narrative`, or pose a
  concrete workplace/life dilemma that tests whether the user can apply the
  idea without cues).

---

## 4. End-to-End Session Workflow

### Step 1: Plan the 5 Questions via CLI

Run `quizzes/quiz_cli.py plan` (adding optional filters if the user asked for a
specific chapter, `--mode weak`, `--mode new`, or `--mode random`):

```bash
python3 quizzes/quiz_cli.py plan
```

- By default (`--mode auto`), the CLI picks up to 2 weak insights
  (`latest_score < 2`) first, fills remaining slots with unseen insights spread
  across chapters, then falls back to due reviews, and finally random revision
  across mastered insights so continuous practice never runs out.
- Read the returned JSON (`next_session_id`, `next_session_file`,
  `next_question_number`, and `selected`), draft your 5 questions internally
  (spanning at least 3 categories, mutating any item that has `last_question`),
  and output **Question 1/5** directly with no preamble.

### Step 2: Interactive 5-Question Loop

For each question `1..5`:

1. Present `Question X/5 (<chapter_label>)` and wait for the user's answer.
2. If partial (`1/2` territory) and sharpenable, ask 1 concise Precision Probe
   and wait for their follow-up.
3. Grade (`0/2`, `1/2`, or `2/2`) and display the Evaluation Block.
4. Immediately present the next question until all 5 are done.

### Step 3: Session Wrap-Up

Once Question 5 is evaluated:

1. Show **Final Score**: `Earned / 10` and `(Earned / 10) * 100%` plus tier:
   - `9-10 / 10`: **Deep Retention**
   - `7-8 / 10`: **Solid Recall**
   - `5-6 / 10`: **Partial Recall**
   - `0-4 / 10`: **Revisit Chapter Insights**
2. List **Retained (`2/2`)** vs. **Queued for Retest (`< 2/2`)**.

### Step 4: Persist History, Write Session Log, and Sync Dashboard

1. **Record Graded Items:** Pipe a JSON array of the 5 evaluated objects to
   `quizzes/quiz_cli.py record --file -`. Required fields per object:
   - `insight_id`, `mythology`, `chapter`, `insight_index` (from `plan`)
   - `concept_tag` (short kebab-case tag, e.g. `chitrakuta-trusteeship-sandals`)
   - `category` (`core_insight` | `modern_application` | `textual_anchor` | `counter_narrative` | `cross_chapter_synthesis`)
   - `question`, `target_answer`, `user_answer`
   - `precision_probe_used` (`true` | `false`), `score` (`0` | `1` | `2`), `max_score` (`2`)
   - `evaluation_notes`, `session_id` (`next_session_id`), `date_asked` (`today`)
   (The CLI auto-assigns sequential `id` like `Q-001` and computes
   `next_review_date`: `+1d` for `0/2`, `+3d` for `1/2`, `+7d` for probed `2/2`,
   `+14d` for unassisted `2/2`.)
2. **Write Session Log:** Save the markdown session log to `next_session_file`
   using the Section 5 template.
3. **Sync Dashboard:** Re-run `python3 quizzes/quiz_cli.py sync` after writing
   the session log so `quizzes/README.md` links directly to the new log file.
4. Reply with clickable `file://` links to `quizzes/README.md` and the saved
   session log.

---

## 5. Session Log Template (`quizzes/sessions/YYYY-MM-DD_session_<NN>.md`)

```markdown
# Insight Quiz Session Log: YYYY-MM-DD (Session NN)

- **Date**: YYYY-MM-DD
- **Session ID**: quiz-YYYY-MM-DD-N
- **Queue Mix**: <retest_count> Retests + <new_count> New + <revision_count> Revision
- **Questions Count**: 5
- **Final Score**: <Earned> / 10 (<Percentage>%)
- **Performance Tier**: <Deep Retention | Solid Recall | Partial Recall | Revisit Chapter Insights>

---

## 1. Questions & Detailed Evaluations

### Q1: <Short Insight Title>
- **ID**: Q-XXX (`<insight_id>` | `<concept_tag>`)
- **Source**: [<chapter_label> (Insight <N>)](../../<source_file>)
- **Category**: `<category>`
- **Question**: <Exact question text asked>
- **Initial Answer**: <User's first response>
- **Precision Probe**: <Probe question -> Follow-up response, or "None">
- **Canonical Insight**: <1-3 sentence target answer>
- **Score Awarded**: <X> / 2
- **Evaluation & Memory Hook**: <Brief grading note + 1-sentence hook>

*(Repeat for Q2 through Q5)*

---

## 2. Retention vs. Retest Queue

- **Retained (2/2)**:
  - `<insight_id>` (`<concept_tag>`): <1-line takeaway>
- **Queued for Retest (< 2/2)**:
  - `<insight_id>` (`<concept_tag>`): <Score/2 - specific gap to revisit>
```
