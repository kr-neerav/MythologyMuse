#!/usr/bin/env python3
"""Helper CLI for the MythologyMuse `flow-loop-prompts` workspace skill.

Subcommands:
    inspect  Summarize a chapter's unique finalized slides, EN/HI hold times,
             loop counts at 8s, emotion tags, and recommended motion tiers.
    render   Validate `flow_loop_prompts_<chapter>.md` against `av_mapping` and
             render the 1-click `flow_loop_sheet_<chapter>.html` copy sheet.

Stdlib only (optional Pillow for image dimension probing).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

CLIP_S_DEFAULT = 8
ULTRA_CALM_THRESHOLD_S = 45.0
TAG_RE = re.compile(r"<([a-zA-Z_-]+)>")


def find_repo_root(start: Path) -> Path:
    cur = start.resolve()
    for p in (cur, *cur.parents):
        if (p / "mythologies").is_dir():
            return p
    return Path.cwd().resolve()


def resolve_chapter_dir(
    chapter_dir: str | None,
    chapter: str | None,
    mythology: str | None,
) -> Path:
    if chapter_dir:
        p = Path(chapter_dir).expanduser().resolve()
        if not p.is_dir():
            raise SystemExit(f"error: chapter dir not found: {p}")
        return p
    if not chapter:
        raise SystemExit("error: pass either --chapter-dir or --chapter")
    repo_root = find_repo_root(Path(__file__).parent)
    if mythology:
        m = Path(mythology)
        if not m.is_absolute():
            m = repo_root / m
        p = (m / "outputs" / chapter).resolve()
        if not p.is_dir():
            raise SystemExit(f"error: chapter dir not found: {p}")
        return p
    matches = sorted(
        d.resolve()
        for d in (repo_root / "mythologies").glob(f"*/outputs/{chapter}")
        if d.is_dir()
    )
    if not matches:
        raise SystemExit(
            f"error: chapter {chapter!r} not found under mythologies/*/outputs/"
        )
    if len(matches) > 1:
        listed = ", ".join(str(m) for m in matches)
        raise SystemExit(
            f"error: chapter {chapter!r} exists in multiple mythologies "
            f"({listed}); pass --mythology or --chapter-dir"
        )
    return matches[0]


def probe_image_size(path: Path) -> list[int] | None:
    if not path.is_file():
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            return [int(im.size[0]), int(im.size[1])]
    except OSError:
        return None


def strip_tags(text: str) -> str:
    return TAG_RE.sub("", text or "").strip()


def extract_emotions(text: str) -> list[str]:
    found: list[str] = []
    for m in TAG_RE.finditer(text or ""):
        tag = m.group(1).lower()
        if tag not in found:
            found.append(tag)
    return found


def load_chapter_slides(chapter_dir: Path, clip_s: int = CLIP_S_DEFAULT) -> dict:
    chapter = chapter_dir.name
    av_path = chapter_dir / f"av_mapping_{chapter}.json"
    if not av_path.is_file():
        raise SystemExit(f"error: missing {av_path}")
    try:
        av_data = json.loads(av_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise SystemExit(f"error: unreadable {av_path.name}: {exc}")

    script: list[dict] = []
    script_path = chapter_dir / f"script_{chapter}.json"
    if script_path.is_file():
        try:
            raw = json.loads(script_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                script = raw
        except (json.JSONDecodeError, OSError):
            script = []

    board_by_slide: dict[int, dict] = {}
    board_path = chapter_dir / f"comic_storyboard_{chapter}.json"
    if board_path.is_file():
        try:
            raw = json.loads(board_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and isinstance(item.get("slide"), int):
                        board_by_slide[item["slide"]] = item
        except (json.JSONDecodeError, OSError):
            board_by_slide = {}

    order: list[int] = []
    by_slide: dict[int, dict] = {}
    en_total_chapter = 0.0
    hi_total_chapter = 0.0

    for chunk in av_data.get("chunks") or []:
        c_num = chunk.get("chunk")
        kind = chunk.get("kind") or "narration"
        s_idx = chunk.get("script_index")
        seg_script = (
            script[s_idx]
            if isinstance(s_idx, int) and 0 <= s_idx < len(script)
            else {}
        )
        raw_en = seg_script.get("text_en") or ""
        raw_hi = seg_script.get("text") or ""
        emotions = extract_emotions(raw_en or raw_hi) or ["narrative"]
        clean_en = strip_tags(raw_en)

        audio_block = chunk.get("audio") or {}
        chunk_en = float((audio_block.get("en") or {}).get("duration_s") or 0.0)
        chunk_hi = float((audio_block.get("hi") or {}).get("duration_s") or 0.0)
        en_total_chapter += chunk_en
        hi_total_chapter += chunk_hi

        panels = chunk.get("panels") or []
        if not panels:
            imgs = chunk.get("images") or []
            s_nums = chunk.get("slides") or []
            n = max(len(imgs), len(s_nums), 1)
            for idx, img in enumerate(imgs):
                s_num = s_nums[idx] if idx < len(s_nums) else idx + 1
                panels.append({
                    "slide": s_num,
                    "image": img,
                    "title": f"Slide {s_num}",
                    "share": 1.0 / n,
                })

        for panel in panels:
            s_num = panel.get("slide")
            img_rel = panel.get("image") or ""
            if not isinstance(s_num, int):
                m = re.search(r"slide_(\d+)", img_rel)
                s_num = int(m.group(1)) if m else len(order) + 1
            if not img_rel:
                img_rel = f"studio_images/slide_{s_num:02d}_final.jpg"

            share = panel.get("share")
            share_f = float(share) if isinstance(share, (int, float)) and share > 0 else (1.0 / max(1, len(panels)))
            p_en = float((panel.get("en") or {}).get("duration_s") or (chunk_en * share_f))
            p_hi = float((panel.get("hi") or {}).get("duration_s") or (chunk_hi * share_f))

            if s_num not in by_slide:
                order.append(s_num)
                b_info = board_by_slide.get(s_num) or {}
                img_abs = chapter_dir / img_rel
                by_slide[s_num] = {
                    "slide": s_num,
                    "title": panel.get("title") or b_info.get("title") or f"Slide {s_num}",
                    "type": panel.get("type") or b_info.get("type") or "scene",
                    "image": img_rel,
                    "image_exists": img_abs.is_file(),
                    "image_size": probe_image_size(img_abs),
                    "save_as": f"studio_videos/slide_{s_num:02d}.mp4",
                    "kinds": [],
                    "chunks": [],
                    "en_hold_s": 0.0,
                    "hi_hold_s": 0.0,
                    "en_max_chunk_s": 0.0,
                    "hi_max_chunk_s": 0.0,
                    "emotions": [],
                    "narration_snippets_en": [],
                }
            rec = by_slide[s_num]
            if kind not in rec["kinds"]:
                rec["kinds"].append(kind)
            if c_num is not None and c_num not in rec["chunks"]:
                rec["chunks"].append(c_num)
            rec["en_hold_s"] = round(rec["en_hold_s"] + p_en, 2)
            rec["hi_hold_s"] = round(rec["hi_hold_s"] + p_hi, 2)
            rec["en_max_chunk_s"] = round(max(rec["en_max_chunk_s"], p_en), 2)
            rec["hi_max_chunk_s"] = round(max(rec["hi_max_chunk_s"], p_hi), 2)
            for em in emotions:
                if em not in rec["emotions"]:
                    rec["emotions"].append(em)
            if clean_en and clean_en not in rec["narration_snippets_en"]:
                rec["narration_snippets_en"].append(clean_en)

    slides_out: list[dict] = []
    missing_images: list[str] = []
    for s_num in order:
        rec = by_slide[s_num]
        if not rec["image_exists"]:
            missing_images.append(rec["image"])
        max_hold = max(rec["en_hold_s"], rec["hi_hold_s"])
        is_discussion = "discussion" in rec["kinds"] or rec["type"] == "insight"
        tier = "ultra-calm" if (is_discussion or max_hold > ULTRA_CALM_THRESHOLD_S) else "ambient"
        joined = " ".join(rec.pop("narration_snippets_en"))
        summary = joined[:260].rstrip() + ("..." if len(joined) > 260 else "")
        rec["clip_s"] = clip_s
        rec["en_loops"] = round(rec["en_hold_s"] / clip_s, 1) if rec["en_hold_s"] else 0.0
        rec["hi_loops"] = round(rec["hi_hold_s"] / clip_s, 1) if rec["hi_hold_s"] else 0.0
        rec["motion_tier"] = tier
        rec["narration_summary_en"] = summary
        slides_out.append(rec)

    return {
        "chapter": chapter,
        "chapter_dir": str(chapter_dir),
        "unique_slides": len(slides_out),
        "en_total_s": round(en_total_chapter, 1),
        "hi_total_s": round(hi_total_chapter, 1),
        "clip_s": clip_s,
        "missing_images": missing_images,
        "slides": slides_out,
    }


def cmd_inspect(args: argparse.Namespace) -> int:
    chapter_dir = resolve_chapter_dir(args.chapter_dir, args.chapter, args.mythology)
    info = load_chapter_slides(chapter_dir, clip_s=args.clip_s)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def parse_prompt_markdown(md_text: str) -> list[dict]:
    sections = re.split(r"\n(?=## Slide \d+\s*[-:])", md_text)
    parsed: list[dict] = []
    for sec in sections:
        first_line = sec.splitlines()[0].strip() if sec.splitlines() else ""
        m_head = re.match(r"^## Slide (\d+)\s*[-:]\s*(.+)$", first_line)
        if not m_head:
            continue
        num = int(m_head.group(1))
        raw_title = m_head.group(2).strip()
        title = re.sub(r"\s*\*?\([^)]*Ultra-Calm[^)]*\)\*?\s*$", "", raw_title, flags=re.I).strip()

        m_img = re.search(r"\*\*Image[^:]*:\*\*\s*`([^`]+)`", sec)
        m_out = re.search(r"\*\*Save Output As:\*\*\s*`([^`]+)`", sec)
        m_dur = re.search(r"\*\*Duration:\*\*\s*`([^`]+)`(?:\s*\(([^)]+)\))?", sec)
        m_mood = re.search(r"\*\*(?:Narration|Discussion)?\s*Mood:\*\*\s*(.+)", sec)
        m_text_risk = re.search(r"\*\*Text Risk:\*\*\s*(.+)", sec, flags=re.I)
        m_prompt = re.search(r"```text\s*\n(.*?)\n```", sec, flags=re.S)

        parsed.append({
            "slide": num,
            "title": title,
            "raw_title": raw_title,
            "image": m_img.group(1).strip() if m_img else "",
            "save_as": m_out.group(1).strip() if m_out else f"studio_videos/slide_{num:02d}.mp4",
            "duration": m_dur.group(1).strip() if m_dur else f"{CLIP_S_DEFAULT}s",
            "timing_note": m_dur.group(2).strip() if (m_dur and m_dur.group(2)) else "",
            "mood": m_mood.group(1).strip() if m_mood else "",
            "text_risk": m_text_risk.group(1).strip() if m_text_risk else "",
            "prompt": m_prompt.group(1).strip() if m_prompt else "",
        })
    return parsed


def render_html_sheet(chapter: str, meta: dict, items: list[dict]) -> str:
    by_slide_meta = {s["slide"]: s for s in meta["slides"]}
    safe_chapter = html.escape(chapter)
    ns = re.sub(r"[^a-zA-Z0-9_]", "_", chapter)
    en_total = meta["en_total_s"]
    hi_total = meta["hi_total_s"]
    clip_s = meta["clip_s"]

    cards_html: list[str] = []
    for item in items:
        num = item["slide"]
        smeta = by_slide_meta.get(num, {})
        img = item["image"] or smeta.get("image", f"studio_images/slide_{num:02d}_final.jpg")
        save_as = item["save_as"] or f"studio_videos/slide_{num:02d}.mp4"
        dur = item["duration"] or f"{clip_s}s"
        tier = smeta.get("motion_tier")
        if not tier:
            tier = "ultra-calm" if "ultra-calm" in item["raw_title"].lower() else "ambient"

        if tier == "ultra-calm":
            is_disc = "discussion" in (smeta.get("kinds") or [])
            tier_label = "Discussion - Ultra-Calm Cinemagraph" if is_disc else "Long Hold - Ultra-Calm Cinemagraph"
            tier_cls = "tier-disc"
        else:
            tier_label = "Narration - Living Illustration"
            tier_cls = "tier-narr"

        timing_str = item["timing_note"]
        if not timing_str and smeta:
            timing_str = (
                f"EN {smeta['en_hold_s']:.1f}s / HI {smeta['hi_hold_s']:.1f}s "
                f"-> ~{smeta['en_loops']:.1f}-{smeta['hi_loops']:.1f} loops"
            )
        meta_parts = [p for p in (timing_str, item["mood"]) if p]
        meta_line = " | ".join(meta_parts)

        risk_badge = ""
        risk_note = ""
        if item["text_risk"] and not item["text_risk"].lower().startswith("no"):
            risk_badge = '<span class="badge tier-warn">Text Warp Risk</span>'
            risk_note = f'<div class="warn-line"><strong>Text Risk:</strong> {html.escape(item["text_risk"])}</div>'

        cid = f"{ns}_slide_{num:02d}"
        cards_html.append(f"""
    <div class="card" id="{cid}">
      <div class="thumb">
        <a href="{html.escape(img)}" target="_blank"><img src="{html.escape(img)}" alt="Slide {num:02d}" loading="lazy"></a>
        <div class="file-row"><strong>Start &amp; End Frame:</strong> <code>{html.escape(img)}</code></div>
        <div class="file-row"><strong>Save As:</strong> <code>{html.escape(save_as)}</code></div>
      </div>
      <div class="body">
        <div class="badges">
          <span class="badge slide-b">Slide {num:02d}</span>
          <span class="badge dur-b">Flow: {html.escape(dur)} (16:9)</span>
          <span class="badge {tier_cls}">{tier_label}</span>
          {risk_badge}
          <label class="done-box"><input type="checkbox" onchange="toggleDone('{cid}', this.checked)"> Generated</label>
        </div>
        <h2>{html.escape(item['title'])}</h2>
        <div class="meta">{html.escape(meta_line)}</div>
        {risk_note}
        <div class="prompt-row">
          <textarea id="p_{cid}" readonly>{html.escape(item['prompt'])}</textarea>
          <button type="button" class="copy-btn" onclick="copyText('p_{cid}', this)">Copy Prompt</button>
        </div>
      </div>
    </div>""")

    total = len(items)
    first_s = items[0]["slide"] if items else 1
    last_s = items[-1]["slide"] if items else total
    runtime_line = (
        f"One {total}-clip set drives both EN ({en_total:.0f}s) and HI ({hi_total:.0f}s)."
        if (en_total > 0 or hi_total > 0)
        else f"{total} unique looping clips."
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Google Flow Seamless Loop Sheet - {safe_chapter}</title>
<style>
  :root {{
    --bg: #0f141c; --panel: #18202c; --card: #1d2736; --border: #2e3d52;
    --text: #e6edf3; --muted: #9fb0c3; --accent: #38bdf8; --green: #22c55e; --amber: #f59e0b; --red: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px 32px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; line-height: 1.5;
  }}
  header {{
    max-width: 1240px; margin: 0 auto 24px auto; padding: 20px 24px;
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap;
  }}
  header h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
  header p {{ margin: 4px 0; color: var(--muted); font-size: 14px; }}
  .progress-pill {{
    background: #132238; border: 1px solid var(--border); border-radius: 999px;
    padding: 8px 16px; font-size: 13px; font-weight: 600; color: var(--accent); white-space: nowrap;
  }}
  .wrap {{ max-width: 1240px; margin: 0 auto; }}
  .card {{
    display: grid; grid-template-columns: 320px 1fr; gap: 20px;
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 16px; margin-bottom: 16px; transition: opacity .2s, border-color .2s;
  }}
  .card.done {{ opacity: 0.55; border-color: var(--green); }}
  .thumb img {{ width: 100%; border-radius: 8px; display: block; border: 1px solid var(--border); }}
  .file-row {{ font-size: 12px; color: var(--muted); margin-top: 6px; word-break: break-all; }}
  .file-row code {{ color: var(--amber); }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 8px; }}
  .badge {{ font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px; }}
  .slide-b {{ background: #1d4ed8; color: #fff; }}
  .dur-b {{ background: #334155; color: #fff; }}
  .tier-narr {{ background: #0f766e; color: #fff; }}
  .tier-disc {{ background: #6d28d9; color: #ede9fe; }}
  .tier-warn {{ background: #b45309; color: #fef3c7; }}
  .done-box {{ margin-left: auto; font-size: 13px; color: var(--muted); cursor: pointer; }}
  h2 {{ margin: 0 0 4px 0; font-size: 17px; color: var(--accent); }}
  .meta {{ font-size: 12.5px; color: var(--muted); margin-bottom: 8px; }}
  .warn-line {{
    font-size: 12.5px; color: #fde68a; background: rgba(180, 83, 9, 0.22);
    border-left: 3px solid var(--amber); padding: 6px 10px; border-radius: 4px; margin-bottom: 10px;
  }}
  .prompt-row {{ display: flex; gap: 10px; align-items: stretch; }}
  textarea {{
    flex: 1; min-height: 122px; resize: vertical; background: #0b0f17; color: #f8fafc;
    border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; line-height: 1.48;
  }}
  .copy-btn {{
    background: var(--green); color: #052e16; font-weight: 700; border: none;
    border-radius: 8px; padding: 0 18px; cursor: pointer; font-size: 13px; white-space: nowrap;
  }}
  .copy-btn:hover {{ filter: brightness(1.1); }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Google Flow Seamless Loop Sheet: {safe_chapter} ({total} Slides)</h1>
    <p><strong>Mode:</strong> Video &rarr; Frames to Video | <strong>Start Frame = End Frame:</strong> same slide image in both slots | <strong>Duration:</strong> {clip_s}s | <strong>Aspect:</strong> 16:9</p>
    <p>Save exported MP4s to <code>studio_videos/slide_{first_s:02d}.mp4</code> .. <code>studio_videos/slide_{last_s:02d}.mp4</code>. {runtime_line}</p>
  </div>
  <div class="progress-pill" id="prog">0 / {total} generated</div>
</header>
<div class="wrap">
{"".join(cards_html)}
</div>
<script>
const TOTAL = {total};
function updateProgress() {{
  const done = document.querySelectorAll(".card.done").length;
  const el = document.getElementById("prog");
  if (el) el.textContent = done + " / " + TOTAL + " generated";
}}
function copyText(id, btn) {{
  const el = document.getElementById(id);
  navigator.clipboard.writeText(el.value).then(() => {{
    const orig = btn.textContent;
    btn.textContent = "Copied!";
    setTimeout(() => {{ btn.textContent = orig; }}, 1400);
  }});
}}
function toggleDone(id, checked) {{
  const el = document.getElementById(id);
  if (el) el.classList.toggle("done", checked);
  try {{ localStorage.setItem("flow_loop_" + id, checked ? "1" : "0"); }} catch (e) {{}}
  updateProgress();
}}
window.addEventListener("DOMContentLoaded", () => {{
  document.querySelectorAll(".card").forEach(c => {{
    try {{
      if (localStorage.getItem("flow_loop_" + c.id) === "1") {{
        c.classList.add("done");
        const cb = c.querySelector("input[type=checkbox]");
        if (cb) cb.checked = true;
      }}
    }} catch (e) {{}}
  }});
  updateProgress();
}});
</script>
</body>
</html>
"""


