#!/usr/bin/env python3
"""Unit and CLI tests for quizzes/quiz_cli.py.

All tests that write history or dashboards operate inside temporary
directories so live quizzes/question_history.json stays untouched.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

QUIZZES_DIR = Path(__file__).resolve().parent
REPO_ROOT = QUIZZES_DIR.parent
MYTHOLOGIES_DIR = REPO_ROOT / "mythologies"
CLI_PATH = QUIZZES_DIR / "quiz_cli.py"

sys.path.insert(0, str(QUIZZES_DIR))
import quiz_cli  # noqa: E402


def _run_cli(args: list[str], stdin_data: str | None = None) -> dict:
    proc = subprocess.run(
        [sys.executable, str(CLI_PATH), *args],
        input=stdin_data,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _sample_record(
    insight: dict,
    *,
    score: int,
    precision_probe_used: bool = False,
    session_id: str = "quiz-2026-11-21-1",
    date_asked: str = "2026-11-21",
    question: str | None = None,
) -> dict:
    return {
        "insight_id": insight["insight_id"],
        "mythology": insight["mythology"],
        "chapter": insight["chapter"],
        "insight_index": insight["insight_index"],
        "concept_tag": f"tag-{insight['chapter']}-{insight['insight_index']}",
        "category": "core_insight",
        "question": question or f"Question for {insight['insight_id']}?",
        "target_answer": "Canonical reflection answer.",
        "user_answer": "User response text.",
        "precision_probe_used": precision_probe_used,
        "score": score,
        "max_score": 2,
        "evaluation_notes": f"Scored {score}/2.",
        "session_id": session_id,
        "date_asked": date_asked,
    }


class TestQuizCli(unittest.TestCase):
    def test_agy_only_discovery_and_tag_stripping(self) -> None:
        insights = quiz_cli.discover_insights(MYTHOLOGIES_DIR)
        self.assertEqual(len(insights), 18)
        self.assertTrue(
            all(ins["mythology"] == "ramayana_dutt_agy_bench" for ins in insights)
        )
        chapters_seen: list[str] = []
        for ins in insights:
            if not chapters_seen or chapters_seen[-1] != ins["chapter"]:
                chapters_seen.append(ins["chapter"])
            self.assertNotRegex(ins["text_en"], r"<[a-zA-Z0-9_-]+>\s*$")
            self.assertNotRegex(ins["text_hi"], r"<[a-zA-Z0-9_-]+>\s*$")
            self.assertTrue(ins["opening_question"].endswith("?"))

        self.assertEqual(
            chapters_seen,
            [
                "Book_0_Introduction",
                "Book_1_Bala_Kanda_Chapter_1",
                "Book_1_Bala_Kanda_Chapter_2",
                "Book_1_Bala_Kanda_Chapter_3",
            ],
        )

    def test_plan_empty_history_spreads_across_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_quizzes = Path(tmpdir)
            (tmp_quizzes / "question_history.json").write_text("[]\n", encoding="utf-8")
            (tmp_quizzes / "sessions").mkdir()

            plan = _run_cli(
                [
                    "plan",
                    "--quizzes-dir",
                    str(tmp_quizzes),
                    "--seed",
                    "42",
                    "--today",
                    "2026-11-21",
                ]
            )

            self.assertEqual(plan["next_session_id"], "quiz-2026-11-21-1")
            self.assertEqual(
                plan["next_session_file"],
                "quizzes/sessions/2026-11-21_session_01.md",
            )
            self.assertEqual(plan["next_question_number"], 1)

            selected = plan["selected"]
            self.assertEqual(len(selected), 5)
            self.assertEqual(len({s["insight_id"] for s in selected}), 5)
            self.assertTrue(all(s["bucket"] == "new" for s in selected))
            self.assertEqual(len({s["chapter"] for s in selected}), 4)

    def test_record_review_dates_and_mixed_retest_plan(self) -> None:
        insights = quiz_cli.discover_insights(MYTHOLOGIES_DIR)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_quizzes = Path(tmpdir)
            (tmp_quizzes / "question_history.json").write_text("[]\n", encoding="utf-8")
            (tmp_quizzes / "sessions").mkdir()

            picked = insights[:5]
            records = [
                _sample_record(
                    picked[0],
                    score=0,
                    question="Why pause after each chapter?",
                ),
                _sample_record(
                    picked[1],
                    score=1,
                    question="What is the pedestal trap?",
                ),
                _sample_record(
                    picked[2],
                    score=2,
                    precision_probe_used=True,
                ),
                _sample_record(picked[3], score=2, precision_probe_used=False),
                _sample_record(picked[4], score=2, precision_probe_used=False),
            ]

            rec_out = _run_cli(
                ["record", "--quizzes-dir", str(tmp_quizzes), "--file", "-"],
                stdin_data=json.dumps(records),
            )
            self.assertEqual(
                rec_out["recorded_ids"],
                ["Q-001", "Q-002", "Q-003", "Q-004", "Q-005"],
            )
            self.assertEqual(rec_out["total_history"], 5)

            saved = json.loads(
                (tmp_quizzes / "question_history.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                [r["next_review_date"] for r in saved],
                [
                    "2026-11-22",  # 0/2 -> +1d
                    "2026-11-24",  # 1/2 -> +3d
                    "2026-11-28",  # 2/2 probed -> +7d
                    "2026-12-05",  # 2/2 unassisted -> +14d
                    "2026-12-05",  # 2/2 unassisted -> +14d
                ],
            )

            readme_text = (tmp_quizzes / "README.md").read_text(encoding="utf-8")
            self.assertIn("7 / 10", readme_text)
            self.assertIn("5 / 18", readme_text)
            self.assertIn("Weak / Needs Review Queue", readme_text)
            self.assertNotIn("ramayana_dutt/outputs", readme_text)

            session_log = tmp_quizzes / "sessions" / "2026-11-21_session_01.md"
            session_log.write_text("# Session 1\n", encoding="utf-8")
            _run_cli(["sync", "--quizzes-dir", str(tmp_quizzes)])
            readme_synced = (tmp_quizzes / "README.md").read_text(encoding="utf-8")
            self.assertIn(
                "[`quiz-2026-11-21-1`](sessions/2026-11-21_session_01.md)",
                readme_synced,
            )

            next_plan = _run_cli(
                [
                    "plan",
                    "--quizzes-dir",
                    str(tmp_quizzes),
                    "--seed",
                    "7",
                    "--today",
                    "2026-11-21",
                ]
            )
            self.assertEqual(next_plan["next_session_id"], "quiz-2026-11-21-2")
            self.assertEqual(next_plan["next_question_number"], 6)

            sel = next_plan["selected"]
            self.assertEqual(len(sel), 5)
            retests = [s for s in sel if s["bucket"] == "retest"]
            new_items = [s for s in sel if s["bucket"] == "new"]
            self.assertEqual(len(retests), 2)
            self.assertEqual(len(new_items), 3)
            self.assertEqual(
                {r["insight_id"] for r in retests},
                {picked[0]["insight_id"], picked[1]["insight_id"]},
            )
            self.assertTrue(all(r["last_question"] for r in retests))
            self.assertTrue(
                all(
                    n["insight_id"] not in {p["insight_id"] for p in picked}
                    for n in new_items
                )
            )

    def test_continuous_random_revision_when_all_mastered(self) -> None:
        insights = quiz_cli.discover_insights(MYTHOLOGIES_DIR)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_quizzes = Path(tmpdir)
            (tmp_quizzes / "question_history.json").write_text("[]\n", encoding="utf-8")
            (tmp_quizzes / "sessions").mkdir()

            records = [
                _sample_record(
                    ins,
                    score=2,
                    precision_probe_used=False,
                    session_id=f"quiz-2026-11-21-{(i // 5) + 1}",
                    date_asked="2026-11-21",
                )
                for i, ins in enumerate(insights)
            ]
            _run_cli(
                ["record", "--quizzes-dir", str(tmp_quizzes), "--file", "-"],
                stdin_data=json.dumps(records),
            )

            rev_plan = _run_cli(
                [
                    "plan",
                    "--quizzes-dir",
                    str(tmp_quizzes),
                    "--seed",
                    "99",
                    "--today",
                    "2026-11-21",
                ]
            )
            sel = rev_plan["selected"]
            self.assertEqual(len(sel), 5)
            self.assertEqual(len({s["insight_id"] for s in sel}), 5)
            self.assertTrue(all(s["bucket"] == "random_revision" for s in sel))
            self.assertTrue(all(s["last_question"] for s in sel))


if __name__ == "__main__":
    unittest.main()
