# MythologyMuse Chapter Insights Quiz Dashboard

Spaced-repetition recall and retention tracker built strictly from Antigravity chapter outputs (`mythologies/*agy*/outputs/`).

## Cumulative Performance Metrics

| Metric | Value |
| :--- | :--- |
| **Total Questions Asked** | 5 |
| **Total Points Earned** | 8 / 10 |
| **Overall Recall Accuracy** | 80.0% |
| **Full Recall (2/2)** | 3 questions |
| **Partial Recall (1/2)** | 2 questions |
| **Missed / Decay (0/2)** | 0 questions |
| **Unique Insights Practiced** | 5 / 48 |
| **Total Quiz Sessions** | 1 |

---

## Performance by Question Category

| Category | Questions | Points Earned | Max Points | Accuracy |
| :--- | :---: | :---: | :---: | :---: |
| **Core Insight** | 1 | 2 | 2 | 100.0% |
| **Modern Application** | 1 | 1 | 2 | 50.0% |
| **Textual Anchor** | 1 | 2 | 2 | 100.0% |
| **Counter-Narrative** | 2 | 3 | 4 | 75.0% |
| **Cross-Chapter Synthesis** | 0 | 0 | 0 | 0.0% |

---

## Weak / Needs Review Queue

| Chapter | Insight | Opening Question | Latest Score | Last Tested | Next Review |
| :--- | :---: | :--- | :---: | :---: | :---: |
| `Book_1_Bala_Kanda_Chapter_2` | `I02` | Valmiki saw the mud-free water of the Tamasa as a mirror of a good person's mind, so wh... | 1/2 | 2026-11-28 | 2026-12-01 |
| `Book_1_Bala_Kanda_Chapter_6` | `I04` | For a city brimming like a cave full of lions with warriors, steeds from Kamboja and th... | 1/2 | 2026-11-28 | 2026-12-01 |

---

## Chapter Coverage & Mastery Tracker

| Chapter | Insights | Mastered | Solid | Needs Review | Unseen | Avg Score | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| [Book 0 - Introduction](../mythologies/ramayana_dutt_agy_bench/outputs/Book_0_Introduction/discussion_Book_0_Introduction.json) | 3 | 1 | 0 | 0 | 2 | 2.0 / 2.0 | In Progress |
| [Book 1 - Bala Kanda - Chapter 1](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_1/discussion_Book_1_Bala_Kanda_Chapter_1.json) | 5 | 0 | 0 | 0 | 5 | 0.0 / 2.0 | Unseen |
| [Book 1 - Bala Kanda - Chapter 2](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_2/discussion_Book_1_Bala_Kanda_Chapter_2.json) | 5 | 0 | 0 | 1 | 4 | 1.0 / 2.0 | Needs Review |
| [Book 1 - Bala Kanda - Chapter 3](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_3/discussion_Book_1_Bala_Kanda_Chapter_3.json) | 5 | 0 | 1 | 0 | 4 | 2.0 / 2.0 | In Progress |
| [Book 1 - Bala Kanda - Chapter 4](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_4/discussion_Book_1_Bala_Kanda_Chapter_4.json) | 5 | 1 | 0 | 0 | 4 | 2.0 / 2.0 | In Progress |
| [Book 1 - Bala Kanda - Chapter 5](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_5/discussion_Book_1_Bala_Kanda_Chapter_5.json) | 5 | 0 | 0 | 0 | 5 | 0.0 / 2.0 | Unseen |
| [Book 1 - Bala Kanda - Chapter 6](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_6/discussion_Book_1_Bala_Kanda_Chapter_6.json) | 5 | 0 | 0 | 1 | 4 | 1.0 / 2.0 | Needs Review |
| [Book 1 - Bala Kanda - Chapter 7](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_7/discussion_Book_1_Bala_Kanda_Chapter_7.json) | 5 | 0 | 0 | 0 | 5 | 0.0 / 2.0 | Unseen |
| [Book 1 - Bala Kanda - Chapter 8](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_8/discussion_Book_1_Bala_Kanda_Chapter_8.json) | 5 | 0 | 0 | 0 | 5 | 0.0 / 2.0 | Unseen |
| [Book 1 - Bala Kanda - Chapter 9](../mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_9/discussion_Book_1_Bala_Kanda_Chapter_9.json) | 5 | 0 | 0 | 0 | 5 | 0.0 / 2.0 | Unseen |

---

## Session History

| Session ID | Date | Questions | Score | Accuracy | Log File |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `quiz-2026-11-28-1` | 2026-11-28 | 5 | 8 / 10 | 80.0% | [`quiz-2026-11-28-1`](sessions/2026-11-28_session_01.md) |

---

## How Quiz Practice Works

1. **Antigravity Outputs Only**: Insights are indexed solely from `mythologies/*agy*/outputs/*/discussion_*.json`.
2. **5 Questions Per Session**: Each quiz mixes up to 2 weak retests with unseen chapter insights, then rotates through due and random revision once everything is covered.
3. **Graded Recall (0 / 1 / 2)**: Answers are graded against the chapter reflection's core insight and real-world takeaway, with an optional 1-turn follow-up probe.
4. **Surface Mutation on Retests**: Weak insights are retested from a fresh angle rather than repeating the exact same question wording.
5. **Local Persistent State**: History lives in `quizzes/question_history.json` with per-session logs in `quizzes/sessions/`.