def cmd_render(args: argparse.Namespace) -> int:
    chapter_dir = resolve_chapter_dir(args.chapter_dir, args.chapter, args.mythology)
    chapter = chapter_dir.name
    meta = load_chapter_slides(chapter_dir, clip_s=args.clip_s)

    md_path = (
        Path(args.md).expanduser().resolve()
        if args.md
        else chapter_dir / f"flow_loop_prompts_{chapter}.md"
    )
    if not md_path.is_file():
        print(f"error: prompt markdown not found: {md_path}", file=sys.stderr)
        return 1

    items = parse_prompt_markdown(md_path.read_text(encoding="utf-8"))
    errors: list[str] = []

    seen: set[int] = set()
    for item in items:
        s_num = item["slide"]
        if s_num in seen:
            errors.append(f"duplicate section for Slide {s_num:02d}")
        seen.add(s_num)
        if not item["image"]:
            errors.append(f"Slide {s_num:02d}: missing Image path line")
        elif not (chapter_dir / item["image"]).is_file():
            errors.append(f"Slide {s_num:02d}: image file not found on disk: {item['image']}")
        if len(item["prompt"]) < 40:
            errors.append(f"Slide {s_num:02d}: prompt missing or too short ({len(item['prompt'])} chars)")
        if "TODO" in item["prompt"] or "<" in item["prompt"]:
            errors.append(f"Slide {s_num:02d}: prompt contains placeholder token (TODO or '<')")

    expected_slides = [s["slide"] for s in meta["slides"]]
    missing = [s for s in expected_slides if s not in seen]
    extra = [s for s in sorted(seen) if s not in set(expected_slides)]
    if missing:
        errors.append(f"missing slide sections vs av_mapping: {missing}")
    if extra:
        errors.append(f"extra slide sections not in av_mapping: {extra}")

    if errors:
        for err in errors:
            print(f"! validation: {err}", file=sys.stderr)
        return 1

    out_path = (
        Path(args.out).expanduser().resolve()
        if args.out
        else chapter_dir / f"flow_loop_sheet_{chapter}.html"
    )
    out_path.write_text(render_html_sheet(chapter, meta, items), encoding="utf-8")
    print(
        f"OK: validated {len(items)} slides for {chapter} "
        f"and wrote {out_path}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Inspect chapter slides and render Google Flow seamless loop sheets."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name, fn in (("inspect", cmd_inspect), ("render", cmd_render)):
        p = sub.add_parser(name)
        p.add_argument("--chapter-dir", help="Absolute or relative path to outputs/<chapter>")
        p.add_argument("--chapter", help="Canonical chapter ID (e.g. Book_1_Bala_Kanda_Chapter_1)")
        p.add_argument("--mythology", help="Mythology root (e.g. mythologies/ramayana_dutt_agy_bench)")
        p.add_argument("--clip-s", type=int, default=CLIP_S_DEFAULT, help="Flow clip duration in seconds (default 8)")
        if name == "render":
            p.add_argument("--md", help="Override input Markdown path")
            p.add_argument("--out", help="Override output HTML path")
        p.set_defaults(func=fn)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
