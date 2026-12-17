#!/usr/bin/env python3
"""CLI for MythologyMuse chapter insight quizzes (Antigravity outputs only).

Scans only mythology directories containing 'agy' (case-insensitive) for
discussion_<chapter>.json files, tracks spaced-repetition state in
quizzes/question_history.json, plans 5-question practice sessions, records
graded answers, and regenerates the quizzes/README.md dashboard.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import datetime
import json
from pathlib import Path
import random
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MYTHOLOGIES_DIR = REPO_ROOT / "mythologies"
DEFAULT_QUIZZES_DIR = Path(__file__).resolve().parent

EMOTION_TAG_RE = re.compile(r"\s*<[a-zA-Z0-9_-]+>\s*$")
Q_ID_RE = re.compile(r"^Q-(\d+)$")

CATEGORY_DISPLAY = {
    "core_insight": "Core Insight",
    "modern_application": "Modern Application",
    "textual_anchor": "Textual Anchor",
    "counter_narrative": "Counter-Narrative",
    "cross_chapter_synthesis": "Cross-Chapter Synthesis",
}
VALID_CATEGORIES = set(CATEGORY_DISPLAY.keys())


def natural_sort_key(name: str) -> list[tuple[int, int | str]]:
    """Sort chapter folder names naturally (e.g. Chapter_2 before Chapter_10)."""
    tokens = re.split(r"(\d+)", name)
    return [
        (0, int(tok)) if tok.isdigit() else (1, tok.lower())
        for tok in tokens
        if tok
    ]


def strip_emotion_tag(text: str) -> str:
    """Remove trailing TTS emotion markup like <narrative> or <clear>."""
    return EMOTION_TAG_RE.sub("", text).strip()


def extract_opening_question(text_en: str) -> str:
    """Return the opening question sentence from cleaned English text."""
    q_idx = text_en.find("?")
    if q_idx != -1:
        return text_en[: q_idx + 1].strip()
    return text_en[:160].strip()


def format_chapter_label(chapter: str) -> str:
    """Turn 'Book_1_Bala_Kanda_Chapter_2' into 'Book 1 - Bala Kanda - Chapter 2'."""
    parts = chapter.replace("_", " ")
    parts = re.sub(r"\b(Book \d+)\s+", r"\1 - ", parts)
    parts = re.sub(r"\s+(Chapter \d+)\b", r" - \1", parts)
    return parts


def discover_insights(
    mythologies_dir: Path,
    mythology_filter: str | None = None,
    chapter_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Discover insights strictly from Antigravity ('agy') mythology outputs."""
    if not mythologies_dir.is_dir():
        return []

    insights: list[dict[str, Any]] = []
    myth_dirs = sorted(
        (d for d in mythologies_dir.iterdir() if d.is_dir()),
        key=lambda p: p.name.lower(),
    )

    for myth_dir in myth_dirs:
        if "agy" not in myth_dir.name.lower():
            continue
        if mythology_filter and mythology_filter.lower() not in myth_dir.name.lower():
            continue

        outputs_dir = myth_dir / "outputs"
        if not outputs_dir.is_dir():
            continue

        chapter_dirs = sorted(
            (d for d in outputs_dir.iterdir() if d.is_dir()),
            key=lambda p: natural_sort_key(p.name),
        )

        for ch_dir in chapter_dirs:
            if chapter_filter and chapter_filter.lower() not in ch_dir.name.lower():
                continue

            disc_path = ch_dir / f"discussion_{ch_dir.name}.json"
            if not disc_path.is_file():
                continue

            try:
                raw_items = json.loads(disc_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON in {disc_path}: {exc}") from exc

            if not isinstance(raw_items, list):
                raise ValueError(f"Expected JSON array in {disc_path}")

            source_file = (
                f"mythologies/{myth_dir.name}/outputs/{ch_dir.name}/"
                f"discussion_{ch_dir.name}.json"
            )

            for idx, item in enumerate(raw_items, 1):
                if not isinstance(item, dict):
                    raise ValueError(
                        f"Expected object at index {idx - 1} in {disc_path}"
                    )
                text_en = strip_emotion_tag(str(item.get("text_en", "")))
                text_hi = strip_emotion_tag(str(item.get("text", "")))
                if not text_en:
                    raise ValueError(
                        f"Missing 'text_en' at index {idx - 1} in {disc_path}"
                    )

                insights.append(
                    {
                        "insight_id": f"{myth_dir.name}:{ch_dir.name}:I{idx:02d}",
                        "mythology": myth_dir.name,
                        "chapter": ch_dir.name,
                        "chapter_label": format_chapter_label(ch_dir.name),
                        "insight_index": idx,
                        "source_file": source_file,
                        "opening_question": extract_opening_question(text_en),
                        "text_en": text_en,
                        "text_hi": text_hi,
                    }
                )

    return insights


def load_history(quizzes_dir: Path) -> list[dict[str, Any]]:
    """Load recorded quiz questions from quizzes/question_history.json."""
    history_path = quizzes_dir / "question_history.json"
    if not history_path.exists():
        return []
    raw = history_path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {history_path}: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError(f"Expected JSON list in {history_path}")
    return data


def save_history(quizzes_dir: Path, history: list[dict[str, Any]]) -> Path:
    """Persist question history with stable formatting."""
    quizzes_dir.mkdir(parents=True, exist_ok=True)
    history_path = quizzes_dir / "question_history.json"
    history_path.write_text(
        json.dumps(history, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return history_path


def build_insight_state(
    insights: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Aggregate history records into per-insight mastery and review state."""
    by_id: dict[str, list[tuple[str, int, dict[str, Any]]]] = defaultdict(list)
    for pos, rec in enumerate(history):
        iid = rec.get("insight_id")
        if iid:
            by_id[iid].append((str(rec.get("date_asked", "")), pos, rec))

    states: dict[str, dict[str, Any]] = {}
    for ins in insights:
        iid = ins["insight_id"]
        entries = sorted(by_id.get(iid, []), key=lambda t: (t[0], t[1]))
        recs = [t[2] for t in entries]

        if not recs:
            states[iid] = {
                "status": "unseen",
                "attempts": 0,
                "scores": [],
                "latest_score": None,
                "latest_probe_used": False,
                "last_date": None,
                "last_session_id": None,
                "last_question": None,
                "last_category": None,
                "next_review_date": None,
            }
            continue

        latest = recs[-1]
        latest_score = int(latest.get("score", 0))
        latest_probe = bool(latest.get("precision_probe_used", False))
        if latest_score < 2:
            status = "needs_review"
        elif latest_probe:
            status = "solid"
        else:
            status = "mastered"

        states[iid] = {
            "status": status,
            "attempts": len(recs),
            "scores": [int(r.get("score", 0)) for r in recs],
            "latest_score": latest_score,
            "latest_probe_used": latest_probe,
            "last_date": latest.get("date_asked"),
            "last_session_id": latest.get("session_id"),
            "last_question": latest.get("question"),
            "last_category": latest.get("category"),
            "next_review_date": latest.get("next_review_date"),
        }

    return states


def compute_next_review_date(
    date_asked: str, score: int, precision_probe_used: bool
) -> str:
    """Compute spaced-repetition next review date from score and probe flag."""
    base = datetime.date.fromisoformat(date_asked)
    if score == 0:
        delta = 1
    elif score == 1:
        delta = 3
    elif precision_probe_used:
        delta = 7
    else:
        delta = 14
    return (base + datetime.timedelta(days=delta)).isoformat()


def next_session_metadata(
    history: list[dict[str, Any]], quizzes_dir: Path, today: str
) -> dict[str, Any]:
    """Compute next session ID, markdown log path, and question number."""
    prefix = f"quiz-{today}-"
    today_sessions = {
        rec["session_id"]
        for rec in history
        if isinstance(rec.get("session_id"), str)
        and rec["session_id"].startswith(prefix)
    }
    max_suffix = 0
    for sid in today_sessions:
        tail = sid[len(prefix) :]
        if tail.isdigit():
            max_suffix = max(max_suffix, int(tail))

    sess_num = max(len(today_sessions) + 1, max_suffix + 1)
    sessions_dir = quizzes_dir / "sessions"
    while (sessions_dir / f"{today}_session_{sess_num:02d}.md").exists():
        sess_num += 1

    max_q = 0
    for rec in history:
        qid = rec.get("id", "")
        if isinstance(qid, str):
            m = Q_ID_RE.match(qid)
            if m:
                max_q = max(max_q, int(m.group(1)))

    return {
        "next_session_id": f"{prefix}{sess_num}",
        "next_session_file": f"quizzes/sessions/{today}_session_{sess_num:02d}.md",
        "next_question_number": max_q + 1,
    }


def _round_robin_unseen(
    items: list[dict[str, Any]],
    limit: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Spread unseen selections evenly across chapters."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        groups[(item["mythology"], item["chapter"])].append(item)

    chapter_keys = list(groups.keys())
    rng.shuffle(chapter_keys)
    for key in chapter_keys:
        rng.shuffle(groups[key])

    chosen: list[dict[str, Any]] = []
    while len(chosen) < limit and chapter_keys:
        next_keys: list[tuple[str, str]] = []
        for key in chapter_keys:
            if len(chosen) >= limit:
                break
            bucket = groups[key]
            if bucket:
                chosen.append(bucket.pop(0))
            if bucket:
                next_keys.append(key)
        chapter_keys = next_keys
    return chosen


def plan_session_items(
    insights: list[dict[str, Any]],
    states: dict[str, dict[str, Any]],
    count: int,
    mode: str,
    today: str,
    rng: random.Random,
) -> list[tuple[dict[str, Any], str]]:
    """Select up to `count` unique insights according to the requested mode."""
    target = min(max(count, 0), len(insights))
    if target == 0:
        return []

    selected_ids: set[str] = set()
    picked: list[tuple[dict[str, Any], str]] = []

    def add_item(item: dict[str, Any], bucket: str) -> None:
        iid = item["insight_id"]
        if iid not in selected_ids and len(picked) < target:
            selected_ids.add(iid)
            picked.append((item, bucket))

    def weak_sorted() -> list[dict[str, Any]]:
        candidates = [
            ins
            for ins in insights
            if ins["insight_id"] not in selected_ids
            and states[ins["insight_id"]]["status"] == "needs_review"
        ]
        ties = {ins["insight_id"]: rng.random() for ins in candidates}
        return sorted(
            candidates,
            key=lambda ins: (
                states[ins["insight_id"]]["latest_score"],
                states[ins["insight_id"]]["last_date"] or "",
                states[ins["insight_id"]]["attempts"],
                ties[ins["insight_id"]],
            ),
        )

    def unseen_list() -> list[dict[str, Any]]:
        return [
            ins
            for ins in insights
            if ins["insight_id"] not in selected_ids
            and states[ins["insight_id"]]["status"] == "unseen"
        ]

    def solid_sorted() -> list[dict[str, Any]]:
        candidates = [
            ins
            for ins in insights
            if ins["insight_id"] not in selected_ids
            and states[ins["insight_id"]]["status"] == "solid"
        ]
        ties = {ins["insight_id"]: rng.random() for ins in candidates}
        return sorted(
            candidates,
            key=lambda ins: (
                states[ins["insight_id"]]["last_date"] or "",
                ties[ins["insight_id"]],
            ),
        )

    def due_sorted() -> list[dict[str, Any]]:
        candidates = [
            ins
            for ins in insights
            if ins["insight_id"] not in selected_ids
            and states[ins["insight_id"]]["status"] in ("solid", "mastered")
            and (states[ins["insight_id"]]["next_review_date"] or "")
            and states[ins["insight_id"]]["next_review_date"] <= today
        ]
        ties = {ins["insight_id"]: rng.random() for ins in candidates}
        return sorted(
            candidates,
            key=lambda ins: (
                states[ins["insight_id"]]["next_review_date"] or "",
                states[ins["insight_id"]]["last_date"] or "",
                ties[ins["insight_id"]],
            ),
        )

    def remaining_seen_random() -> list[dict[str, Any]]:
        candidates = [
            ins
            for ins in insights
            if ins["insight_id"] not in selected_ids
            and states[ins["insight_id"]]["status"] in ("solid", "mastered")
        ]
        ties = {ins["insight_id"]: rng.random() for ins in candidates}
        return sorted(
            candidates,
            key=lambda ins: (
                states[ins["insight_id"]]["last_date"] or "",
                ties[ins["insight_id"]],
            ),
        )

    if mode == "random":
        for ins in rng.sample(insights, target):
            st = states[ins["insight_id"]]
            bucket = "new" if st["status"] == "unseen" else "random_revision"
            add_item(ins, bucket)
        return picked

    if mode == "auto":
        for ins in weak_sorted()[: min(2, target)]:
            add_item(ins, "retest")
        if len(picked) < target:
            for ins in _round_robin_unseen(
                unseen_list(), target - len(picked), rng
            ):
                add_item(ins, "new")
        if len(picked) < target:
            for ins in weak_sorted():
                add_item(ins, "retest")
        if len(picked) < target:
            for ins in due_sorted():
                add_item(ins, "due_revision")
        if len(picked) < target:
            for ins in remaining_seen_random():
                add_item(ins, "random_revision")
        return picked

    if mode == "weak":
        for ins in weak_sorted():
            add_item(ins, "retest")
        if len(picked) < target:
            for ins in solid_sorted():
                add_item(ins, "retest")
        if len(picked) < target:
            for ins in due_sorted():
                add_item(ins, "due_revision")
        if len(picked) < target:
            for ins in _round_robin_unseen(
                unseen_list(), target - len(picked), rng
            ):
                add_item(ins, "new")
        if len(picked) < target:
            for ins in remaining_seen_random():
                add_item(ins, "random_revision")
        return picked

    if mode == "new":
        for ins in _round_robin_unseen(unseen_list(), target, rng):
            add_item(ins, "new")
        if len(picked) < target:
            for ins in weak_sorted():
                add_item(ins, "retest")
        if len(picked) < target:
            for ins in due_sorted():
                add_item(ins, "due_revision")
        if len(picked) < target:
            for ins in remaining_seen_random():
                add_item(ins, "random_revision")
        return picked

    raise ValueError(f"Unsupported mode: {mode}")


def _validate_records(
    raw_payload: Any, history: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Validate incoming graded quiz records and assign IDs and review dates."""
    if isinstance(raw_payload, dict) and "records" in raw_payload:
        records = raw_payload["records"]
    elif isinstance(raw_payload, list):
        records = raw_payload
    else:
        raise ValueError("Payload must be a JSON array or {'records': [...]}.")

    if not isinstance(records, list) or not records:
        raise ValueError("Payload must contain at least one question record.")

    required_nonempty_str = (
        "insight_id",
        "mythology",
        "chapter",
        "concept_tag",
        "category",
        "question",
        "target_answer",
        "evaluation_notes",
        "session_id",
        "date_asked",
    )

    max_q = 0
    for rec in history:
        qid = rec.get("id", "")
        if isinstance(qid, str):
            m = Q_ID_RE.match(qid)
            if m:
                max_q = max(max_q, int(m.group(1)))
    next_q = max_q + 1

    normalized: list[dict[str, Any]] = []
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise ValueError(f"Record {idx} must be a JSON object.")

        for field in required_nonempty_str:
            val = rec.get(field)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"Record {idx} missing non-empty string '{field}'.")

        if "user_answer" not in rec or not isinstance(rec["user_answer"], str):
            raise ValueError(f"Record {idx} missing string 'user_answer'.")

        cat = rec["category"]
        if cat not in VALID_CATEGORIES:
            raise ValueError(
                f"Record {idx} has invalid category '{cat}'. "
                f"Valid: {sorted(VALID_CATEGORIES)}"
            )

        ins_idx = rec.get("insight_index")
        if isinstance(ins_idx, bool) or not isinstance(ins_idx, int) or ins_idx < 1:
            raise ValueError(f"Record {idx} 'insight_index' must be an int >= 1.")

        probe = rec.get("precision_probe_used")
        if not isinstance(probe, bool):
            raise ValueError(f"Record {idx} 'precision_probe_used' must be boolean.")

        score = rec.get("score")
        if isinstance(score, bool) or not isinstance(score, int) or score not in (0, 1, 2):
            raise ValueError(f"Record {idx} 'score' must be 0, 1, or 2.")

        max_score = rec.get("max_score")
        if isinstance(max_score, bool) or max_score != 2:
            raise ValueError(f"Record {idx} 'max_score' must be 2.")

        date_asked = rec["date_asked"]
        try:
            datetime.date.fromisoformat(date_asked)
        except ValueError as exc:
            raise ValueError(
                f"Record {idx} has invalid ISO date '{date_asked}': {exc}"
            ) from exc

        qid = rec.get("id")
        if not isinstance(qid, str) or not qid.strip():
            qid = f"Q-{next_q:03d}"
            next_q += 1
        else:
            m = Q_ID_RE.match(qid)
            if m:
                next_q = max(next_q, int(m.group(1)) + 1)

        next_review = rec.get("next_review_date")
        if not isinstance(next_review, str) or not next_review.strip():
            next_review = compute_next_review_date(date_asked, score, probe)
        else:
            datetime.date.fromisoformat(next_review)

        normalized.append(
            {
                "id": qid,
                "insight_id": rec["insight_id"],
                "mythology": rec["mythology"],
                "chapter": rec["chapter"],
                "insight_index": ins_idx,
                "concept_tag": rec["concept_tag"],
                "category": cat,
                "question": rec["question"],
                "target_answer": rec["target_answer"],
                "user_answer": rec["user_answer"],
                "precision_probe_used": probe,
                "score": score,
                "max_score": 2,
                "evaluation_notes": rec["evaluation_notes"],
                "session_id": rec["session_id"],
                "date_asked": date_asked,
                "next_review_date": next_review,
            }
        )

    return normalized


def _resolve_session_log(sessions_dir: Path, session_id: str) -> str:
    """Locate session markdown file relative to quizzes/ if present on disk."""
    if not sessions_dir.is_dir():
        return ""
    matches = sorted(sessions_dir.glob(f"*{session_id}*.md"))
    if not matches and session_id.startswith("quiz-"):
        parts = session_id.split("-")
        if len(parts) >= 5:
            date_str = f"{parts[1]}-{parts[2]}-{parts[3]}"
            tail = parts[4]
            if tail.isdigit():
                num = int(tail)
                matches = sorted(
                    sessions_dir.glob(f"{date_str}*session*{num:02d}*.md")
                ) or sorted(sessions_dir.glob(f"{date_str}*session*{num}*.md"))
    if matches:
        return f"sessions/{matches[0].name}"
    return ""


def sync_dashboard(mythologies_dir: Path, quizzes_dir: Path) -> Path:
    """Regenerate quizzes/README.md from AGY outputs and question_history.json."""
    quizzes_dir.mkdir(parents=True, exist_ok=True)
    insights = discover_insights(mythologies_dir)
    history = load_history(quizzes_dir)
    states = build_insight_state(insights, history)

    total_q = len(history)
    total_earned = sum(int(q.get("score", 0)) for q in history)
    total_max = sum(int(q.get("max_score", 2)) for q in history)
    accuracy = (total_earned / total_max * 100.0) if total_max > 0 else 0.0

    full_recall = sum(1 for q in history if q.get("score") == 2)
    partial_recall = sum(1 for q in history if q.get("score") == 1)
    missed_recall = sum(1 for q in history if q.get("score") == 0)

    practiced_unique = sum(
        1 for ins in insights if states[ins["insight_id"]]["attempts"] > 0
    )

    cat_stats: dict[str, dict[str, int]] = defaultdict(
        lambda: {"count": 0, "earned": 0, "max": 0}
    )
    sessions: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"session_id": "", "date": "", "count": 0, "earned": 0, "max": 0}
    )
    for rec in history:
        cat = str(rec.get("category", "other"))
        cat_stats[cat]["count"] += 1
        cat_stats[cat]["earned"] += int(rec.get("score", 0))
        cat_stats[cat]["max"] += int(rec.get("max_score", 2))

        sid = str(rec.get("session_id", "unassigned"))
        sessions[sid]["session_id"] = sid
        sessions[sid]["date"] = str(rec.get("date_asked", "-"))
        sessions[sid]["count"] += 1
        sessions[sid]["earned"] += int(rec.get("score", 0))
        sessions[sid]["max"] += int(rec.get("max_score", 2))

    lines: list[str] = [
        "# MythologyMuse Chapter Insights Quiz Dashboard",
        "",
        "Spaced-repetition recall and retention tracker built strictly from "
        "Antigravity chapter outputs (`mythologies/*agy*/outputs/`).",
        "",
        "## Cumulative Performance Metrics",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| **Total Questions Asked** | {total_q} |",
        f"| **Total Points Earned** | {total_earned} / {total_max} |",
        f"| **Overall Recall Accuracy** | {accuracy:.1f}% |",
        f"| **Full Recall (2/2)** | {full_recall} questions |",
        f"| **Partial Recall (1/2)** | {partial_recall} questions |",
        f"| **Missed / Decay (0/2)** | {missed_recall} questions |",
        f"| **Unique Insights Practiced** | {practiced_unique} / {len(insights)} |",
        f"| **Total Quiz Sessions** | {len(sessions)} |",
        "",
        "---",
        "",
        "## Performance by Question Category",
        "",
        "| Category | Questions | Points Earned | Max Points | Accuracy |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]

    for cat_key, display_name in CATEGORY_DISPLAY.items():
        st = cat_stats[cat_key]
        cat_acc = (st["earned"] / st["max"] * 100.0) if st["max"] > 0 else 0.0
        lines.append(
            f"| **{display_name}** | {st['count']} | {st['earned']} "
            f"| {st['max']} | {cat_acc:.1f}% |"
        )

    lines.extend(["", "---", "", "## Weak / Needs Review Queue", ""])
    weak_items = [
        ins
        for ins in insights
        if states[ins["insight_id"]]["status"] == "needs_review"
    ]
    if not weak_items:
        lines.append("*No insights currently queued as weak.*")
    else:
        weak_items.sort(
            key=lambda ins: (
                states[ins["insight_id"]]["latest_score"],
                states[ins["insight_id"]]["last_date"] or "",
                ins["insight_id"],
            )
        )
        lines.extend(
            [
                "| Chapter | Insight | Opening Question | Latest Score | Last Tested | Next Review |",
                "| :--- | :---: | :--- | :---: | :---: | :---: |",
            ]
        )
        for ins in weak_items:
            st = states[ins["insight_id"]]
            snippet = ins["opening_question"].replace("|", "\\|")
            if len(snippet) > 90:
                snippet = snippet[:87] + "..."
            lines.append(
                f"| `{ins['chapter']}` | `I{ins['insight_index']:02d}` | {snippet} "
                f"| {st['latest_score']}/2 | {st['last_date'] or '-'} "
                f"| {st['next_review_date'] or '-'} |"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## Chapter Coverage & Mastery Tracker",
            "",
            "| Chapter | Insights | Mastered | Solid | Needs Review | Unseen | Avg Score | Status |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )

    by_chapter: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    chapter_order: list[tuple[str, str]] = []
    for ins in insights:
        key = (ins["mythology"], ins["chapter"])
        if key not in by_chapter:
            chapter_order.append(key)
        by_chapter[key].append(ins)

    for myth_name, ch_name in chapter_order:
        ch_insights = by_chapter[(myth_name, ch_name)]
        counts = {"mastered": 0, "solid": 0, "needs_review": 0, "unseen": 0}
        latest_scores: list[int] = []
        for ins in ch_insights:
            st = states[ins["insight_id"]]
            counts[st["status"]] += 1
            if st["latest_score"] is not None:
                latest_scores.append(int(st["latest_score"]))

        practiced_ch = len(latest_scores)
        avg_score = (sum(latest_scores) / practiced_ch) if practiced_ch else 0.0
        if practiced_ch == 0:
            ch_status = "Unseen"
        elif counts["needs_review"] > 0:
            ch_status = "Needs Review"
        elif counts["unseen"] > 0:
            ch_status = "In Progress"
        elif counts["solid"] > 0:
            ch_status = "Solid"
        else:
            ch_status = "Mastered"

        rel_link = f"../{ch_insights[0]['source_file']}"
        label = ch_insights[0]["chapter_label"]
        lines.append(
            f"| [{label}]({rel_link}) | {len(ch_insights)} "
            f"| {counts['mastered']} | {counts['solid']} "
            f"| {counts['needs_review']} | {counts['unseen']} "
            f"| {avg_score:.1f} / 2.0 | {ch_status} |"
        )

    lines.extend(["", "---", "", "## Session History", ""])
    sessions_dir = quizzes_dir / "sessions"
    if not sessions:
        lines.append(
            "*No quiz sessions logged yet. Start a session to begin tracking.*"
        )
    else:
        lines.extend(
            [
                "| Session ID | Date | Questions | Score | Accuracy | Log File |",
                "| :--- | :---: | :---: | :---: | :---: | :--- |",
            ]
        )
        for sid, sdata in sorted(
            sessions.items(),
            key=lambda kv: (kv[1]["date"], kv[0]),
            reverse=True,
        ):
            s_acc = (
                (sdata["earned"] / sdata["max"] * 100.0)
                if sdata["max"] > 0
                else 0.0
            )
            log_rel = _resolve_session_log(sessions_dir, sid)
            log_cell = f"[`{sid}`]({log_rel})" if log_rel else f"`{sid}`"
            lines.append(
                f"| `{sid}` | {sdata['date']} | {sdata['count']} "
                f"| {sdata['earned']} / {sdata['max']} | {s_acc:.1f}% | {log_cell} |"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## How Quiz Practice Works",
            "",
            "1. **Antigravity Outputs Only**: Insights are indexed solely from "
            "`mythologies/*agy*/outputs/*/discussion_*.json`.",
            "2. **5 Questions Per Session**: Each quiz mixes up to 2 weak retests "
            "with unseen chapter insights, then rotates through due and random "
            "revision once everything is covered.",
            "3. **Graded Recall (0 / 1 / 2)**: Answers are graded against the "
            "chapter reflection's core insight and real-world takeaway, with an "
            "optional 1-turn follow-up probe.",
            "4. **Surface Mutation on Retests**: Weak insights are retested from "
            "a fresh angle rather than repeating the exact same question wording.",
            "5. **Local Persistent State**: History lives in "
            "`quizzes/question_history.json` with per-session logs in "
            "`quizzes/sessions/`.",
            "",
        ]
    )

    readme_path = quizzes_dir / "README.md"
    readme_path.write_text("\n".join(lines), encoding="utf-8")
    return readme_path


def cmd_status(args: argparse.Namespace) -> int:
    """Print compact JSON status of AGY chapters and insight mastery."""
    insights = discover_insights(
        args.mythologies_dir,
        mythology_filter=args.mythology,
        chapter_filter=args.chapter,
    )
    history = load_history(args.quizzes_dir)
    states = build_insight_state(insights, history)

    status_counts = {"unseen": 0, "needs_review": 0, "solid": 0, "mastered": 0}
    for ins in insights:
        status_counts[states[ins["insight_id"]]["status"]] += 1

    mythologies = sorted({ins["mythology"] for ins in insights})
    chapters = sorted(
        {ins["chapter"] for ins in insights}, key=natural_sort_key
    )
    session_ids = {
        rec.get("session_id") for rec in history if rec.get("session_id")
    }
    total_earned = sum(int(q.get("score", 0)) for q in history)
    total_max = sum(int(q.get("max_score", 2)) for q in history)
    accuracy = round((total_earned / total_max * 100.0), 1) if total_max else 0.0

    payload = {
        "agy_mythologies": mythologies,
        "chapter_count": len(chapters),
        "chapters": chapters,
        "insights": {
            "total": len(insights),
            **status_counts,
        },
        "history": {
            "total_questions_asked": len(history),
            "sessions": len(session_ids),
            "total_earned": total_earned,
            "total_max": total_max,
            "accuracy_pct": accuracy,
        },
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    """Select 5 insights for the next quiz session and print JSON plan."""
    today = args.today or datetime.date.today().isoformat()
    datetime.date.fromisoformat(today)

    insights = discover_insights(
        args.mythologies_dir,
        mythology_filter=args.mythology,
        chapter_filter=args.chapter,
    )
    history = load_history(args.quizzes_dir)
    states = build_insight_state(insights, history)
    rng = random.Random(args.seed)

    picked = plan_session_items(
        insights=insights,
        states=states,
        count=args.count,
        mode=args.mode,
        today=today,
        rng=rng,
    )
    meta = next_session_metadata(history, args.quizzes_dir, today)

    bucket_counts: dict[str, int] = defaultdict(int)
    selected_rows: list[dict[str, Any]] = []
    for slot, (ins, bucket) in enumerate(picked, 1):
        bucket_counts[bucket] += 1
        st = states[ins["insight_id"]]
        selected_rows.append(
            {
                "slot": slot,
                "bucket": bucket,
                "insight_id": ins["insight_id"],
                "mythology": ins["mythology"],
                "chapter": ins["chapter"],
                "chapter_label": ins["chapter_label"],
                "insight_index": ins["insight_index"],
                "source_file": ins["source_file"],
                "prior_attempts": st["attempts"],
                "last_score": st["latest_score"],
                "last_category": st["last_category"],
                "last_question": st["last_question"],
                "opening_question": ins["opening_question"],
                "text_en": ins["text_en"],
                "text_hi": ins["text_hi"],
            }
        )

    status_counts = {"unseen": 0, "needs_review": 0, "solid": 0, "mastered": 0}
    for ins in insights:
        status_counts[states[ins["insight_id"]]["status"]] += 1

    payload = {
        "today": today,
        "mode": args.mode,
        "next_session_id": meta["next_session_id"],
        "next_session_file": meta["next_session_file"],
        "next_question_number": meta["next_question_number"],
        "queue_summary": {
            "pool_total": len(insights),
            "pool_status": status_counts,
            "selected_count": len(selected_rows),
            "buckets": dict(bucket_counts),
        },
        "selected": selected_rows,
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    """Validate and append graded question records, then sync dashboard."""
    if args.file == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = Path(args.file).read_text(encoding="utf-8")

    try:
        raw_payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON input: {exc}") from exc

    history = load_history(args.quizzes_dir)
    new_records = _validate_records(raw_payload, history)
    history.extend(new_records)
    history_path = save_history(args.quizzes_dir, history)
    dashboard_path = sync_dashboard(args.mythologies_dir, args.quizzes_dir)

    result = {
        "recorded_ids": [r["id"] for r in new_records],
        "total_history": len(history),
        "history_path": str(history_path),
        "dashboard_path": str(dashboard_path),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    """Regenerate quizzes/README.md from current history and AGY outputs."""
    dashboard_path = sync_dashboard(args.mythologies_dir, args.quizzes_dir)
    print(
        json.dumps(
            {"dashboard_path": str(dashboard_path)},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_synthesis(args: argparse.Namespace) -> int:
    """Find top cross-chapter insight pairs via Gemini Embedding 2 index."""
    tools_dir = str(REPO_ROOT / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import gemini_embeddings as ge  # noqa: E402

    index_path = args.quizzes_dir / "insight_embeddings.json"
    out: dict[str, Any] = {"index_path": str(index_path)}
    if args.build or args.dry_run:
        out["index"] = ge.index_insights(
            args.mythologies_dir,
            index_path,
            mythology_filter=args.mythology,
            dry_run=args.dry_run,
            redo=args.redo,
        )
        if args.dry_run:
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
    pairs = ge.find_synthesis_pairs(
        index_path,
        top_k=args.top,
        min_sim=args.min_sim,
        chapter_filter=args.chapter,
    )
    out["pairs"] = pairs
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct CLI parser accepting path flags before or after subcommand."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--mythologies-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Path to mythologies root directory.",
    )
    common.add_argument(
        "--quizzes-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Path to quizzes directory.",
    )

    parser = argparse.ArgumentParser(
        description="MythologyMuse chapter insight quiz planner and state tracker."
    )
    parser.add_argument(
        "--mythologies-dir",
        type=Path,
        default=DEFAULT_MYTHOLOGIES_DIR,
        help="Path to mythologies root directory.",
    )
    parser.add_argument(
        "--quizzes-dir",
        type=Path,
        default=DEFAULT_QUIZZES_DIR,
        help="Path to quizzes directory.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser(
        "status", parents=[common], help="Print compact quiz progress summary."
    )
    p_status.add_argument("--mythology", default=None, help="Filter AGY mythology.")
    p_status.add_argument("--chapter", default=None, help="Filter chapter name.")
    p_status.set_defaults(func=cmd_status)

    p_plan = sub.add_parser(
        "plan", parents=[common], help="Select insights for a quiz session."
    )
    p_plan.add_argument("--count", type=int, default=5, help="Questions to pick.")
    p_plan.add_argument(
        "--mode",
        choices=("auto", "weak", "new", "random"),
        default="auto",
        help="Queue selection mode.",
    )
    p_plan.add_argument("--chapter", default=None, help="Filter chapter name.")
    p_plan.add_argument("--mythology", default=None, help="Filter AGY mythology.")
    p_plan.add_argument("--seed", type=int, default=None, help="Deterministic RNG seed.")
    p_plan.add_argument(
        "--today",
        default=None,
        help="Override current date (YYYY-MM-DD) for deterministic planning.",
    )
    p_plan.set_defaults(func=cmd_plan)

    p_record = sub.add_parser(
        "record", parents=[common], help="Append graded records and sync dashboard."
    )
    p_record.add_argument(
        "--file",
        required=True,
        help="Path to JSON file containing records, or '-' for stdin.",
    )
    p_record.set_defaults(func=cmd_record)

    p_sync = sub.add_parser(
        "sync", parents=[common], help="Regenerate quizzes/README.md dashboard."
    )
    p_sync.set_defaults(func=cmd_sync)

    p_syn = sub.add_parser(
        "synthesis",
        parents=[common],
        help="Find cross-chapter insight pairs using Gemini Embedding 2 vectors.",
    )
    p_syn.add_argument("--top", type=int, default=5, help="Max cross-chapter pairs to return.")
    p_syn.add_argument("--min-sim", type=float, default=0.55, help="Minimum cosine similarity.")
    p_syn.add_argument("--chapter", default=None, help="Require at least one insight matching chapter.")
    p_syn.add_argument("--mythology", default=None, help="Filter AGY mythology when indexing.")
    p_syn.add_argument("--build", action="store_true", help="Build/update insight_embeddings.json first.")
    p_syn.add_argument("--redo", action="store_true", help="Force re-embedding all insights with --build.")
    p_syn.add_argument("--dry-run", action="store_true", help="Estimate embedding cost without API calls.")
    p_syn.set_defaults(func=cmd_synthesis)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
