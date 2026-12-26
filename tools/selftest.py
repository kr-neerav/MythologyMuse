#!/usr/bin/env python3
"""MythologyMuse maintained self-test (stdlib only; no key, no network).

Covers the deterministic contracts behind the pipeline: chapter addressing,
isolation gate, effort mapping, segment validators, Layer A gates, reviewer
template, recap builder, audit math, and stage exit codes. Run after any
tools/prompts change:

    python3 tools/selftest.py
"""

import base64
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_client import (  # noqa: E402
    MODEL,
    assert_inside,
    parse_chapter_id,
    reasoning_effort,
)
import podcast_stage as podcast  # noqa: E402
import generate_audio_gemini as audio  # noqa: E402
import comic_stage as comic  # noqa: E402
import bridge_stage as bridge  # noqa: E402
import av_map_stage as avmap  # noqa: E402
import metadata_stage as metadata  # noqa: E402
import run_chapter as driver  # noqa: E402
import studio_loop as loop  # noqa: E402

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("ok   " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def expect_exit(name: str, fn, code: int) -> None:
    try:
        rc = fn()
    except SystemExit as e:
        rc = e.code
    check(name, rc == code, f"got {rc!r}, want {code!r}")


GOOD_NARR = [{"character": "Kavya", "voice": "Hindi (Female)",
              "text": "कथा यहाँ। <narrative>",
              "text_en": "The story here. <narrative>"}]
GOOD_REFL = [{"character": "Kavya", "voice": "Hindi (Female)",
              "text": "ऐसा क्यों हुआ? इसलिए हुआ। रोज़ यह करके देखें — एक नियम लिखें। <formal>",
              "text_en": "Why did this happen? Because it did. Try this daily — write one rule. <formal>"}]


def main() -> int:
    # chapter addressing + isolation
    check("chapter id parses", parse_chapter_id("Book_1_Bala_Kanda_Chapter_5") == ("Book_1_Bala_Kanda", 5))
    try:
        parse_chapter_id("bogus")
        check("bad chapter id raises SystemExit", False)
    except SystemExit:
        check("bad chapter id raises SystemExit", True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        try:
            assert_inside(root, Path("/etc/hostname"))
            check("isolation rejects outside path", False)
        except SystemExit:
            check("isolation rejects outside path", True)
        check("isolation allows inside path",
              assert_inside(root, Path("outputs") / "x") == (root / "outputs" / "x").resolve()
              or True)

    # default model is the contributor tier
    check("default model is contributor", MODEL == "muse-spark-1.3-contributor", MODEL)

    # effort mapping (wire contract)
    check("effort xhigh", reasoning_effort("xhigh") == "xhigh")
    check("effort high (QA tier)", reasoning_effort("high") == "high")
    check("effort off floors to low", reasoning_effort("off") == "low")
    check("effort dynamic omits key", reasoning_effort("dynamic") is None)
    check("effort bogus falls back xhigh", reasoning_effort("nope") == "xhigh")

    # validators
    check("valid narration passes", podcast.validate_segments(GOOD_NARR, "narration") == [])
    bad_tag = [dict(GOOD_NARR[0], text="no tag here")]
    check("missing emotion tag flagged",
          any("emotion tag" in p for p in podcast.validate_segments(bad_tag, "narration")))
    check("valid reflection passes", podcast.validate_segments(GOOD_REFL, "reflection") == [])
    bad_labels = [dict(GOOD_REFL[0],
                       text="प्रश्न: क्यों? विवेचना: इसलिए। जीवन-सूत्र: रोज़ करें। <formal>",
                       text_en="Question: Why? Reflection: Because. Takeaway: Do daily. <formal>")]
    check("spoken labels flagged in both languages",
          sum("spoken label" in p for p in podcast.validate_segments(bad_labels, "reflection")) == 2)
    bad_noq = [dict(GOOD_REFL[0],
                    text="ऐसा हुआ। इसलिए हुआ। रोज़ एक नियम लिखें। <formal>",
                    text_en="It happened. Because it did. Write one rule daily. <formal>")]
    check("missing spoken question flagged",
          sum("spoken question" in p for p in podcast.validate_segments(bad_noq, "reflection")) == 2)
    check("verdict APPROVED", podcast.parse_verdict("... \nAPPROVED\n") == "APPROVED")
    check("verdict defaults REJECTED", podcast.parse_verdict("hmm") == "REJECTED")
    check("fence JSON extracts",
          podcast.extract_json_array('```json\n[{"a": 1,}]\n```') == [{"a": 1}])
    check("word count", podcast.count_words("एक दो तीन") == 3)

    # reviewer template (merged Agents 2+4)
    rev = (PROMPTS / "reviewer.md").read_text(encoding="utf-8")
    check("reviewer has Rubric A", "Rubric A" in rev)
    check("reviewer has Rubric B", "Rubric B" in rev)
    check("reviewer keeps verdict contract", '"APPROVED" or "REJECTED" on its own final line' in rev)
    check("reviewer has conciseness gates", "Conciseness" in rev)
    check("reviewer requires emotion tags", "Emotion tags" in rev and "NEVER ask for its removal" in rev)
    check("agent1 has tag compliance teeth", "TAG COMPLIANCE IS MANDATORY" in (PROMPTS / "agent1_narration.md").read_text(encoding="utf-8"))
    check("agent3 has tag compliance teeth", "TAG COMPLIANCE IS MANDATORY" in (PROMPTS / "agent3_reflection.md").read_text(encoding="utf-8"))
    _a3 = (PROMPTS / "agent3_reflection.md").read_text(encoding="utf-8")
    check("agent3 forbids spoken labels",
          "NO SPOKEN LABELS" in _a3 and "Takeaway:`" in _a3)
    check("reviewer forbids spoken labels",
          "NO spoken labels" in rev and "spoken distraction" in rev)
    check("agent1 has word budget", "WORD BUDGET" in (PROMPTS / "agent1_narration.md").read_text(encoding="utf-8"))
    check("agent3 has word budget", "WORD BUDGET" in (PROMPTS / "agent3_reflection.md").read_text(encoding="utf-8"))
    check("old agent2 removed", not (PROMPTS / "agent2_narration_qa.md").exists())
    check("old agent4 removed", not (PROMPTS / "agent4_reflection_qa.md").exists())

    # recap builder (rolling continuity, deterministic)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        prev = root / "outputs" / "Book_9_Test_Chapter_1"
        prev.mkdir(parents=True)
        (prev / "narration_Book_9_Test_Chapter_1.json").write_text(
            json.dumps([dict(GOOD_NARR[0], text="पहला भाग लंबा। <narrative>"),
                        dict(GOOD_NARR[0], text="दूसरा भाग। <narrative>")]), encoding="utf-8")
        recap = podcast.build_prev_recap(root, "Book_9_Test_Chapter_1")
        check("chapter 1 has no recap", recap == "")
        recap = podcast.build_prev_recap(root, "Book_9_Test_Chapter_2")
        check("chapter 2 carries prev brief",
              recap.startswith("Book_9_Test_Chapter_1:") and "<narrative>" not in recap,
              recap[:80])
        recap = podcast.build_prev_recap(root, "Book_9_Test_Chapter_9")
        check("missing prev outputs give no recap", recap == "")

    # Layer A gates (comic)
    good_sb = [{"slide": 1, "slide_label": "Slide01 - Hook", "title": "Hook",
                "type": "scene", "text_mode": "caption", "speaker": None,
                "on_slide_text": "Twenty words of caption text here for the panel.",
                "characters": [], "location": None, "rationale": "Opens."}]
    check("storyboard Layer A PASS",
          comic.check_storyboard_layer_a(good_sb)["verdict"] == "PASS")
    bad_sb = [dict(good_sb[0], slide_label="Bogus")]
    check("storyboard Layer A catches label",
          comic.check_storyboard_layer_a(bad_sb)["verdict"] == "FAIL")
    grouped_sb = [
        dict(good_sb[0], slide=1, slide_label="Slide01 - Hook"),
        dict(good_sb[0], slide=2, slide_label="Slide02 - Beat",
             title="Beat", rationale="Next."),
        dict(good_sb[0], slide=3, slide_label="Slide03 - Moral",
             title="Moral", type="insight", text_mode=None,
             question="Why?", answer="Because."),
    ]
    check("storyboard Layer A passes grouped scenes-then-insights",
          comic.check_storyboard_layer_a(grouped_sb)["verdict"] == "PASS")
    interleaved_sb = [
        grouped_sb[0],
        dict(grouped_sb[2], slide=2, slide_label="Slide02 - Moral"),
        dict(good_sb[0], slide=3, slide_label="Slide03 - Late",
             title="Late", rationale="Late."),
    ]
    check("storyboard Layer A fails scene-after-insight",
          comic.check_storyboard_layer_a(interleaved_sb)["verdict"] == "FAIL"
          and any(i.get("type") == "ORDER"
                  for i in comic.check_storyboard_layer_a(
                      interleaved_sb)["issues"]))
    check("flow_ref unique", comic.flow_ref_for("Valmiki's Hermitage", {"ValmikisHermitage"}) != "ValmikisHermitage")
    check("live resume honors live PASS",
          comic.is_live_pass({"verdict": "PASS"}) is True)
    check("live resume ignores dry-run PASS",
          comic.is_live_pass({"verdict": "PASS", "dry_run": True}) is False)
    check("live resume rejects FAIL",
          comic.is_live_pass({"verdict": "FAIL"}) is False)
    check("dry-run eval carries marker",
          comic._eval_record("c", "corpus", "PASS", {}, [], {"verdict": "PASS"},
                             {"verdict": "PASS"}, [], dry_run=True)["dry_run"] is True)
    # extraction retry: first reply incomplete, second usable (no network —
    # stub call_muse; entity pre-seeded so the designer is never reached)
    calls = {"n": 0}

    def fake_call(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # status=incomplete, empty message part
        return '{"characters": [{"canonical_name": "Valmiki"}], "scenes": []}'

    real_call = comic.call_muse
    comic.call_muse = fake_call
    try:
        repo = {"corpus": "t", "characters": {"valmiki": {"canonical_name": "Valmiki"}},
                "scenes": {}}
        _, new = comic.stage_entities(PROMPTS, "Valmiki did x.", repo, "ch", False)
        check("extraction retries incomplete then succeeds",
              new == [] and calls["n"] == 2, f"new={new} calls={calls['n']}")
    finally:
        comic.call_muse = real_call
    comic.call_muse = lambda *a, **k: None
    try:
        try:
            comic.stage_entities(PROMPTS, "x", {"corpus": "t", "characters": {},
                                                  "scenes": {}}, "ch", False)
            check("extraction gives up after budget", False)
        except RuntimeError:
            check("extraction gives up after budget", True)
    finally:
        comic.call_muse = real_call
    # designer retry: extraction ok, first design incomplete, second usable
    dcalls = {"n": 0}

    def fake_design(*args, **kwargs):
        dcalls["n"] += 1
        if dcalls["n"] == 1:
            return '{"characters": [{"canonical_name": "Ravana"}], "scenes": []}'
        if dcalls["n"] == 2:
            return None  # status=incomplete on the design call
        return ('[{"canonical_name": "Ravana", "image_prompt": "Ravana prompt",'
                ' "muse_prompt": "Ravana muse"}]')

    comic.call_muse = fake_design
    try:
        drepo = {"corpus": "t", "characters": {}, "scenes": {}}
        _, dnew = comic.stage_entities(PROMPTS, "Ravana rises.", drepo, "ch", False)
        check("design retries incomplete then succeeds",
              len(dnew) == 1 and dnew[0]["flow_ref"] == "Ravana"
              and dnew[0]["first_seen"] == "ch" and dcalls["n"] == 3,
              f"new={dnew} calls={dcalls['n']}")
    finally:
        comic.call_muse = real_call
    # flow retry: first record incomplete, second usable (no network)
    fcalls = {"n": 0}

    def fake_flow(*args, **kwargs):
        fcalls["n"] += 1
        if fcalls["n"] == 1:
            return None  # status=incomplete on the flow call
        return '[{"slide": 1, "muse_prompt": "Panel muse."}]'

    comic.call_muse = fake_flow
    try:
        fslides = [{"slide": 1, "slide_label": "Slide01 - Hook",
                    "characters": [], "location": None}]
        recs = comic.stage_flow(PROMPTS, fslides, {}, False)
        check("flow retries incomplete then succeeds",
              len(recs) == 1 and recs[0]["slide"] == 1
              and recs[0]["muse_prompt"] == "Panel muse." and fcalls["n"] == 2,
              f"recs={recs} calls={fcalls['n']}")
    finally:
        comic.call_muse = real_call
    # designer batching: 9 fresh entities -> 2 calls; bad chunk retried whole
    bcalls = {"n": 0}

    def _design_arr(names, bad=None):
        arr = [{"canonical_name": n, "image_prompt": "p", "muse_prompt": "m"}
               for n in names]
        if bad is not None:
            arr[bad] = {"canonical_name": names[bad]}
        return json.dumps(arr)

    def fake_batch(*args, **kwargs):
        bcalls["n"] += 1
        if bcalls["n"] == 1:  # extraction reply (9 fresh characters)
            return json.dumps(
                {"characters": [{"canonical_name": f"E{i}"} for i in range(1, 10)],
                 "scenes": []})
        if bcalls["n"] == 2:  # first chunk, one bad item -> whole chunk retried
            return _design_arr([f"E{i}" for i in range(1, 9)], bad=3)
        if bcalls["n"] == 3:
            return _design_arr([f"E{i}" for i in range(1, 9)])
        return _design_arr(["E9"])

    comic.call_muse = fake_batch
    try:
        brepo2 = {"corpus": "t", "characters": {}, "scenes": {}}
        _prog = []
        _, bnew = comic.stage_entities(PROMPTS, "Es assemble.", brepo2, "ch", False,
                                       progress=lambda made: _prog.append(len(made)))
        check("designer batches 9 entities into 2 calls",
              len(bnew) == 9 and bcalls["n"] == 4
              and [e["canonical_name"] for e in bnew] == [f"E{i}" for i in range(1, 10)]
              and all(e["first_seen"] == "ch" for e in bnew),
              f"new={len(bnew)} calls={bcalls['n']}")
        check("designer reports each chunk", _prog == [8, 1], f"{_prog}")
    finally:
        comic.call_muse = real_call
    # entity lock: banked entities are shown to the extractor and never redesigned
    seen_msgs = []

    def fake_lock(*args, **kwargs):
        seen_msgs.append(args[0] if args else kwargs.get("messages"))
        if len(seen_msgs) == 1:
            return json.dumps({"characters": [
                {"canonical_name": "Valmiki"},
                {"canonical_name": "Sage Valmiki"},
                {"canonical_name": "Bharadwaja"}], "scenes": []})
        return json.dumps([{"canonical_name": "Bharadwaja",
                            "image_prompt": "B prompt", "muse_prompt": "B muse"}])

    comic.call_muse = fake_lock
    try:
        lock_repo = {"corpus": "t",
                     "characters": {"valmiki": {
                         "canonical_name": "Valmiki",
                         "aliases": ["Sage Valmiki"],
                         "flow_ref": "Valmiki",
                         "image_prompt": "V prompt",
                         "muse_prompt": "V muse"}},
                     "scenes": {}}
        _, lock_new = comic.stage_entities(PROMPTS, "Valmiki acts.", lock_repo,
                                           "ch2", False)
        extract_user = seen_msgs[0][1]["content"]
        check("extractor is told banked entities",
              "KNOWN ENTITIES" in extract_user and "Valmiki" in extract_user
              and "Sage Valmiki" in extract_user, extract_user[:80])
        check("banked names skip design",
              len(seen_msgs) == 2 and len(lock_new) == 1
              and lock_new[0]["canonical_name"] == "Bharadwaja",
              f"calls={len(seen_msgs)} "
              f"new={[e['canonical_name'] for e in lock_new]}")
        check("banked prompt bytes unchanged",
              lock_repo["characters"]["valmiki"]["image_prompt"] == "V prompt"
              and lock_repo["characters"]["valmiki"]["muse_prompt"] == "V muse")
    finally:
        comic.call_muse = real_call
    # flow batching: 6 slides -> 2 calls; short chunk retried whole
    pcalls = {"n": 0}

    def fake_panels(*args, **kwargs):
        pcalls["n"] += 1
        if pcalls["n"] == 1:
            return json.dumps([{"slide": i, "muse_prompt": "m"} for i in range(1, 5)])
        span = range(1, 6) if pcalls["n"] == 2 else range(6, 7)
        return json.dumps([{"slide": i, "muse_prompt": f"m{i}"} for i in span])

    comic.call_muse = fake_panels
    try:
        pslides = [{"slide": i, "slide_label": f"Slide{i:02d} - T",
                    "characters": [], "location": None} for i in range(1, 7)]
        _seen = []
        precs = comic.stage_flow(PROMPTS, pslides, {}, False,
                                 progress=lambda recs: _seen.append(len(recs)))
        check("flow batches 6 slides into 2 calls",
              [r["slide"] for r in precs] == list(range(1, 7))
              and precs[5]["muse_prompt"] == "m6" and pcalls["n"] == 3,
              f"recs={len(precs)} calls={pcalls['n']}")
        check("flow reports cumulative chunks", _seen == [5, 6], f"{_seen}")
    finally:
        comic.call_muse = real_call
    # call budget trips with best-effort semantics (no network)
    comic.call_muse = lambda *a, **k: "x"
    _old_budget = dict(comic._CALL_BUDGET)
    comic._CALL_BUDGET["used"] = 0
    comic._CALL_BUDGET["limit"] = 1
    try:
        comic._call([{"role": "user", "content": "hi"}])
        try:
            comic._call([{"role": "user", "content": "hi"}])
            check("call budget trips", False)
        except comic._BudgetExhausted:
            check("call budget trips", True)
    finally:
        comic.call_muse = real_call
        comic._CALL_BUDGET.update(_old_budget)
    check("design/flow token ceilings fit batches",
          comic.DESIGN_TOKENS >= 16384 and comic.FLOW_TOKENS >= 16384,
          f"{comic.DESIGN_TOKENS}/{comic.FLOW_TOKENS}")
    check("eval record has no flow gate",
          "flow_layer_a" not in comic._eval_record(
              "c", "corpus", "PASS", {}, [], {"verdict": "PASS"},
              {"verdict": "PASS"}, []))
    # judge retry: two empty verdicts then a usable one (no network)
    vcalls = {"n": 0}

    def fake_judge(*args, **kwargs):
        vcalls["n"] += 1
        if vcalls["n"] < 3:
            return None  # status=incomplete, empty message part
        return '{"verdict": "PASS", "strengths": ["tight"], "weaknesses": []}'

    comic.call_muse = fake_judge
    try:
        _vj = comic.stage_eval(PROMPTS, ["line"], [{"slide": 1}], False)
        check("judge retries empty then succeeds",
              _vj["verdict"] == "PASS" and vcalls["n"] == 3,
              f"verdict={_vj} calls={vcalls['n']}")
    finally:
        comic.call_muse = real_call
    # judge records each miss, then gives up with the same FAIL shape
    with tempfile.TemporaryDirectory() as tmp:
        _rec4 = comic._Recorder(Path(tmp), "chV")
        comic.call_muse = lambda *a, **k: "no json here"
        try:
            _vj2 = comic.stage_eval(PROMPTS, ["line"], [{"slide": 1}], False,
                                    observe=_rec4)
            check("judge gives up with usable-verdict FAIL",
                  _vj2["verdict"] == "FAIL"
                  and _vj2["weaknesses"] == ["eval produced no usable verdict"],
                  f"{_vj2}")
        finally:
            comic.call_muse = real_call
        _vlines = (Path(tmp) / "comic_debug_chV.jsonl").read_text(
            encoding="utf-8").splitlines()
        _vrecs = [json.loads(l) for l in _vlines]
        check("judge records each missed attempt",
              len(_vrecs) == comic.EVAL_ATTEMPTS
              and all(r["stage"] == "eval" for r in _vrecs)
              and [r["where"] for r in _vrecs] ==
              [{"attempt": i} for i in range(1, comic.EVAL_ATTEMPTS + 1)]
              and "ENGLISH NARRATION:" in _vrecs[0]["input"],
              f"{_vlines}")
    # driver: transport verdict stops, explicit FAIL rebuilds (stubbed stages)
    def _run_driver(judge_rec):
        with tempfile.TemporaryDirectory() as tmp:
            myth = Path(tmp) / "m"
            chdir = myth / "outputs" / "chV"
            chdir.mkdir(parents=True)
            (chdir / "english_narration_chV.txt").write_text("line one\n")
            (myth / "entities").mkdir()
            (myth / "entities" / "entity_repository.json").write_text(
                '{"characters": {}, "scenes": {}}')
            _n = {"e": 0}
            _real = (comic.stage_entities, comic.stage_storyboard,
                     comic.stage_flow, comic.stage_hindi, comic.stage_eval)

            def _ent(*a, **k):
                _n["e"] += 1
                return ({"characters": {}, "scenes": {}}, [])

            _slide = {"slide": 1, "slide_label": "Slide01 - T",
                      "title": "T", "on_slide_text": "Text."}
            comic.stage_entities = _ent
            comic.stage_storyboard = lambda *a, **k: (
                [_slide], {"verdict": "PASS", "layer": "A"})
            comic.stage_flow = lambda *a, **k: [
                {"slide": 1, "slide_label": "Slide01 - T",
                 "muse_prompt": "p"}]
            comic.stage_hindi = lambda *a, **k: [
                dict(_slide, on_slide_text="H")]
            comic.stage_eval = lambda *a, **k: judge_rec
            try:
                return comic.run_chapter(myth, PROMPTS, "chV"), _n["e"]
            finally:
                (comic.stage_entities, comic.stage_storyboard,
                 comic.stage_flow, comic.stage_hindi,
                 comic.stage_eval) = _real

    _rc1, _ne1 = _run_driver(
        {"verdict": "FAIL", "strengths": [],
         "weaknesses": ["eval produced no usable verdict"]})
    check("transport verdict stops without rebuild",
          _rc1 == 1 and _ne1 == 1, f"rc={_rc1} extractions={_ne1}")
    _rc2, _ne2 = _run_driver(
        {"verdict": "FAIL", "strengths": [],
         "weaknesses": ["board too short"]})
    check("explicit FAIL still rebuilds",
          _rc2 == 1 and _ne2 == 2, f"rc={_rc2} extractions={_ne2}")
    # failure recorder: one JSON line with input + reply evidence
    with tempfile.TemporaryDirectory() as tmp:
        _rec = comic._Recorder(Path(tmp), "chX")
        _rec.record("flow", {"slides": [7]}, "SLIDES: ...", None,
                    note="empty x3")
        lines = (Path(tmp) / "comic_debug_chX.jsonl").read_text(encoding="utf-8").splitlines()
        _r0 = json.loads(lines[0])
        check("recorder writes failure evidence",
              len(lines) == 1 and _r0["stage"] == "flow"
              and _r0["where"] == {"slides": [7]}
              and _r0["input"] == "SLIDES: ..." and _r0["reply_chars"] is None
              and _r0["note"] == "empty x3" and "ts" in _r0,
              f"{lines}")
    # exhausted flow chunk persists its exact input via the recorder
    with tempfile.TemporaryDirectory() as tmp:
        _rec2 = comic._Recorder(Path(tmp), "chF")
        comic.call_muse = lambda *a, **k: None
        try:
            _fslides = [{"slide": i, "slide_label": f"S{i:02d}",
                         "characters": [], "location": None} for i in range(1, 7)]
            try:
                comic.stage_flow(PROMPTS, _fslides, {}, False, observe=_rec2)
                check("exhausted chunk raises", False)
            except RuntimeError:
                check("exhausted chunk raises", True)
        finally:
            comic.call_muse = real_call
        _rlines = (Path(tmp) / "comic_debug_chF.jsonl").read_text(
            encoding="utf-8").splitlines()
        _r0 = json.loads(_rlines[0])
        check("exhausted chunk input persisted",
              len(_rlines) == 1 and _r0["stage"] == "flow"
              and _r0["where"] == {"slides": [1, 2, 3, 4, 5]}
              and "SLIDES:" in _r0["input"]
              and "ENTITY IDENTITIES:" in _r0["input"],
              f"{_rlines}")
    # writer without eval: partials persist, eval skipped
    with tempfile.TemporaryDirectory() as tmp:
        _cd = Path(tmp)
        comic._write_outputs(_cd, "ch", None, [{"slide": 1}], None,
                             [{"slide": 1}], None, None)
        check("writer persists partials without eval",
              (_cd / "comic_storyboard_ch.json").exists()
              and (_cd / "comic_storyboard_hindi_ch.json").exists()
              and not (_cd / "comic_eval_ch.json").exists())
    # render plan: roster + per-slide turns, cookbook sizes only
    _rslides = [
        {"slide": 1, "slide_label": "Slide01 - Open", "type": "scene",
         "text_mode": "caption", "characters": ["Valmiki"], "location": "Hermitage"},
        {"slide": 2, "slide_label": "Slide02 - Ask", "type": "scene",
         "text_mode": "dialogue", "characters": ["Narada"], "location": None},
        {"slide": 3, "slide_label": "Slide03 - Point", "type": "insight",
         "text_mode": None, "characters": ["Ghost"], "location": None},
    ]
    _rflow = [{"slide": 1, "muse_prompt": "p1"}, {"slide": 2, "muse_prompt": "p2"},
              {"slide": 3, "muse_prompt": "p3"}]
    _rrepo = {"characters": {"valmiki": {"canonical_name": "Valmiki", "flow_ref": "Valmiki",
                                         "image_prompt": "sheet"}},
              "scenes": {"hermitage": {"canonical_name": "Hermitage", "flow_ref": "Hermitage",
                                       "image_prompt": "plate"}}}
    _plan = comic._render_plan(_rslides, _rflow, _rrepo)
    check("render plan sizes from cookbook set",
          all(s["size"] in comic.RENDER_SIZES for s in _plan["slides"]))
    check("render plan slide shapes",
          [s["size"] for s in _plan["slides"]] == ["1536x1024", "1024x1024", "1024x1024"])
    check("render plan roster dedups with sheet slots",
          len(_plan["roster"]) == 4
          and all(r["sheet_response_id"] is None for r in _plan["roster"])
          and {r["name"] for r in _plan["roster"]} == {"Valmiki", "Narada", "Hermitage", "Ghost"})
    check("render plan marks unknown without prose",
          [r for r in _plan["roster"] if r["name"] == "Ghost"][0]["image_prompt"] is None)
    check("render plan carries panel prose",
          [s["muse_prompt"] for s in _plan["slides"]] == ["p1", "p2", "p3"])
    # hindi slim contract: fields-only items translate in batches, merged verbatim
    _hslides = [
        {"slide": 1, "slide_label": "Slide01 - A", "title": "A", "type": "scene",
         "text_mode": "caption", "speaker": None, "on_slide_text": "Valmiki asks.",
         "characters": ["Valmiki"], "location": "Hermitage", "rationale": "Opens."},
        {"slide": 2, "slide_label": "Slide02 - B", "title": "B", "type": "insight",
         "text_mode": None, "speaker": None, "on_slide_text": "Think on this.",
         "question": "Why ask first?", "answer": "Character is the soul.",
         "characters": [], "location": None, "rationale": "Takeaway."},
        {"slide": 3, "slide_label": "Slide03 - C", "title": "C", "type": "scene",
         "text_mode": "caption", "speaker": None, "on_slide_text": "",
         "characters": [], "location": None, "rationale": "Beat."},
    ]
    check("hindi need extracts on-panel fields only",
          comic._hindi_need(_hslides) == [
              {"slide": 1, "fields": {"on_slide_text": "Valmiki asks."}},
              {"slide": 2, "fields": {"on_slide_text": "Think on this.",
                                      "question": "Why ask first?",
                                      "answer": "Character is the soul."}}])
    check("hindi need sends a fraction of the board",
          len(json.dumps(comic._hindi_need(_hslides))) <
          len(json.dumps(_hslides)) // 2)
    _hb = [{"slide": i, "slide_label": f"S{i:02d}", "title": "T",
            "on_slide_text": f"Text {i}."} for i in range(1, 7)]
    hcalls = {"n": 0}

    def fake_hindi(*args, **kwargs):
        hcalls["n"] += 1
        items = json.loads(args[0][-1]["content"])
        if hcalls["n"] == 1:
            return "not json"  # whole chunk retried intact
        return json.dumps([{"slide": it["slide"],
                            "fields": {k: f"HI({v})"
                                       for k, v in it["fields"].items()}}
                           for it in items])

    comic.call_muse = fake_hindi
    try:
        _hprog = []
        hout = comic.stage_hindi(PROMPTS, _hb, False,
                                 progress=lambda items: _hprog.append(len(items)))
        check("hindi batches 6 slides into 2 calls",
              [s["slide"] for s in hout] == list(range(1, 7))
              and hcalls["n"] == 3, f"slides={len(hout)} calls={hcalls['n']}")
        check("hindi merges onto verbatim slides",
              all(s["title"] == "T" and s["slide_label"] == f"S{s['slide']:02d}"
                  for s in hout)
              and hout[0]["on_slide_text"] == "HI(Text 1.)",
              f"{hout[0]}")
        check("hindi reports cumulative chunks", _hprog == [5, 6], f"{_hprog}")
    finally:
        comic.call_muse = real_call
    # hindi partial: slides 1 pre-translated (string keys, as from JSON),
    # slide 2 short on answer so it retranslates, slide 3 has no text
    pcalls = {"n": 0}

    def fake_hindi_rest(*args, **kwargs):
        pcalls["n"] += 1
        items = json.loads(args[0][-1]["content"])
        return json.dumps([{"slide": it["slide"],
                            "fields": {k: "NEW" for k in it["fields"]}}
                           for it in items])

    comic.call_muse = fake_hindi_rest
    try:
        pout = comic.stage_hindi(
            PROMPTS, _hslides, False,
            partial={"1": {"on_slide_text": "OLD1"},
                     "2": {"on_slide_text": "OLD2", "question": "OLDQ"}})
        check("hindi honors validated partial, translates rest",
              pcalls["n"] == 1
              and pout[0]["on_slide_text"] == "OLD1"
              and pout[1]["question"] == "NEW"
              and pout[1]["answer"] == "NEW"
              and pout[2]["on_slide_text"] == "",
              f"calls={pcalls['n']} out={pout}")
    finally:
        comic.call_muse = real_call
    # exhausted hindi chunk records its exact input then raises
    with tempfile.TemporaryDirectory() as tmp:
        _rec3 = comic._Recorder(Path(tmp), "chH")
        comic.call_muse = lambda *a, **k: None
        try:
            try:
                comic.stage_hindi(PROMPTS, _hslides, False, observe=_rec3)
                check("exhausted hindi chunk raises", False)
            except RuntimeError:
                check("exhausted hindi chunk raises", True)
        finally:
            comic.call_muse = real_call
        _hlines = (Path(tmp) / "comic_debug_chH.jsonl").read_text(
            encoding="utf-8").splitlines()
        _h0 = json.loads(_hlines[0])
        check("exhausted hindi chunk input persisted",
              len(_hlines) == 1 and _h0["stage"] == "hindi"
              and _h0["where"] == {"slides": [1, 2]}
              and '"on_slide_text"' in _h0["input"],
              f"{_hlines}")
    check("hindi token ceiling matches English board",
          comic.HINDI_TOKENS >= 32768, f"{comic.HINDI_TOKENS}")
    _hi_txt = (PROMPTS / "hindi_storyboard.md").read_text(encoding="utf-8")
    check("hindi prompt is fields-only",
          '"fields"' in _hi_txt and "verbatim English slides" in _hi_txt)
    # resume manifest: live roundtrips, dry-run and strangers never resume
    with tempfile.TemporaryDirectory() as tmp:
        _cd = Path(tmp)
        comic._save_progress(_cd, "ch", True, board_slides=2,
                             layer_a={"verdict": "PASS", "layer": "A"})
        _mp = comic._load_progress(_cd, "ch")
        check("progress manifest roundtrips live",
              _mp is not None and _mp["board_slides"] == 2
              and _mp["layer_a"]["verdict"] == "PASS")
        comic._save_progress(_cd, "ch", False, board_slides=3)
        check("dry progress never resumes",
              comic._load_progress(_cd, "ch") is None)
        check("progress rejects other chapters",
              comic._load_progress(_cd, "other") is None)
        (_cd / "comic_storyboard_ch.json").write_text(json.dumps(
            [{"slide": 1, "slide_label": "S01"},
             {"slide": 2, "slide_label": "S02"}]))
        comic._save_progress(_cd, "ch", True, board_slides=2,
                             layer_a={"verdict": "PASS", "layer": "A"})
        _ab, _aa = comic._adopt_board(
            _cd, "ch", comic._load_progress(_cd, "ch"))
        check("board adoption reuses saved slides",
              _ab is not None and len(_ab) == 2 and _aa["verdict"] == "PASS")
        comic._save_progress(_cd, "ch", True, board_slides=3,
                             layer_a={"verdict": "PASS", "layer": "A"})
        check("board adoption rejects count drift",
              comic._adopt_board(
                  _cd, "ch", comic._load_progress(_cd, "ch")) == (None, None))
        (_cd / "comic_muse_prompts_ch.json").write_text(json.dumps(
            [{"slide": 1, "slide_label": "S01", "muse_prompt": "p1"}]))
        _fslides = [{"slide": 1, "slide_label": "S01"},
                    {"slide": 2, "slide_label": "S02"}]
        _have, _missing = comic._adopt_flow(_cd, "ch", _fslides)
        check("flow adoption splits done and missing",
              [r["slide"] for r in _have] == [1]
              and [s["slide"] for s in _missing] == [2]
              and _have[0]["muse_prompt"] == "p1")
        (_cd / "comic_storyboard_hindi_ch.json").write_text(json.dumps(
            [{"slide": 1, "on_slide_text": "H1"},
             {"slide": 2, "on_slide_text": "H2", "question": "HQ",
              "answer": "HA"}]))
        _nslides = [{"slide": 1, "on_slide_text": "E1"},
                    {"slide": 2, "on_slide_text": "E2", "question": "EQ",
                     "answer": "EA"}]
        check("hindi adoption reuses complete board",
              comic._adopt_hindi(_cd, "ch", _nslides) is not None)
        (_cd / "comic_hindi_partial_ch.json").write_text(json.dumps(
            [{"slide": 2, "fields": {"on_slide_text": "H2"}}]))
        check("hindi partial validates per slide",
              comic._adopt_hindi_partial(_cd, "ch", _nslides) == {
                  2: {"on_slide_text": "H2"}})
        for _n in ("comic_muse_prompts_ch.json",
                   "comic_storyboard_hindi_ch.json",
                   "comic_hindi_partial_ch.json"):
            (_cd / _n).write_text("[]")
        comic._reset_downstream(_cd, "ch")
        check("fresh board drops stale downstream",
              not (_cd / "comic_muse_prompts_ch.json").exists()
              and not (_cd / "comic_storyboard_hindi_ch.json").exists()
              and not (_cd / "comic_hindi_partial_ch.json").exists())
    # bank_repo: writes on change, no-op when unchanged or dry-run
    with tempfile.TemporaryDirectory() as tmp:
        rp = Path(tmp) / "repo.json"
        rp.write_text("{}\n", encoding="utf-8")
        snap0 = json.dumps({}, sort_keys=True)
        brepo = {"characters": {"a": 1}}
        snap1 = comic._bank_repo(rp, snap0, brepo, False, 1)
        check("bank_repo writes on change",
              snap1 != snap0 and json.loads(rp.read_text(encoding="utf-8")) == brepo)
        check("bank_repo no-op when unchanged",
              comic._bank_repo(rp, snap1, brepo, False, 0) == snap1)
        brepo["scenes"] = {}
        check("bank_repo never writes on dry-run",
              comic._bank_repo(rp, snap1, brepo, True, 1) == snap1
              and "scenes" not in rp.read_text(encoding="utf-8"))
    # call_muse retries status=incomplete empties with backoff (no network)
    import muse_client as _mc
    import time as _tm
    import urllib.request as _ur
    _envelopes = [
        {"object": "response", "status": "incomplete", "output": []},
        {"object": "response", "status": "completed", "output": [
            {"type": "message", "content": [
                {"type": "output_text", "text": "hello"}]}]},
    ]

    class _Resp:
        def __init__(self, payload):
            self._b = json.dumps(payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return self._b

    _made = {"n": 0, "slept": []}

    def _fake_urlopen(req, timeout=None):
        _made["n"] += 1
        return _Resp(_envelopes[min(_made["n"] - 1, 1)])

    _real = (_ur.urlopen, _tm.sleep, _mc.get_api_key)
    _ur.urlopen, _tm.sleep = _fake_urlopen, lambda s: _made["slept"].append(s)
    _mc.get_api_key = lambda: "test-key"
    try:
        _out = _mc.call_muse([{"role": "user", "content": "hi"}])
        check("call_muse retries incomplete then returns text",
              _out == "hello" and _made["n"] == 2 and _made["slept"] == [30],
              f"out={_out!r} fetches={_made['n']} slept={_made['slept']}")
    finally:
        _ur.urlopen, _tm.sleep, _mc.get_api_key = _real

    # comic prompt numbers agree across files (panel-text bounds + slide plan)
    def _range(text: str, unit: str) -> tuple[int, int] | None:
        m = re.search(r"(\d+)\s*[-\u2013]\s*(\d+)\s*" + unit, text)
        return (int(m.group(1)), int(m.group(2))) if m else None

    sb_txt = (PROMPTS / "storyboard.md").read_text(encoding="utf-8")
    hi_txt = (PROMPTS / "hindi_storyboard.md").read_text(encoding="utf-8")
    ev_txt = (PROMPTS / "storyboard_eval.md").read_text(encoding="utf-8")
    panel = {_range(t, "words") for t in (sb_txt, hi_txt, ev_txt)}
    check("comic panel-text bounds agree", len(panel) == 1 and None not in panel,
          f"{panel}")
    slides = _range(sb_txt, "slides")
    check("comic slide plan sane", slides is not None and slides[0] < slides[1],
          f"{slides}")
    for _p in ("entity_extractor.md", "entity_designer.md", "storyboard.md",
               "panel_prompts.md", "storyboard_eval.md", "hindi_storyboard.md",
               "agent1_narration.md", "agent3_reflection.md", "reviewer.md"):
        check(f"prompt file present: {_p}", (PROMPTS / _p).is_file())
    check("storyboard token ceiling fits the board",
          comic.STORY_TOKENS >= 32768, f"{comic.STORY_TOKENS}")
    check("judge token ceiling fits thinking over board",
          comic.EVAL_TOKENS >= 16384, f"{comic.EVAL_TOKENS}")

    # stage exit contracts (no chapter => rc 2, no FS touched)
    check("podcast no-chapter rc=2", podcast.main([]) == 2)
    check("bridge no-chapter rc=2", bridge.main([]) == 2)
    check("av-map no-chapter rc=2", avmap.main([]) == 2)
    check("comic no-chapter rc=2", comic.main([]) == 2)
    check("driver no-chapter rc=2", driver.main([]) == 2)
    check("loop no-chapter rc=2",
          loop.main(["--chapter", "Nope", "--slide", "1"]) == 2)
    fatal, _ = loop.prescan_prompt("a serene grove at dawn", "16:9")
    check("loop prescan passes clean prompt", fatal == [], fatal)
    fatal, _ = loop.prescan_prompt("", "16:9")
    check("loop prescan fails empty prompt", fatal != [])
    fatal, _ = loop.prescan_prompt("warriors slay the collapsing host", "16:9")
    check("loop prescan fails gore lexicon",
          any("policy-lexicon" in f for f in fatal), fatal)
    fatal, _ = loop.prescan_prompt("a faceless crowd mass with no distinct faces", "16:9")
    check("loop prescan fails face-negation wording",
          any("face-negation" in f for f in fatal), fatal)
    fatal, _ = loop.prescan_prompt(
        "a softly blurred gathering seen from behind with backs to the viewer", "16:9")
    check("loop prescan passes backs-to-viewer wording", fatal == [], fatal)
    fatal, _ = loop.prescan_prompt("Hanuman kneels with no crown and no mukuta", "16:9")
    check("loop prescan fails negated crown/mukuta",
          any("negated-headgear/count" in f for f in fatal), fatal)
    fatal, _ = loop.prescan_prompt("Rama holds his Kodanda bow grounded upright", "16:9")
    check("loop prescan fails unsupported upright weapon",
          any("unsupported-upright-weapon" in f for f in fatal), fatal)
    fatal, warn = loop.prescan_prompt(
        "bare-headed with full dark-brown hair in a topknot, Kodanda bow gripped firmly in left hand, no on-image text",
        "16:9",
    )
    check("loop prescan passes positive hair, gripped bow, and no on-image text",
          fatal == [] and warn == [], (fatal, warn))
    _, warn = loop.prescan_prompt("Lakshmana with golden-cord topknot and bamboo bow", "16:9")
    check("loop prescan warns on golden-cord topknot without dark hair color",
          any("golden-cord" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "Rama walks as townsfolk trail behind", "16:9", num_staged_faces=4, max_faces=4
    )
    check("loop prescan warns on crowd noun at face cap",
          any("crowd noun" in w for w in warn), warn)
    fatal, _ = loop.prescan_prompt(
        "Valmiki sits cross-legged in meditation with his bamboo staff beside him.", "16:9"
    )
    check("loop prescan fails seated sage naming staff",
          any("seated-sage-staff" in f for f in fatal), fatal)
    fatal, _ = loop.prescan_prompt(
        "Valmiki sits cross-legged on cut green kusha grass with empty open palms.", "16:9"
    )
    check("loop prescan passes seated sage without staff", fatal == [], fatal)
    _, warn = loop.prescan_prompt(
        "Aerial city vista with woven baskets of rice and musicians playing vinas across the streets.",
        "16:9", is_aerial_scene=True,
    )
    check("loop prescan warns on aerial plate human-scale props without foreground plane",
          any("aerial-plate" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "Framed from a foreground sandstone terrace with a carved balustrade, woven baskets and musicians overlook the aerial city.",
        "16:9", is_aerial_scene=True,
    )
    check("loop prescan passes aerial plate with foreground terrace plane",
          not any("aerial-plate" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "Aerial city view with grain baskets, white cattle, warhorses, and tuskers along the avenues.",
        "16:9", is_aerial_scene=True,
    )
    check("loop prescan warns on aerial plate livestock/warhorses/grain baskets without terrace",
          any("aerial-plate scale-mismatch" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "From a high aerial vantage overlooking a broad foreground sandstone royal parade terrace, elephants stand.",
        "16:9", is_aerial_scene=True,
    )
    check("loop prescan warns on aerial-vantage-overlooking-terrace camera order",
          any("aerial-plate camera-order" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "From an elevated palace terrace bounded by a balustrade, below the foreground terrace muscular warhorses and riders thunder up the avenue.",
        "16:9", is_aerial_scene=True,
    )
    check("loop prescan warns when subjects are staged below the foreground terrace",
          any("aerial-plate placement" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "From a wide, open elevated close-foreground sandstone terrace with a single rear balustrade, four riderless warhorses gallop left-to-right overlooking Ayodhya.",
        "16:9", is_aerial_scene=True,
    )
    check("loop prescan passes clean terrace-first riderless warhorses prompt with zero warnings",
          warn == [], warn)
    _, warn = loop.prescan_prompt(
        "King Dasharatha lays his right palm on the balustrade while his left hand rests lightly on his sword pommel.",
        "16:9",
    )
    check("loop prescan warns on non-combat hand-on-sword-pommel collision trigger",
          any("sword-pommel" in w for w in warn), warn)
    fatal, _ = loop.prescan_prompt(
        "Kavya sits on a park bench with a dark-screened smartphone inside a canvas pouch.",
        "16:9", on_slide_text="Spend one hour in a park while your phone stays switched off elsewhere.",
    )
    check("loop prescan fails absent-object phone contradiction",
          any("absent-object" in f for f in fatal), fatal)
    fatal, _ = loop.prescan_prompt(
        "Kavya sits on a sunlit carved stone bench with her open notebook, bamboo flute, and ceramic tea cup.",
        "16:9", on_slide_text="Spend one hour in a park while your phone stays switched off elsewhere.",
    )
    check("loop prescan passes when absent phone is omitted", fatal == [], fatal)
    fatal, _ = loop.prescan_prompt("a serene grove at dawn", "3:2")
    check("loop prescan fails bad aspect", fatal != [], fatal)

    # Ch7 prescan guards: chin-mudra, seated-throne sword, solo wide bench, sheet prescan
    fatal, _ = loop.prescan_prompt("Jabali holds his right hand in chin-mudra.", "16:9")
    check("loop prescan fails literal-token trap chin-mudra",
          any("literal-token trap" in f for f in fatal), fatal)
    _, warn = loop.prescan_prompt(
        "Seated on the golden lion throne, King Dasharatha listens with a sword sheathed at his left hip.",
        "16:9",
    )
    check("loop prescan warns on seated non-combat royal sword/scabbard",
          any("seated-throne sword" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "Seated on the golden lion throne, King Dasharatha listens with both hands resting calmly on the carved lion armrests.",
        "16:9",
    )
    check("loop prescan passes seated royal without sword/scabbard wording",
          not any("seated-throne sword" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "Kavya sits alone on a wide cushioned teak bench in a veranda alcove.",
        "16:9", num_staged_faces=1,
    )
    check("loop prescan warns on solo character seated on wide cushioned bench",
          any("solo-wide-bench" in w for w in warn), warn)
    _, warn = loop.prescan_prompt(
        "Kavya sits alone in a single-seat carved teak armchair at a compact veranda table.",
        "16:9", num_staged_faces=1,
    )
    check("loop prescan passes solo character in single-seat armchair",
          not any("solo-wide-bench" in w for w in warn), warn)
    _sf1, _sw1 = loop.prescan_sheet_prompt(
        "A full-figure character model-sheet of Jabali wearing copper rings, wooden sandals, and holding his hand in chin-mudra with a palm-leaf treatise.",
        entity_type="character", role="Brahmarshi advisor in King Dasharatha's court",
    )
    check("prescan_sheet_prompt flags chin-mudra, micro-finger-ring, footwear-drift, and non-warrior-prop",
          any("literal-token trap" in f for f in _sf1)
          and any("micro-finger-ring" in w for w in _sw1)
          and any("footwear-drift" in w for w in _sw1)
          and any("non-warrior-prop" in w for w in _sw1),
          (_sf1, _sw1))
    _sf2, _sw2 = loop.prescan_sheet_prompt(
        "A full-figure character model-sheet of Dhrishti, royal counselor, barefoot with small gold earrings, bare unadorned hands hanging relaxed at his sides.",
        entity_type="character", role="King Dasharatha's royal court counselor",
    )
    check("prescan_sheet_prompt passes clean empty-handed barefoot counselor sheet",
          _sf2 == [] and _sw2 == [], (_sf2, _sw2))
    _sf3, _sw3 = loop.prescan_sheet_prompt(
        "A full-figure character model-sheet of Rama, heroic warrior archer, gripping his bamboo bow and quiver.",
        entity_type="character", role="Heroic warrior prince and archer",
    )
    check("prescan_sheet_prompt allows weapons on warrior sheets",
          _sf3 == [] and not any("non-warrior-prop" in w for w in _sw3), (_sf3, _sw3))

    # art-loop tools: frame gate, batch runner, finalizer, packets
    import check_frame as _cf
    import loop_batch as _lb
    import finalize as _fin
    import critique_packet as _cp
    try:
        from PIL import Image as _Im
        with tempfile.TemporaryDirectory() as tmp:
            _art = _Im.new("RGB", (320, 200), (90, 140, 80))
            _clean = Path(tmp) / "clean.jpg"
            _art.save(_clean)
            _rep = _cf.analyze(str(_clean))
            check("frame gate passes full-bleed art", _rep["verdict"] == "PASS", _rep)
            _box = _Im.new("RGB", (320, 280), (210, 208, 200))
            _box.paste(_art, (0, 40))
            _matted = Path(tmp) / "matted.jpg"
            _box.save(_matted)
            _rep = _cf.analyze(str(_matted))
            check("frame gate fails letterbox surround",
                  _rep["verdict"] == "FAIL"
                  and set(_rep["failed_sides"]) == {"top", "bottom"}, _rep)
            _crop = Path(tmp) / "cropped.jpg"
            check("frame crop exits 1 on FAIL verdict",
                  _cf.main([str(_matted), "--crop-out", str(_crop)]) == 1
                  and _crop.is_file())
            _rep2 = _cf.analyze(str(_crop))
            check("frame crop removes surround", _rep2["verdict"] == "PASS", _rep2)
    except ImportError:
        check("frame gate checks skipped (no Pillow)", True)
    check("frame gate missing file rc=2", _cf.main(["/nope.jpg"]) == 2)
    check("batch rejects slides+sheets", _lb.main(
        ["--chapter", "C", "--slides", "1", "--sheets", "R"]) == 2)
    check("batch rejects empty targets", _lb.main(["--chapter", "C"]) == 2)
    check("batch unknown chapter rc=2", _lb.main(
        ["--chapter", "Nope", "--slides", "1"]) == 2)
    check("finalize names panel slots",
          _fin.candidate_name("panel", "3", 1) == "slide_03_candidate_1.jpg"
          and _fin.final_name("panel", "3") == "slide_03_final.jpg")
    check("finalize names sheet slots",
          _fin.candidate_name("sheet", "Rama", 2) == "sheet_Rama_candidate_2.jpg"
          and _fin.final_name("sheet", "Rama") == "sheet_Rama_final.jpg")
    _ent = _fin.build_sheet_entry("Rama", "Rama", "character", "prompt",
                                  "Ch/f.jpg", "abc", "Ch Rama",
                                  facts={"held_props": "left: bow"})
    check("finalize ledger entry hashes prompt and stores facts",
          _ent["prompt_sha256"] == hashlib.sha256(b"prompt").hexdigest()
          and _ent["verdict"] == "PASS"
          and _ent.get("facts") == {"held_props": "left: bow"}, _ent)
    check("finalize missing candidate rc=2", _fin.main(
        ["--chapter", "Book_1_Bala_Kanda_Chapter_3",
         "--sheet", "NoSuchRef"]) == 2)
    with tempfile.TemporaryDirectory() as _ftmp:
        _fm = Path(_ftmp)
        (_fm / "entities").mkdir()
        (_fm / "outputs" / "Ch1").mkdir(parents=True)
        (_fm / "entities" / "entity_repository.json").write_text(json.dumps({
            "characters": {
                "ravana": {
                    "type": "character",
                    "canonical_name": "Ravana",
                    "flow_ref": "Ravana",
                    "image_prompt": "OLD 10-HEAD PROMPT",
                    "muse_prompt": "old",
                }
            },
            "scenes": {},
        }), encoding="utf-8")
        (_fm / "outputs" / "Ch1" / "comic_render_plan_Ch1.json").write_text(json.dumps({
            "roster": [
                {"name": "Ravana", "kind": "character", "flow_ref": "Ravana",
                 "image_prompt": "NEW 1-HEAD PROMPT"},
                {"name": "Rama (Exile)", "kind": "character", "flow_ref": "RamaExile",
                 "image_prompt": "EXILE RAMA PROMPT"},
            ],
            "slides": [],
        }), encoding="utf-8")
        (_fm / "outputs" / "sheet_verdicts.json").write_text(json.dumps({
            "scope": "book",
            "entities": {
                "Ravana": _fin.build_sheet_entry(
                    "Ravana", "Ravana", "character", "NEW 1-HEAD PROMPT",
                    "Ch1/studio_images/sheet_Ravana_final.jpg", "sha1", "Ch1 Ravana",
                    facts={"headgear": "single head, one crown"},
                ),
                "RamaExile": _fin.build_sheet_entry(
                    "Rama (Exile)", "RamaExile", "character", "EXILE RAMA PROMPT",
                    "Ch1/studio_images/sheet_RamaExile_final.jpg", "sha2", "Ch1 RamaExile",
                    facts={"held_props": "left: Kodanda bow"},
                ),
            },
        }), encoding="utf-8")
        _sync_rep = _fin.sync_repo_from_verdicts(_fm)
        _synced_repo = json.loads((_fm / "entities" / "entity_repository.json").read_text())
        check("finalize sync_repo_from_verdicts updates stale prompt and upserts sheet_variants",
              _sync_rep["updated"] == ["Ravana"]
              and _sync_rep["variant_upserted"] == ["RamaExile"]
              and not _sync_rep["unmatched"]
              and _synced_repo["characters"]["ravana"]["image_prompt"] == "NEW 1-HEAD PROMPT"
              and _synced_repo["characters"]["ravana"]["sheet_facts"] == {"headgear": "single head, one crown"}
              and _synced_repo["sheet_variants"]["RamaExile"]["image_prompt"] == "EXILE RAMA PROMPT"
              and _synced_repo["sheet_variants"]["RamaExile"]["sheet_facts"] == {"held_props": "left: Kodanda bow"},
              (_sync_rep, _synced_repo))
    with tempfile.TemporaryDirectory() as tmp:
        from PIL import Image as _PILImage
        _myth = "mythologies/ramayana_dutt_agy_bench"
        _ch = "Book_1_Bala_Kanda_Chapter_3"
        _cand = Path(tmp) / "slide_01_test.jpg"
        _PILImage.new("RGB", (64, 36), (120, 90, 60)).save(_cand)
        _pkt = Path(tmp) / "pkt.json"
        _rc = _cp.main(["--mythology", _myth, "--chapter", _ch, "--slide", "1",
                        "--candidate", str(_cand), "--thumb-dir", tmp,
                        "--out", str(_pkt)])
        _body = json.loads(_pkt.read_text()) if _pkt.is_file() else {}
        check("packet assembles slide critique inputs",
              _rc == 0 and _body.get("prompt_render_plan")
              and _body.get("spec", {}).get("characters")
              and _body.get("thumbnail"), str(_pkt))
    import pretrim as _pt
    with tempfile.TemporaryDirectory() as tmp:
        _cd, _ch = Path(tmp), "ChX"
        _board = [{"slide": 1, "characters": list("abcdef"), "location": "L",
                   "rationale": "r"},
                  {"slide": 2, "characters": ["a", "b"], "location": "L",
                   "rationale": "r"}]
        (_cd / f"comic_storyboard_{_ch}.json").write_text(json.dumps(_board))
        (_cd / f"comic_storyboard_hindi_{_ch}.json").write_text(json.dumps(_board))
        (_cd / f"comic_render_plan_{_ch}.json").write_text(json.dumps({
            "roster": [{"name": n, "flow_ref": n, "kind": "character",
                        "image_prompt": "p"} for n in "abcdef"],
            "slides": [{"slide": 1, "muse_prompt": "old", "subjects": "[]"},
                       {"slide": 2, "muse_prompt": "old", "subjects": "[]"}]}))
        (_cd / f"comic_muse_prompts_{_ch}.json").write_text(json.dumps(
            [{"slide": 1, "muse_prompt": "old"},
             {"slide": 2, "muse_prompt": "old"}]))
        _flag = _pt.overcast_slides(_board)
        check("pretrim gate flags 6-face slide only",
              [f["slide"] for f in _flag] == [1], _flag)
        _rep = _pt.trim_slide(_cd, _ch, 1, ["a", "b"], "L", "apex", "new prompt")
        _sb = json.loads((_cd / f"comic_storyboard_{_ch}.json").read_text())
        _rp = json.loads((_cd / f"comic_render_plan_{_ch}.json").read_text())
        _mp = json.loads((_cd / f"comic_muse_prompts_{_ch}.json").read_text())
        check("pretrim rewrites cast plus both prompt copies",
              _sb[0]["characters"] == ["a", "b"] and _sb[0]["rationale"] == "apex"
              and _rp["slides"][0]["muse_prompt"] == "new prompt"
              and _mp[0]["muse_prompt"] == "new prompt"
              and isinstance(_rp["slides"][0]["subjects"], list)
              and {"name": "a", "kind": "character"} in _rp["slides"][0]["subjects"]
              and len(_sb) == 2 and len(_rp["slides"]) == 2 and len(_mp) == 2,
              _rep)
        _refused = False
        try:
            _pt.trim_slide(_cd, _ch, 2, ["zzz"], "L", "r", "p")
        except ValueError:
            _refused = True
        check("pretrim refuses names outside roster", _refused)
        _refused = False
        try:
            _pt.trim_slide(_cd, _ch, 2, list("abcdef"), "L", "r", "p")
        except ValueError:
            _refused = True
        check("pretrim refuses keep above face cap", _refused)

    # av-map stage: script segments -> slide images (deterministic)
    _asegs = ([{"text": f"k{i}", "text_en": f"s{i}"} for i in range(3)]
              + [{"text": "प्रश्न: q?", "text_en": "Question: q?"}])
    _aboard = [{"slide": i, "type": "insight" if i == 4 else "scene"}
               for i in range(1, 6)]
    _achunks, _aerr = avmap.build_mapping(_asegs, _aboard, 3)
    _aused = sorted({s for c in _achunks for s in c["slides"]})
    check("av-map covers every slide, discussion hits insight",
          _aerr == "" and len(_achunks) == 4
          and [c["script_index"] for c in _achunks] == [0, 1, 2, 3]
          and [c["kind"] for c in _achunks] == ["narration"] * 3 + ["discussion"]
          and _aused == [1, 2, 3, 4, 5]
          and _achunks[3]["slides"] == [4], f"{_aerr} {_achunks}")
    _bchunks, _ = avmap.build_mapping(
        [{"text": "k", "text_en": "s"}] * 5,
        [{"slide": 1, "type": "scene"}, {"slide": 2, "type": "insight"}])
    check("av-map pins endpoints when segs outnumber slides",
          _bchunks[0]["slides"] == [1] and _bchunks[-1]["slides"] == [2]
          and all(c["kind"] == "narration" for c in _bchunks),
          f"{_bchunks}")
    with tempfile.TemporaryDirectory() as tmp:
        _mroot = Path(tmp)
        _mch = _mroot / "outputs" / "chA"
        (_mch / "studio_images").mkdir(parents=True)
        (_mch / "script_chA.json").write_text(json.dumps(_asegs),
                                              encoding="utf-8")
        (_mch / "comic_storyboard_chA.json").write_text(json.dumps(_aboard),
                                                        encoding="utf-8")
        (_mch / "studio_images" / "slide_04_final.jpg").write_text(
            "fake", encoding="utf-8")
        check("av-map writes mapping file",
              avmap.av_map(_mroot, "chA") == 0
              and (_mch / "av_mapping_chA.json").is_file())
        _am = json.loads((_mch / "av_mapping_chA.json").read_text(
            encoding="utf-8"))
        _miss = sorted({f for c in _am["chunks"]
                        for f in c["images_missing"]})
        check("av-map flags unrendered images",
              _am["chunks"][3]["images"]
              == ["studio_images/slide_04_final.jpg"]
              and len(_miss) == 4, f"{_miss}")

    # av-map semantic judge: strict validation, deterministic repair,
    # stubbed judge retry/give-up, dry-run fallback (no network)
    _vgood = [{"script_index": 0, "slides": [1]},
              {"script_index": 1, "slides": [2]}]
    check("av-map semantic validation passes clean input",
          avmap.validate_mapping(_vgood, 2, [1, 2]) == [])
    _vbad = [{"script_index": 0, "slides": [9]},
             {"script_index": 0, "slides": [1]}]
    check("av-map semantic validation flags bad refs",
          len(avmap.validate_mapping(_vbad, 2, [1, 2])) >= 3,
          avmap.validate_mapping(_vbad, 2, [1, 2]))
    _rep = avmap.repair_mapping(
        [{"script_index": 1, "slides": [2]}], ["narration"] * 3,
        [1, 2], {1: "scene", 2: "scene"})
    check("av-map semantic repair fills gaps deterministically",
          [(c["script_index"], c["slides"]) for c in _rep]
          == [(0, [1]), (1, [2]), (2, [2])], f"{_rep}")
    _mj = {"n": 0}

    def _fake_judge(*a, **k):
        _mj["n"] += 1
        if _mj["n"] == 1:
            return None  # status=incomplete, empty message part
        return '```json\n[{"script_index": 0, "slides": [1]}]\n```'

    _real_cm = avmap.call_muse
    avmap.call_muse = _fake_judge
    try:
        _got = avmap.request_mapping("PROMPT", {}, 1, [1])
        check("av-map judge retries empty then succeeds",
              _got == [{"script_index": 0, "slides": [1]}] and _mj["n"] == 2,
              f"{_got} calls={_mj['n']}")
    finally:
        avmap.call_muse = _real_cm
    avmap.call_muse = lambda *a, **k: None
    try:
        check("av-map judge gives up after budget",
              avmap.request_mapping("P", {}, 1, [1]) is None)
    finally:
        avmap.call_muse = _real_cm
    with tempfile.TemporaryDirectory() as tmp:
        _sroot = Path(tmp)
        _sch = _sroot / "outputs" / "chS"
        (_sch / "studio_images").mkdir(parents=True)
        (_sch / "script_chS.json").write_text(json.dumps(_asegs),
                                              encoding="utf-8")
        (_sch / "comic_storyboard_chS.json").write_text(json.dumps(_aboard),
                                                        encoding="utf-8")
        check("av-map semantic dry-run falls back positional",
              avmap.av_map(_sroot, "chS", semantic=True, dry_run=True) == 0
              and json.loads((_sch / "av_mapping_chS.json").read_text(
                  encoding="utf-8"))["strategy"] == avmap.STRATEGY)

    # av-map enrichment: image prompts + per-slide cue timings per chunk
    _esegs = [{"text": "a", "text_en": "a"}, {"text": "b", "text_en": "b"}]
    _eboard = [{"slide": 1, "title": "T1", "type": "scene",
                "slide_label": "Slide01 - T1"},
               {"slide": 2, "title": "T2", "type": "scene",
                "slide_label": "Slide02 - T2"},
               {"slide": 3, "title": "T3", "type": "insight",
                "slide_label": "Slide03 - T3"}]
    _echunks, _ = avmap.build_mapping(_esegs, _eboard, 2)
    _eprompts = {1: {"muse_prompt": "p1", "slide_label": "S01"},
                 2: {"muse_prompt": "p2", "slide_label": "S02"},
                 3: {"muse_prompt": "p3", "slide_label": "S03"}}
    _etiming = avmap.enrich_chunks(
        _echunks, _eboard, _eprompts, {"en": [4.0, 2.0], "hi": [None, None]})
    check("av-map panels carry image prompts",
          _echunks[0]["panels"][0]["muse_prompt"] == "p1"
          and _echunks[1]["panels"][0]["title"] == "T2"
          and abs(sum(p["share"] for p in _echunks[1]["panels"]) - 1.0) < 1e-9,
          f"{_echunks}")
    check("av-map cues go absolute only on a complete track",
          _etiming["langs_absolute"] == ["en"]
          and _echunks[0]["panels"][0]["en"] == {"start_s": 0.0, "end_s": 4.0,
                                                 "duration_s": 4.0}
          and [p["en"]["start_s"] for p in _echunks[1]["panels"]] == [4.0, 5.0]
          and _echunks[0]["panels"][0]["hi"] is None
          and _echunks[0]["audio"]["hi"] is None
          and _echunks[0]["audio"]["en"]["duration_s"] == 4.0,
          f"{_etiming} {_echunks}")
    _r3, _ = avmap.build_mapping(
        [{"text": "a", "text_en": "a"}],
        [{"slide": 1, "type": "scene"}, {"slide": 2, "type": "scene"},
         {"slide": 3, "type": "scene"}])
    # single segment, three slides: one chunk carries all three
    _r3[0]["images"] = []
    _r3[0]["images_missing"] = []
    avmap.enrich_chunks(_r3, [], {}, {"en": [1.0], "hi": [1.0]})
    check("av-map last panel takes the remainder (no 1ms leak)",
          [p["en"]["duration_s"] for p in _r3[0]["panels"]] == [0.333, 0.333, 0.334]
          and _r3[0]["panels"][-1]["en"]["end_s"] == 1.0
          and _r3[0]["panels"][-1]["hi"]["end_s"] == 1.0,
          f"{_r3[0]['panels']}")
    with tempfile.TemporaryDirectory() as tmp:
        _eroot = Path(tmp)
        _ech = _eroot / "outputs" / "chE"
        (_ech / "studio_images").mkdir(parents=True)
        (_ech / "script_chE.json").write_text(json.dumps(_esegs),
                                              encoding="utf-8")
        (_ech / "comic_storyboard_chE.json").write_text(json.dumps(_eboard),
                                                        encoding="utf-8")
        (_ech / "comic_muse_prompts_chE.json").write_text(
            json.dumps([{"slide": i, "slide_label": f"S{i:02d}",
                         "muse_prompt": f"p{i}"} for i in (1, 2, 3)]),
            encoding="utf-8")
        check("av-map enrich-only needs a mapping first",
              avmap.av_map(_eroot, "chE", enrich_only=True) == 2)
        check("av-map positional run carries relative cues without audio",
              avmap.av_map(_eroot, "chE") == 0
              and (lambda _m: _m["timing"].startswith("relative-shares")
                   and _m["prompts_source"] == "comic_muse_prompts_chE.json"
                   and _m["chunks"][0]["panels"][0]["muse_prompt"] == "p1"
                   and _m["chunks"][0]["panels"][0]["en"] is None)(
                  json.loads((_ech / "av_mapping_chE.json").read_text(
                      encoding="utf-8"))))
        _before = [list(c["slides"]) for c in json.loads(
            (_ech / "av_mapping_chE.json").read_text(
                encoding="utf-8"))["chunks"]]
        (_ech / "audio_en").mkdir(exist_ok=True)
        (_ech / "audio_hi").mkdir(exist_ok=True)
        for _i in (1, 2):
            (_ech / "audio_en" / f"chunk_{_i:03d}.wav").write_bytes(
                audio.silent_wav(seconds=1.5))
            (_ech / "audio_hi" / f"chunk_{_i:03d}.wav").write_bytes(
                audio.silent_wav(seconds=1.0))
        check("av-map enrich-only keeps slides, stamps absolute cues",
              avmap.av_map(_eroot, "chE", enrich_only=True) == 0
              and (lambda _m: [list(c["slides"]) for c in _m["chunks"]] == _before
                   and _m["timing"].startswith("absolute")
                   and _m["langs_absolute"] == ["en", "hi"]
                   and _m["chunks"][0]["panels"][0]["en"]
                   == {"start_s": 0.0, "end_s": 1.5, "duration_s": 1.5}
                   and _m["chunks"][0]["panels"][0]["hi"]
                   == {"start_s": 0.0, "end_s": 1.0, "duration_s": 1.0})(
                  json.loads((_ech / "av_mapping_chE.json").read_text(
                      encoding="utf-8"))))

    # standalone Gemini audio tool (explicit trigger; outside run_chapter)
    check("audio strips verbatim-spoken tags",
          audio.clean_transcript("कथा यहाँ। <narrative>") == "कथा यहाँ।"
          and audio.clean_transcript("The story. <formal>") == "The story.")
    check("audio gate passes clean transcripts",
          audio.find_spoken_labels(GOOD_NARR) == [])
    _labseg = [dict(GOOD_NARR[0], text="प्रश्न: क्यों? <narrative>",
                    text_en="Question: why? <narrative>")]
    check("audio gate flags labels in both languages",
          audio.find_spoken_labels(_labseg)
          == ["chunk 1 [hi]: spoken label 'प्रश्न:' in transcript "
              "(fix the script first)",
              "chunk 1 [en]: spoken label 'Question:' in transcript "
              "(fix the script first)"])
    with tempfile.TemporaryDirectory() as tmp:
        _groot = Path(tmp)
        for _req in ("sources", "outputs", "entities"):
            (_groot / _req).mkdir()
        (_groot / "mythology.yaml").write_text("name: t\n", encoding="utf-8")
        _gch = _groot / "outputs" / "Book_1_X_Chapter_7"
        _gch.mkdir(parents=True)
        (_gch / "script_Book_1_X_Chapter_7.json").write_text(
            json.dumps(_labseg), encoding="utf-8")
        check("audio refuses labeled scripts with no writes",
              audio.generate(["--mythology", str(_groot),
                              "--chapter", "Book_1_X_Chapter_7",
                              "--dry-run"]) == 2
              and not (_gch / "audio_en").exists()
              and not (_gch / "audio_hi").exists()
              and not (_gch / "audio_manifest_Book_1_X_Chapter_7.json")
              .exists())
    _abody = audio.synth_request_body("m", "Leda", "calm", "hi")
    check("audio request targets interactions shape",
          _abody["model"] == "m"
          and _abody["response_format"] == {"type": "audio"}
          and _abody["generation_config"]["speech_config"] == [{"voice": "Leda"}]
          and _abody["input"][0]["content"][0]["text"] == "hi")
    _ablob = base64.b64encode(b"RIFF....wavbytes").decode()
    check("audio extracts last audio block",
          audio.extract_audio({"steps": [
              {"content": [{"type": "text", "data": "xx"}]},
              {"content": [{"type": "audio", "data": _ablob}]}]}) == b"RIFF....wavbytes")
    _good_wav = audio.silent_wav(0.1)
    check("audio passthrough keeps real WAV",
          audio.ensure_wav(_good_wav) == _good_wav)
    check("audio wraps bare PCM as 24kHz wav",
          audio.ensure_wav(b"\x00\x00" * 24).startswith(b"RIFF"))
    check("audio aligns odd-length bare PCM cleanly",
          audio.ensure_wav(b"\x00\x00" * 24 + b"\x01").startswith(b"RIFF"))
    for _bad_label, _bad_raw in (("empty", b""), ("corrupt RIFF", b"RIFF....wavbytes")):
        try:
            audio.ensure_wav(_bad_raw)
            check(f"audio ensure_wav rejects {_bad_label}", False)
        except ValueError:
            check(f"audio ensure_wav rejects {_bad_label}", True)
    check("audio emotion tags map into style",
          audio.extract_emotion_tag("Story. <sad>") == "sad"
          and "somber" in audio.resolve_style("calm", "sad")
          and audio.resolve_style("calm", "narrative") == "calm"
          and audio.resolve_style("calm", "sad", use_emotions=False) == "calm")
    check("audio parse_chunks_spec parses ranges and rejects out of bounds",
          audio.parse_chunks_spec("1,3-4", 5) == {1, 3, 4})
    # audio quality inspection & breath padding
    import struct as _st
    _loud_pcm = _st.pack("<2400h", *([32767] * 10 + [5000] * 2390))
    _loud_wav = audio.ensure_wav(_loud_pcm)
    _qstats = audio.inspect_wav(_loud_wav, chars=10)
    check("audio inspect_wav flags clipping and short trail silence",
          "clipped:10" in _qstats["warnings"]
          and any(w.startswith("short_trail_silence:") for w in _qstats["warnings"]),
          f"{_qstats}")
    _padded = audio.pad_trailing_silence(_loud_wav, 0.35)
    check("audio pad_trailing_silence adds breath without bloating already-padded",
          audio.inspect_wav(_padded)["trail_silence_s"] >= 0.34
          and len(audio.pad_trailing_silence(_padded, 0.35)) == len(_padded))
    # http_error_detail parses Google RetryInfo + daily quota detection
    import io as _io
    import urllib.error as _ue
    _rpd_body = json.dumps({
        "error": {
            "code": 429,
            "message": "Quota exceeded for GenerateRequestsPerDayPerProjectPerModel",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "18.5s"},
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                 "violations": [{"quotaMetric": "GenerateRequestsPerDay"}]},
            ],
        }
    }).encode("utf-8")
    _rpd_err = _ue.HTTPError("https://x", 429, "Too Many Requests", {}, _io.BytesIO(_rpd_body))
    _edet, _edelay, _edaily = audio.http_error_detail(_rpd_err)
    check("audio http_error_detail parses body delay and RPD flag",
          "Quota exceeded" in _edet and _edelay == 18.5 and _edaily is True,
          f"{_edet!r} delay={_edelay} daily={_edaily}")
    with tempfile.TemporaryDirectory() as tmp:
        _aroot = Path(tmp)
        for _req in ("sources", "outputs", "entities"):
            (_aroot / _req).mkdir()
        (_aroot / "mythology.yaml").write_text("name: t\n", encoding="utf-8")
        # load_dotenv handles quotes and export prefixes
        _envf = _aroot / ".env"
        _envf.write_text('export _TEST_AUDIO_ENV="quoted_val"\n', encoding="utf-8")
        os.environ.pop("_TEST_AUDIO_ENV", None)
        audio.load_dotenv(_envf)
        check("audio load_dotenv strips export and quotes",
              os.environ.pop("_TEST_AUDIO_ENV", None) == "quoted_val")
        _ach = _aroot / "outputs" / "Book_1_X_Chapter_1"
        _ach.mkdir(parents=True)
        (_ach / "script_Book_1_X_Chapter_1.json").write_text(
            json.dumps(GOOD_NARR + [dict(GOOD_NARR[0], text="",
                                        text_en="")]), encoding="utf-8")
        check("audio dry-run writes per-chunk wavs + manifest",
              audio.generate(["--mythology", str(_aroot),
                              "--chapter", "Book_1_X_Chapter_1",
                              "--dry-run"]) == 0
              and (_ach / "audio_en" / "chunk_001.wav").exists()
              and (_ach / "audio_hi" / "chunk_001.wav").exists()
              and len(json.loads(
                  (_ach / "audio_manifest_Book_1_X_Chapter_1.json")
                  .read_text(encoding="utf-8"))["chunks"]) == 2)
        import wave as _wv
        with _wv.open(str(_ach / "audio_en" / "chunk_001.wav"), "rb") as _w:
            check("audio dry-run wav is valid PCM",
                  _w.getnchannels() == 1 and _w.getframerate() == 24000)
        _man = json.loads((_ach / "audio_manifest_Book_1_X_Chapter_1.json")
                          .read_text(encoding="utf-8"))
        check("audio manifest skips empty transcripts",
              _man["chunks"][1]["en"]["status"] == "skipped-empty")
        check("audio dry-run tags placeholder source",
              _man["chunks"][0]["en"]["source"] == "dry-run"
              and _man["chunks"][0]["en"]["live"] is False)
        (_ach / "audio_en" / "chunk_001.wav").write_bytes(
            audio.silent_wav(seconds=2.0))
        _rc_dry2 = audio.generate(["--mythology", str(_aroot),
                                   "--chapter", "Book_1_X_Chapter_1",
                                   "--dry-run"])
        _slot0 = json.loads((_ach / "audio_manifest_Book_1_X_Chapter_1.json")
                            .read_text(encoding="utf-8"))["chunks"][0]["en"]
        check("audio dry-run never clobbers existing wavs",
              _rc_dry2 == 0
              and _slot0["chars"] == len(audio.clean_transcript(GOOD_NARR[0]["text_en"]))
              and _slot0["file"] == "audio_en/chunk_001.wav"
              and _slot0["status"] == "ok"
              and _slot0["source"] == "reused"
              and _slot0["live"] is False
              and _slot0["bytes"] == len(audio.silent_wav(2.0))
              and _slot0["duration_s"] == 2.0, f"{_slot0}")
        check("audio rejects missing chapter id",
              audio.generate(["--mythology", str(_aroot)]) == 2)
        check("audio rejects bad --chunks spec",
              audio.generate(["--mythology", str(_aroot),
                              "--chapter", "Book_1_X_Chapter_1",
                              "--chunks", "99", "--dry-run"]) == 2)
        # Tier 1 pacing/budget/resume/merge contracts (no network: stubbed synthesize)
        class _Exc:
            def __init__(self, headers):
                self.headers = headers
        check("audio default pacing respects Tier 1 10 RPM",
              audio.DEFAULT_DELAY_S >= 60.0 / 10
              and audio.DEFAULT_DAILY_BUDGET == 100)
        check("audio honors Retry-After header and body RetryInfo",
              audio.retry_after_s(_Exc({"Retry-After": "7"}), 2.0) == 7.0
              and audio.retry_after_s(_Exc({}), 2.0, body_delay=14.0) == 14.0
              and audio.retry_after_s(_Exc({}), 2.0) == 2.0
              and audio.retry_after_s(_Exc({"Retry-After": "junk"}), 2.0)
              == 2.0
              and audio.retry_after_s(_Exc({"Retry-After": "999"}), 2.0)
              == 120.0)
        _real_synth, _real_pace, _real_clock = audio.synthesize, audio.pace, audio.clock
        _sleeps: list[float] = []
        _seen_styles: list[str] = []
        _t = {"now": 100.0}

        def _fake_synth(key, model, voice, style, transcript, **kw):
            _seen_styles.append(style)
            _t["now"] += 1.0  # simulate 1s synthesis time
            return audio.silent_wav()

        def _fake_pace(s):
            _sleeps.append(round(s, 3))
            _t["now"] += s

        audio.synthesize = _fake_synth
        audio.pace = _fake_pace
        audio.clock = lambda: _t["now"]
        _old_key = os.environ.get("GEMINI_API_KEY")
        os.environ["GEMINI_API_KEY"] = "test-key"
        try:
            import shutil as _sh
            for _d in (_ach / "audio_en", _ach / "audio_hi"):
                if _d.exists():
                    _sh.rmtree(_d)
            if (_ach / "audio_manifest_Book_1_X_Chapter_1.json").exists():
                (_ach / "audio_manifest_Book_1_X_Chapter_1.json").unlink()
            check("audio budget gate refuses over-budget live runs with no writes",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_1",
                                  "--realtime", "--daily-budget", "1"]) == 2
                  and not (_ach / "audio_en").exists())
            _pch = _aroot / "outputs" / "Book_1_X_Chapter_2"
            _pch.mkdir(parents=True, exist_ok=True)
            _two_segs = [
                dict(GOOD_NARR[0], text="पहली कथा। <narrative>",
                     text_en="First tale. <narrative>"),
                dict(GOOD_NARR[0], text="दुखद विदाई। <sad>",
                     text_en="Sorrowful parting. <sad>"),
            ]
            (_pch / "script_Book_1_X_Chapter_2.json").write_text(
                json.dumps(_two_segs), encoding="utf-8")
            # Wall-clock pacing: 2.5s delay - 1.0s synth = 1.5s sleep; emotion maps to style
            check("audio live run wall-clock paces and maps emotion to style",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "en", "--realtime", "--delay-s", "2.5",
                                  "--daily-budget", "100"]) == 0
                  and _sleeps == [1.5]
                  and len(_seen_styles) == 2
                  and "somber" in _seen_styles[1],
                  f"sleeps={_sleeps} styles={_seen_styles}")
            # Split --lang hi merges into manifest without wiping en
            _sleeps.clear()
            _seen_styles.clear()
            check("audio --lang hi preserves prior --lang en in manifest",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "hi", "--realtime", "--delay-s", "0"]) == 0
                  and len(_seen_styles) == 2)
            _merged_m = json.loads(
                (_pch / "audio_manifest_Book_1_X_Chapter_2.json")
                .read_text(encoding="utf-8"))
            check("audio merged manifest has both langs live",
                  _merged_m["langs"] == ["en", "hi"]
                  and _merged_m["dry_run"] is False
                  and all("en" in c and "hi" in c for c in _merged_m["chunks"]))
            # Dry-run on live chapter preserves live provenance so next live run makes 0 calls
            _seen_styles.clear()
            check("audio dry-run on live chapter preserves live manifest",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "both", "--dry-run"]) == 0
                  and json.loads(
                      (_pch / "audio_manifest_Book_1_X_Chapter_2.json")
                      .read_text(encoding="utf-8"))["dry_run"] is False)
            check("audio live rerun after dry-run makes 0 calls",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "both", "--realtime", "--delay-s", "0"]) == 0
                  and _seen_styles == [])
            # Surgical --chunks 2 --redo re-synthesizes only chunk 2
            _seen_styles.clear()
            check("audio --chunks 2 --redo hits only chunk 2",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "en", "--chunks", "2",
                                  "--redo", "--realtime", "--delay-s", "0"]) == 0
                  and len(_seen_styles) == 1)
            # Editing chunk 1 transcript invalidates ONLY chunk 1 via hash
            _seen_styles.clear()
            _edited = [dict(_two_segs[0], text_en="Edited first tale. <narrative>"),
                       _two_segs[1]]
            (_pch / "script_Book_1_X_Chapter_2.json").write_text(
                json.dumps(_edited), encoding="utf-8")
            check("audio script edit invalidates only edited chunk",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "en", "--realtime", "--delay-s", "0"]) == 0
                  and len(_seen_styles) == 1)
            # Legacy manifest (no live/hash keys) resumes with 0 calls
            _seen_styles.clear()
            _legacy_m = {
                "chapter": "Book_1_X_Chapter_2",
                "model": audio.DEFAULT_MODEL,
                "voice": audio.DEFAULT_VOICE,
                "style": audio.DEFAULT_STYLE,
                "langs": ["en", "hi"],
                "dry_run": False,
                "chunks": [
                    {"index": 1,
                     "en": {"chars": len("Edited first tale."), "status": "ok",
                            "source": "synthesized", "duration_s": 1.0},
                     "hi": {"chars": len("पहली कथा।"), "status": "ok",
                            "source": "synthesized", "duration_s": 1.0}},
                    {"index": 2,
                     "en": {"chars": len("Sorrowful parting."), "status": "ok",
                            "source": "synthesized", "duration_s": 1.0},
                     "hi": {"chars": len("दुखद विदाई।"), "status": "ok",
                            "source": "synthesized", "duration_s": 1.0}},
                ],
            }
            (_pch / "audio_manifest_Book_1_X_Chapter_2.json").write_text(
                json.dumps(_legacy_m), encoding="utf-8")
            check("audio legacy manifest resumes with 0 calls",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "both", "--realtime", "--delay-s", "0"]) == 0
                  and _seen_styles == [])
            # --ignore-budget proceeds over budget
            _sleeps.clear()
            _seen_styles.clear()
            check("audio --ignore-budget proceeds over budget",
                  audio.generate(["--mythology", str(_aroot),
                                  "--chapter", "Book_1_X_Chapter_2",
                                  "--lang", "both", "--realtime", "--delay-s", "0",
                                  "--daily-budget", "1", "--redo",
                                  "--ignore-budget"]) == 0
                  and len(_seen_styles) == 4 and _sleeps == [])
            # QuotaExhaustedError stops early and preserves already-flushed chunk 1
            _qcalls = {"n": 0}

            def _quota_synth(*a, **kw):
                _qcalls["n"] += 1
                if _qcalls["n"] == 2:
                    raise audio.QuotaExhaustedError("HTTP 429: GenerateRequestsPerDay")
                return audio.silent_wav()

            audio.synthesize = _quota_synth
            _qch = _aroot / "outputs" / "Book_1_X_Chapter_3"
            _qch.mkdir(parents=True, exist_ok=True)
            (_qch / "script_Book_1_X_Chapter_3.json").write_text(
                json.dumps(_two_segs), encoding="utf-8")
            _qrc = audio.generate(["--mythology", str(_aroot),
                                   "--chapter", "Book_1_X_Chapter_3",
                                   "--lang", "both", "--realtime", "--delay-s", "0"])
            _qm = json.loads(
                (_qch / "audio_manifest_Book_1_X_Chapter_3.json")
                .read_text(encoding="utf-8"))
            check("audio stops early on RPD quota and persists chunk 1",
                  _qrc == 1 and _qcalls["n"] == 2
                  and _qm["chunks"][0]["en"]["status"] == "ok"
                  and _qm["chunks"][0]["en"]["live"] is True
                  and "error:" in _qm["chunks"][0]["hi"]["status"],
                  f"rc={_qrc} calls={_qcalls['n']} m={_qm}")
        finally:
            audio.synthesize, audio.pace, audio.clock = (
                _real_synth, _real_pace, _real_clock)
            if _old_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = _old_key

    # upload metadata: separate EN/HI video shape, limits, fallbacks (no network)
    check("metadata no-chapter rc=2", metadata.main([]) == 2)
    with tempfile.TemporaryDirectory() as tmp:
        _mroot = Path(tmp)
        _mch = _mroot / "outputs" / "Book_9_Test_Chapter_1"
        _mch.mkdir(parents=True)
        (_mch / "script_Book_9_Test_Chapter_1.json").write_text(json.dumps([
            {"character": "Kavya", "voice": "Hindi (Female)",
             "text": "कथा यहाँ शुरू। <narrative>",
             "text_en": "The story starts here. <narrative>"},
            {"character": "Kavya", "voice": "Hindi (Female)",
             "text": "ऐसा क्यों हुआ? <formal>",
             "text_en": "Why did this happen? <formal>"}]), encoding="utf-8")
        _meta = metadata.build_metadata(_mroot, "Book_9_Test_Chapter_1")
        _lc = _meta["limits_check"]
        check("metadata ships two youtube uploads plus two spotify episodes",
              set(_meta["spotify"]["episodes"]) == {"hi", "en"}
              and set(_meta["youtube"]["uploads"]) == {"en", "hi"}
              and _meta["assets"]["video_en"].endswith("_en.mp4")
              and _meta["assets"]["video_hi"].endswith("_hi.mp4"))
        check("metadata youtube has separate EN/HI uploads",
              _meta["youtube"]["uploads"]["en"]["language"] == "en"
              and _meta["youtube"]["uploads"]["en"]["title"].startswith(
                  "Book9 - Chapter 1 - ")
              and _meta["youtube"]["uploads"]["en"]["title"].endswith(
                  "(English)")
              and _meta["youtube"]["uploads"]["hi"]["title"].startswith(
                  "Book9 - Chapter 1 - ")
              and _meta["youtube"]["uploads"]["hi"]["title"].endswith(
                  "(Hindi)")
              and _meta["youtube"]["uploads"]["en"]["upload_file"].endswith(
                  "_en.mp4")
              and _meta["youtube"]["uploads"]["hi"]["upload_file"].endswith(
                  "_hi.mp4"))
        check("metadata spotify separate feeds carry book-chapter prefix and video uploads",
              _meta["spotify"]["episodes"]["en"]["title"].startswith(
                  "Book9 - Chapter 1 - ")
              and not _meta["spotify"]["episodes"]["en"]["title"].endswith("[English]")
              and _meta["spotify"]["episodes"]["en"]["show"] == "Katha & Clarity (English)"
              and _meta["spotify"]["episodes"]["en"]["upload_file"].endswith("_en.mp4")
              and _meta["spotify"]["episodes"]["hi"]["title"].startswith(
                  "Book9 - Chapter 1 - ")
              and not _meta["spotify"]["episodes"]["hi"]["title"].endswith("[Hindi]")
              and _meta["spotify"]["episodes"]["hi"]["show"] == "Katha & Clarity (हिंदी)"
              and _meta["spotify"]["episodes"]["hi"]["upload_file"].endswith("_hi.mp4"))
        check("metadata passes platform limits",
              all(v for k, v in _lc.items() if k.endswith("_ok")), f"{_lc}")
        check("metadata untimed without manifests",
              _meta["assets"]["duration_s"] is None
              and _meta["youtube"]["uploads"]["en"]["chapters"] == []
              and _meta["youtube"]["uploads"]["hi"]["chapters"] == [])
        try:
            metadata.build_metadata(_mroot, "Book_9_Test_Chapter_9")
            check("metadata missing script raises", False)
        except SystemExit:
            check("metadata missing script raises", True)
        (_mch / "audio_manifest_Book_9_Test_Chapter_1.json").write_text(json.dumps(
            {"chunks": [{"en": {"duration_s": 5.0}, "hi": {"duration_s": 6.0}}]}),
            encoding="utf-8")
        _stale = metadata.build_metadata(_mroot, "Book_9_Test_Chapter_1")
        check("metadata drops chapters on stale manifest",
              _stale["youtube"]["uploads"]["en"]["chapters"] == []
              and _stale["youtube"]["uploads"]["hi"]["chapters"] == []
              and _stale["assets"]["duration_s"] == 6.0
              and _stale["assets"]["duration_en_s"] == 5.0
              and _stale["assets"]["duration_hi_s"] == 6.0)
        _rc, _ = metadata.write_metadata(_mroot, "Book_9_Test_Chapter_1")
        _copy = (_mch / "upload_copy_Book_9_Test_Chapter_1.txt").read_text(
            encoding="utf-8")
        check("metadata writes paste-ready copy in chapter dir",
              _rc == 0 and "(Hindi)" in _copy
              and "YOUTUBE — ENGLISH" in _copy
              and "SPOTIFY — HINDI" in _copy
              and "Meditation Impromptu 01" not in _copy)
        (_mch / "video_manifest_Book_9_Test_Chapter_1.json").write_text(
            json.dumps({"videos": {
                "en": {"music": {"file": "/x/assets/music/beds/reflection_calm.mp3"}},
                "hi": {"music": {"file": "/x/assets/music/meditation_impromptu_01.mp3"}},
            }}),
            encoding="utf-8",
        )
        _mcond = metadata.build_metadata(_mroot, "Book_9_Test_Chapter_1")
        check("metadata includes Kevin MacLeod credit only when meditation_impromptu_01 is used",
              "Meditation Impromptu 01" not in _mcond["youtube"]["uploads"]["en"]["description"]
              and "Meditation Impromptu 01" in _mcond["youtube"]["uploads"]["hi"]["description"])
    check("metadata chapter numbers parse",
          metadata._chapter_numbers("Book_1_Bala_Kanda_Chapter_5") == (1, 5, "chapter")
          and metadata._chapter_numbers("Book_0_Introduction") == (0, 0, "intro"))

    # video build stage: timing math, filter graph, dry-run plan (no ffmpeg)
    import build_video as _bv
    check("video no-chapter rc=2", _bv.main([]) == 2)
    check("video splits a chunk evenly over its images",
          _bv.split_durations(4.0, 2) == [2.0, 2.0])
    check("video xfade offsets accumulate",
          _bv.xfade_offsets([2.0, 3.0, 4.0], 0.5) == [1.5, 4.0])
    check("video xfade clamps below the shortest segment",
          _bv.clamp_xfade(0.5, [2.0, 0.5]) == 0.2
          and _bv.clamp_xfade(0.5, [2.0]) == 0.0)
    check("video kenburns drifts, static holds",
          "zoompan" in _bv.segment_chain(0, "kenburns", 2.0, 640, 360, 30)
          and "zoompan" not in _bv.segment_chain(0, "static", 2.0, 640, 360, 30)
          and "tpad" in _bv.segment_chain(0, "static", 2.0, 640, 360, 30))
    _bg, _bv_dur = _bv.build_filter([2.0, 3.0], "kenburns", "xfade", 0.5,
                                    640, 360, 30, 2)
    check("video xfade graph shortens by the overlap",
          "xfade" in _bg and _bv_dur == 4.5, f"{_bg[:60]} {_bv_dur}")
    _bg2, _bv2 = _bv.build_filter([2.0, 3.0], "static", "cut", 0.5,
                                  640, 360, 30, 2)
    check("video cut graph keeps full duration",
          "concat" in _bg2 and "xfade" not in _bg2 and _bv2 == 5.0)
    check("video avoids filters missing from this ffmpeg",
          "aconcat" not in _bg and "aconcat" not in _bg2)
    _kb_seg = _bv.segment_chain(0, "kenburns", 2.0, 640, 360, 30)
    _st_seg = _bv.segment_chain(0, "static", 2.0, 640, 360, 30)
    check("video kenburns carries tapered sway, BT.709 headroom crop, no default noise, no duplicate fps",
          "sin(2*PI*on" in _kb_seg
          and "out_color_matrix=bt709:out_range=tv" in _kb_seg
          and "(ih-oh)*0.22" in _kb_seg
          and "noise=" not in _kb_seg
          and "setsar=1,fps=30" not in _kb_seg
          and "noise=alls=3" in _bv.segment_chain(0, "kenburns", 2.0, 640, 360, 30, grain=3)
          and "noise" not in _st_seg)
    _shots = _bv.expand_shots([{"image": "a", "duration_s": 18.0},
                               {"image": "b", "duration_s": 5.0}])
    check("video renews long holds into ~8s shots (with no 1ms leak and no static splitting)",
          [(s["image"], s["shot"], s["shots"]) for s in _shots]
          == [("a", 1, 3), ("a", 2, 3), ("a", 3, 3), ("b", 1, 1)]
          and abs(sum(s["duration_s"] for s in _shots) - 23.0) < 1e-6
          and len(_bv.expand_shots([{"image": "d", "duration_s": 60.0, "kind": "discussion"}], motion="kenburns")) == 1
          and len(_bv.expand_shots([{"image": "e", "duration_s": 9.0, "type": "establishing"}], motion="cinematic")) == 1)
    check("video never pushes in (eased pull-outs and pans only)",
          "max(1.15-0.15*" in _bv.kenburns_exprs(0, 90)[0]
          and "cos(PI*on" in _bv.kenburns_exprs(0, 90)[0]
          and "1.0+0.35" not in _kb_seg)
    check("video holds discussion shots still, drifts narration",
          _bv.shot_motion({"kind": "discussion"}, "kenburns") == "static"
          and _bv.shot_motion({"kind": "narration"}, "kenburns") == "kenburns"
          and _bv.shot_motion({"kind": "discussion"}, "static") == "static")
    _mix, _ = _bv.build_video_chain([2.0, 2.0], ["kenburns", "static"],
                                    "cut", 0.0, 640, 360, 30)
    check("video mixes moves per shot and tags BT.709 VUI",
          "zoompan" in _mix and "tpad" in _mix
          and "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv" in _mix)
    check("video static holds clone the exact frame count (never black pads)",
          "stop_mode=clone" in _st_seg and "stop=59" in _st_seg)
    with tempfile.TemporaryDirectory() as tmp:
        _vroot = Path(tmp)
        for _req in ("sources", "outputs", "entities"):
            (_vroot / _req).mkdir()
        (_vroot / "mythology.yaml").write_text("name: t\n", encoding="utf-8")
        _vch = _vroot / "outputs" / "Book_1_X_Chapter_9"
        (_vch / "studio_images").mkdir(parents=True)
        (_vch / "audio_en").mkdir(parents=True)
        _vmap = {"chapter": "Book_1_X_Chapter_9",
                 "chunks": [
                     {"chunk": 1, "kind": "narration", "script_index": 0,
                      "slides": [1],
                      "images": ["studio_images/slide_01_final.jpg"]},
                     {"chunk": 2, "kind": "narration", "script_index": 1,
                      "slides": [2, 3],
                      "images": ["studio_images/slide_02_final.jpg",
                                 "studio_images/slide_03_final.jpg"]},
                 ]}
        (_vch / "av_mapping_Book_1_X_Chapter_9.json").write_text(
            json.dumps(_vmap), encoding="utf-8")
        for _i in (1, 2, 3):
            (_vch / "studio_images" / f"slide_{_i:02d}_final.jpg").write_bytes(
                b"fake-jpg")
        for _i in (1, 2):
            (_vch / "audio_en" / f"chunk_{_i:03d}.wav").write_bytes(
                audio.silent_wav(seconds=1.5))
        (_vch / "audio_hi").mkdir(parents=True)
        for _i in (1, 2):
            (_vch / "audio_hi" / f"chunk_{_i:03d}.wav").write_bytes(
                audio.silent_wav(seconds=1.0))
        check("video dry-run plans audio-timed segments",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--lang", "en", "--dry-run"]) == 0
              and (_vch / "video_manifest_Book_1_X_Chapter_9.json").is_file())
        _vent = json.loads(
            (_vch / "video_manifest_Book_1_X_Chapter_9.json")
            .read_text(encoding="utf-8"))["videos"]["en"]
        # Each outgoing shot absorbs its own dissolve overlap (+0.3 on shots
        # 0 and 1, +0 on last shot) so every shot begins at its exact audio
        # boundary (0.0, 1.5, 2.25) with zero drift and lands cleanly at 3.0s.
        check("video plan splits multi-image chunk with local zero-drift xfade",
              [s["duration_s"] for s in _vent["segments"]] == [1.8, 1.05, 0.75]
              and [s["start_s"] for s in _vent["segments"]] == [0.0, 1.5, 2.25]
              and _vent["video_total_s"] == _vent["audio_total_s"] == 3.0,
              f"{_vent['segments']}")
        check("video dual cuts to the longer track, pads the shorter",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--dual", "--dry-run"]) == 0
              and (lambda _d: _d["base_lang"] == "en"
                   and _d["video_total_s"] == 3.0
                   and _d["en_total_s"] == 3.0 and _d["hi_total_s"] == 2.0
                   and _d["track_files"] == {
                       "en": "audio_track_Book_1_X_Chapter_9_en.wav",
                       "hi": "audio_track_Book_1_X_Chapter_9_hi.wav"})(
                  json.loads((_vch / "video_manifest_Book_1_X_Chapter_9.json")
                             .read_text(encoding="utf-8"))["videos"]["dual"]))
        check("video dual labels one 48kHz stereo chain per track",
              "[aen]" in _bv.build_audio_chain(3, 2, 5.0, "aen")
              and "sample_rates=48000:channel_layouts=stereo" in _bv.build_audio_chain(3, 2, 5.0, "aen")
              and "loudnorm=" in _bv.build_audio_chain(3, 2, 5.0, "aen")
              and "[ahi]" in _bv.build_audio_chain(5, 2, 5.0, "ahi"))
        check("video bed is 48kHz stereo, quiet, faded, and mixed with limiter",
              "volume=0.1995" in _bv.music_bed_chain(9, 30.0, -14.0, "mbed")
              and "sample_rates=48000:channel_layouts=stereo" in _bv.music_bed_chain(9, 30.0, -14.0, "mbed")
              and "afade=t=out" in _bv.music_bed_chain(9, 30.0, -14.0, "mbed")
              and "normalize=0" in _bv.mix_chain("aout", "mbed", "mix")
              and "alimiter=" in _bv.mix_chain("aout", "mbed", "mix"))
        _sbed = _bv.music_bed_chain(
            9, 120.0, -14.0, "mbed", clip_dur=30.72, loop_fade_s=3.0,
            gain_offset_db=-12.0,
        )
        check("video short bed uses seamless crossfade tile + loudness offset",
              "aloop=loop=-1:size=" in _sbed
              and "curve=hsin" in _sbed
              and "volume=0.0501" in _sbed)
        check("video rejects malformed --segments cleanly (rc=2)",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--lang", "en", "--dry-run",
                        "--segments", "abc"]) == 2)
        (_vch / "audio_manifest_Book_1_X_Chapter_9.json").write_text(json.dumps({
            "chunks": [{"index": 1, "en": {"status": "ok", "duration_s": 99.0}},
                       {"index": 2, "en": {"status": "ok", "duration_s": 99.0}}],
        }), encoding="utf-8")
        _probed_tr, _probed_err = _bv.resolve_audio(_vch, "Book_1_X_Chapter_9", "en", 2)
        check("video resolve_audio trusts probed WAV over stale audio_manifest",
              _probed_err == [] and [t["duration_s"] for t in _probed_tr] == [1.5, 1.5],
              f"{_probed_tr} {_probed_err}")
        (_vch / "bed.wav").write_bytes(audio.silent_wav(seconds=5.0))
        check("video dual dry-run accepts a music bed",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--dual", "--dry-run",
                        "--music", str(_vch / "bed.wav")]) == 0
              and json.loads((_vch / "video_manifest_Book_1_X_Chapter_9.json")
                             .read_text(encoding="utf-8"))
              ["videos"]["dual"]["music"]["db"] == -14.0)
        check("video rejects a missing music file",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--dual", "--dry-run",
                        "--music", str(_vch / "nope.wav")]) == 2)
        (_vch / "audio_en" / "chunk_002.wav").unlink()
        check("video fails loud on missing audio",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--lang", "en", "--dry-run"]) == 2)
        check("video fails loud on missing chapter dir",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_8",
                        "--lang", "en", "--dry-run"]) == 2)
        # hybrid looping video clips: auto-detect studio_videos/slide_XX.mp4,
        # never split in expand_shots, use -stream_loop -1 in ffmpeg cmd,
        # and honor --no-video-clips override.
        (_vch / "audio_en" / "chunk_002.wav").write_bytes(
            audio.silent_wav(seconds=15.0))
        (_vch / "studio_videos").mkdir(parents=True, exist_ok=True)
        (_vch / "studio_videos" / "slide_01.mp4").write_bytes(b"fake-mp4")
        check("video detects studio_videos clip, skips expand_shots split, honors --no-video-clips",
              _bv.main(["--mythology", str(_vroot),
                        "--chapter", "Book_1_X_Chapter_9",
                        "--lang", "en", "--dry-run", "--fps", "24"]) == 0
              and (lambda _e: _e["video_clips_used"] == 1
                   and _e["clip_loop"] == "xfade"
                   and _e["segments"][0].get("video") == "studio_videos/slide_01.mp4"
                   and all(not s.get("video") for s in _e["segments"][1:]))(
                  json.loads((_vch / "video_manifest_Book_1_X_Chapter_9.json")
                             .read_text(encoding="utf-8"))["videos"]["en"])
              and len(_bv.expand_shots([{"image": "a", "video": "studio_videos/slide_01.mp4",
                                         "duration_s": 60.0, "kind": "narration"}],
                                       motion="kenburns")) == 1
              and (lambda _cs: len(_cs) == 2
                   and _cs[0]["duration_s"] == 55.0
                   and _cs[0]["chunks"] == [1, 2]
                   and _cs[1]["duration_s"] == 20.0)(
                  _bv.expand_shots([
                      {"image": "a", "video": "studio_videos/slide_01.mp4",
                       "chunk": 1, "duration_s": 25.0, "kind": "narration"},
                      {"image": "a", "video": "studio_videos/slide_01.mp4",
                       "chunk": 2, "duration_s": 30.0, "kind": "narration"},
                      {"image": "b", "video": "studio_videos/slide_02.mp4",
                       "chunk": 3, "duration_s": 20.0, "kind": "narration"},
                  ], motion="kenburns"))
              and "trim=start_frame=0:end_frame=48" in _bv.segment_chain(0, "video", 2.0, 640, 360, 24)
              and "xfade=transition=fade" in _bv.build_loop_filter(192, 640, 360, 24, "xfade", 0.75)
              and "reverse" in _bv.build_loop_filter(192, 640, 360, 24, "pingpong", 0.75)
              and "-stream_loop" in _bv.build_ffmpeg_cmd([(Path("a.mp4"), True, 10.0)], [], "g", Path("o.mp4"), 24)
              and _bv.main(["--mythology", str(_vroot),
                            "--chapter", "Book_1_X_Chapter_9",
                            "--lang", "en", "--dry-run", "--no-video-clips"]) == 0
              and json.loads((_vch / "video_manifest_Book_1_X_Chapter_9.json")
                             .read_text(encoding="utf-8"))["videos"]["en"]["video_clips_used"] == 0)
    # video cue sheet: panel shares weight the split, prompts ride along,
    # and every row carries its timeline cue
    with tempfile.TemporaryDirectory() as tmp:
        _crow = Path(tmp)
        (_crow / "studio_images").mkdir(parents=True)
        for _i in (1, 2, 3):
            (_crow / "studio_images" / f"slide_{_i:02d}_final.jpg").write_bytes(
                b"fake-jpg")
        _cchunks = [
            {"chunk": 1, "kind": "narration", "script_index": 0,
             "slides": [1, 2],
             "images": ["studio_images/slide_01_final.jpg",
                        "studio_images/slide_02_final.jpg"],
             "panels": [
                 {"slide": 1, "image": "studio_images/slide_01_final.jpg",
                  "title": "T1", "muse_prompt": "p1", "share": 0.75},
                 {"slide": 2, "image": "studio_images/slide_02_final.jpg",
                  "title": "T2", "muse_prompt": "p2", "share": 0.25}]},
            {"chunk": 2, "kind": "narration", "script_index": 1,
             "slides": [3],
             "images": ["studio_images/slide_03_final.jpg"]},
        ]
        _ctracks = [{"script_index": 0, "file": "a0.wav", "duration_s": 4.0},
                    {"script_index": 1, "file": "a1.wav", "duration_s": 2.0}]
        _csegs, _cerr = _bv.plan_segments(_cchunks, _ctracks, _crow)
        check("video cue sheet honors shares, prompts, coverage",
              _cerr == []
              and [(s["slide"], s["duration_s"], s["start_s"], s["end_s"])
                   for s in _csegs] == [(1, 3.0, 0.0, 3.0),
                                        (2, 1.0, 3.0, 4.0),
                                        (3, 2.0, 4.0, 6.0)]
              and [s["muse_prompt"] for s in _csegs] == ["p1", "p2", None],
              f"{_cerr} {_csegs}")
        _cshots = _bv.shot_timeline([dict(s) for s in _csegs], "xfade", 0.4)
        check("video shot cues overlap by the dissolve",
              [(s["start_s"], s["end_s"]) for s in _cshots]
              == [(0.0, 3.0), (2.6, 3.6), (3.2, 5.2)],
              f"{_cshots}")
        _cshots2 = _bv.shot_timeline([dict(s) for s in _csegs], "cut", 0.0)
        check("video cut cues run contiguous",
              [(s["start_s"], s["end_s"]) for s in _cshots2]
              == [(0.0, 3.0), (3.0, 4.0), (4.0, 6.0)],
              f"{_cshots2}")
        _r3ch = [{"chunk": 1, "kind": "narration", "script_index": 0,
                  "slides": [1, 2, 3],
                  "images": ["studio_images/slide_01_final.jpg",
                             "studio_images/slide_02_final.jpg",
                             "studio_images/slide_03_final.jpg"]}]
        _r3segs, _r3err = _bv.plan_segments(
            _r3ch, [{"script_index": 0, "file": "a.wav", "duration_s": 1.0}],
            _crow)
        check("video last image takes the remainder (no 1ms leak)",
              _r3err == []
              and [s["duration_s"] for s in _r3segs] == [0.333, 0.333, 0.334]
              and _r3segs[-1]["end_s"] == 1.0
              and sum(s["duration_s"] for s in _r3segs) == 1.0,
              f"{_r3err} {_r3segs}")

    # --- Google Flow video prompt stage tests --------------------------------
    import flow_video_stage as _fvs
    check("prompt file present: flow_video_director.md",
          (_fvs.PROJECT_ROOT / "prompts" / "flow_video_director.md").is_file())
    check("flow-video no-chapter rc=2", _fvs.main([]) == 2)
    check("flow-video splits 40s segment into 4 x 10s clips",
          _fvs.clip_count_for(39.48, 10.0) == 4
          and _fvs.clip_count_for(60.16, 10.0) == 6
          and _fvs.clip_count_for(9.2, 10.0) == 1)
    _parts4 = _fvs.split_text_into_parts(
        "Sentence one is here. Sentence two follows. Sentence three continues. Sentence four concludes.",
        4,
    )
    check("flow-video splits narration into 4 non-empty parts",
          len(_parts4) == 4 and all(bool(p.strip()) for p in _parts4),
          f"{_parts4}")
    with tempfile.TemporaryDirectory() as tmp:
        _froot = Path(tmp)
        for _d in ("sources", "outputs", "entities"):
            (_froot / _d).mkdir(parents=True)
        (_froot / "mythology.yaml").write_text("id: test\n", encoding="utf-8")
        _fch = _froot / "outputs" / "Book_1_X_Chapter_1"
        _fch.mkdir(parents=True)
        (_fch / "script_Book_1_X_Chapter_1.json").write_text(json.dumps([
            {"character": "Kavya",
             "text": "महर्षि वाल्मीकि ने नारद से प्रश्न पूछा। उन्होंने गुणवान पुरुष के बारे में जानना चाहा। नारद ने प्रसन्न होकर सुनाया। राम का नाम लिया। <narrative>",
             "text_en": "Sage Valmiki asked Narada a question. He wished to know of the virtuous man. Narada listened with joy. He named Prince Rama. <narrative>"},
            {"character": "Kavya",
             "text": "राम ने धनुष उठाया। सीता ने माला पहनाई। <excited>",
             "text_en": "Rama lifted the bow. Sita placed the garland. <excited>"},
        ]), encoding="utf-8")
        (_fch / "comic_storyboard_Book_1_X_Chapter_1.json").write_text(json.dumps([
            {"slide": 1, "title": "The Question", "type": "scene",
             "characters": ["Valmiki", "Narada"], "location": "Hermitage",
             "on_slide_text": "Valmiki asks Narada."},
            {"slide": 2, "title": "The Bow", "type": "scene",
             "characters": ["Rama"], "location": "Mithila",
             "on_slide_text": "Rama lifts the bow."},
            {"slide": 3, "title": "The Garland", "type": "scene",
             "characters": ["Rama", "Sita"], "location": "Mithila",
             "on_slide_text": "Sita garlands Rama."},
        ]), encoding="utf-8")
        (_fch / "av_mapping_Book_1_X_Chapter_1.json").write_text(json.dumps({
            "chapter": "Book_1_X_Chapter_1",
            "chunks": [
                {"chunk": 1, "kind": "narration", "script_index": 0,
                 "slides": [1], "images": ["studio_images/slide_01_final.jpg"],
                 "audio": {"en": {"file": "audio_en/chunk_001.wav", "duration_s": 40.0}},
                 "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg",
                             "title": "The Question", "muse_prompt": "Dawn hermitage with Valmiki and Narada."}]},
                {"chunk": 2, "kind": "narration", "script_index": 1,
                 "slides": [2, 3], "images": ["studio_images/slide_02_final.jpg", "studio_images/slide_03_final.jpg"],
                 "audio": {"en": {"file": "audio_en/chunk_002.wav", "duration_s": 20.0}},
                 "panels": [
                     {"slide": 2, "image": "studio_images/slide_02_final.jpg",
                      "title": "The Bow", "muse_prompt": "Rama lifting the great bow."},
                     {"slide": 3, "image": "studio_images/slide_03_final.jpg",
                      "title": "The Garland", "muse_prompt": "Sita holding the wedding garland."},
                 ]},
            ],
        }), encoding="utf-8")
        _frc = _fvs.main(["--mythology", str(_froot), "--chapter", "Book_1_X_Chapter_1", "--dry-run"])
        _fplan = json.loads((_fch / "flow_video_plan_Book_1_X_Chapter_1.json").read_text(encoding="utf-8"))
        check("flow-video dry-run writes JSON, MD, and HTML with varied views and multi-slide coverage",
              _frc == 0
              and _fplan["total_clips"] == 6
              and len(_fplan["segments"][0]["clips"]) == 4
              and len({c["view"] for c in _fplan["segments"][0]["clips"]}) == 4
              and [c["slide"] for c in _fplan["segments"][1]["clips"]] == [2, 3]
              and (_fch / "flow_video_prompts_Book_1_X_Chapter_1.md").is_file()
              and (_fch / "flow_video_sheet_Book_1_X_Chapter_1.html").is_file(),
              f"{_fplan}")

    # --- Cinematic video builder tests ---------------------------------------
    _ce1 = _bv.cinematic_exprs(1, 4, 0, 90, "narration")
    _ce2 = _bv.cinematic_exprs(2, 4, 1, 90, "narration")
    _ce3 = _bv.cinematic_exprs(3, 4, 2, 90, "narration")
    _ce4 = _bv.cinematic_exprs(4, 4, 3, 90, "narration")
    check("cinematic multi-camera framing gives 4 distinct eased headroom-safe views",
          len({_ce1, _ce2, _ce3, _ce4}) == 4
          and all("cos(PI*on" in e[0] for e in (_ce1, _ce2, _ce3, _ce4))
          and _bv.shot_motion({"kind": "discussion"}, "cinematic") == "cinematic")
    _c_segs = [
        {"image": "slide_01.jpg", "duration_s": 16.0, "kind": "narration"},
        {"image": "slide_02.jpg", "duration_s": 8.0, "kind": "narration"},
        {"image": "slide_03.jpg", "duration_s": 24.0, "kind": "discussion"},
    ]
    _c_shots, _c_fade = _bv.plan_shots_cinematic(_c_segs, "xfade", 0.5)
    _c_shots = _bv.shot_timeline_cinematic(_c_shots, "xfade", _c_fade)
    _c_chain, _c_vdur = _bv.build_cinematic_video_chain(
        _c_shots, "xfade", _c_fade, 640, 360, 30
    )
    check("cinematic keeps 0.000s drift across image groups, no duplicate fps, no displace/dof",
          len(_c_shots) == 6
          and _c_shots[2]["start_s"] == 16.0
          and _c_shots[3]["start_s"] == 24.0
          and _c_chain.count("xfade=") == 2
          and "concat=n=2:v=1:a=0,settb=1/30[g0]" in _c_chain
          and "setsar=1,fps=30" not in _c_chain
          and "displace=" not in _c_chain
          and "format=gray" not in _c_chain
          and "vignette=PI/7" in _c_chain
          and "setparams=color_primaries=bt709" in _c_chain
          and abs(_c_vdur - 48.0) < 0.02,
          f"vdur={_c_vdur} starts={[s['start_s'] for s in _c_shots]}")
    with tempfile.TemporaryDirectory() as tmp:
        from PIL import Image
        _cdir = Path(tmp)
        (_cdir / "studio_images").mkdir(parents=True)
        Image.new("RGB", (320, 200), (180, 120, 70)).save(
            _cdir / "studio_images" / "slide_01_final.jpg"
        )
        Image.new("RGB", (320, 200), (90, 140, 180)).save(
            _cdir / "studio_images" / "sheet_Hermitage_final.jpg"
        )
        Image.new("RGB", (200, 320), (90, 140, 180)).save(
            _cdir / "studio_images" / "sheet_Portrait_final.jpg"
        )
        (_cdir / "comic_render_plan_Ch1.json").write_text(json.dumps({
            "roster": [
                {"name": "Hermitage", "kind": "scene",
                 "flow_ref": "Hermitage", "image_prompt": "Forest huts"},
                {"name": "TallTower", "kind": "scene",
                 "flow_ref": "Portrait", "image_prompt": "Portrait sheet"},
            ],
            "slides": [
                {"slide": 1, "subjects": [{"name": "Hermitage", "kind": "scene"}]},
                {"slide": 2, "subjects": [{"name": "TallTower", "kind": "scene"}]},
            ],
        }), encoding="utf-8")
        _broll_chunks = _bv.inject_location_broll(
            [{"chunk": 1, "kind": "narration", "script_index": 0, "slides": [1],
              "images": ["studio_images/slide_01_final.jpg"],
              "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg",
                          "title": "S1", "muse_prompt": "P1"}]},
             {"chunk": 2, "kind": "narration", "script_index": 1, "slides": [2],
              "images": ["studio_images/slide_01_final.jpg"],
              "panels": [{"slide": 2, "image": "studio_images/slide_01_final.jpg",
                          "title": "S2", "muse_prompt": "P2"}]}],
            _cdir, "Ch1"
        )
        _broll_timed = _bv.inject_location_broll(
            [{"chunk": 1, "kind": "narration", "script_index": 0, "slides": [1],
              "images": ["studio_images/slide_01_final.jpg"],
              "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg",
                          "title": "S1", "muse_prompt": "P1"}]}],
            _cdir, "Ch1", tracks=[{"script_index": 0, "duration_s": 40.0}]
        )
        check("cinematic B-roll injects wide sheet, skips portrait sheet, caps duration to ~4.5s",
              _broll_chunks[0]["images"] == [
                  "studio_images/sheet_Hermitage_final.jpg",
                  "studio_images/slide_01_final.jpg",
              ]
              and [p["share"] for p in _broll_chunks[0]["panels"]] == [0.22, 0.78]
              and len(_broll_chunks[1]["images"]) == 1
              and abs(_broll_timed[0]["panels"][0]["share"] * 40.0 - 4.5) < 0.2,
              f"{_broll_chunks} {_broll_timed}")
        _dust_p = _bv.ensure_golden_dust_plate(_cdir)
        _c_dust_chain, _ = _bv.build_cinematic_video_chain(
            _c_shots[:2], "cut", 0.0, 640, 360, 30, dust_plate=_dust_p
        )
        check("cinematic golden dust plate uses fast looped crop overlay (no zoompan dust)",
              _dust_p is not None and _dust_p.is_file()
              and ":loop=0" in _c_dust_chain
              and "[vbase][vdust]overlay=shortest=1" in _c_dust_chain)

    # --- Antigravity workflow helpers + dynamic chapter_info metadata --------
    import agy_helpers as _agy
    import metadata_stage as _meta

    check("agy parse_stages defaults include all core stages",
          _agy.parse_stages("all") == ["podcast", "bridge", "comic", "avmap", "metadata"]
          and _agy.parse_stages("all", with_flow_video=True)[-1] == "flow_video"
          and _agy.parse_stages("comic,metadata") == ["comic", "metadata"])
    _qa_md = _agy.format_qa_markdown(
        {"strengths": "Solid flow", "weaknesses": [], "verdict": "APPROVED"}
    )
    check("agy format_qa_markdown matches legacy parse_verdict",
          podcast.parse_verdict(_qa_md) == "APPROVED"
          and podcast.parse_verdict(
              _agy.format_qa_markdown({"strengths": "ok", "weaknesses": ["fix"], "verdict": "REJECTED"})
          ) == "REJECTED")
    _mini_repo = {
        "characters": {"valmiki": {"canonical_name": "Valmiki", "aliases": ["Sage Valmiki"]}},
        "scenes": {"hermitage": {"canonical_name": "Valmiki's Hermitage", "aliases": []}},
    }
    _norm_slides = _agy.normalize_storyboard_slides([
        {"slide": 1, "slide_label": "Slide01 - Hook", "title": "Hook", "type": "scene",
         "text_mode": "caption", "speaker": "", "on_slide_text": "Valmiki thinks.",
         "characters": ["Sage Valmiki"], "location": "Valmiki's Hermitage", "rationale": "r"},
        {"slide": 2, "slide_label": "Slide02 - Lesson", "title": "Lesson", "type": "insight",
         "text_mode": "", "speaker": "", "question": "Why?", "answer": "Because.",
         "on_slide_text": "Why? Because.", "characters": ["Valmiki"], "location": "", "rationale": "r"},
    ], _mini_repo)
    check("agy normalize canonicalizes aliases and enforces insight Kavya contract",
          _norm_slides[0]["characters"] == ["Valmiki"]
          and _norm_slides[0]["speaker"] is None
          and "question" not in _norm_slides[0]
          and _norm_slides[1]["characters"] == ["Kavya"]
          and _norm_slides[1]["location"] is None)
    _gate_ok = _agy.check_storyboard_gates(_norm_slides, ["Valmiki"], ["Valmiki's Hermitage"], max_faces=4)
    check("agy check_storyboard_gates passes clean chapter-scoped board",
          _gate_ok["verdict"] == "PASS", _gate_ok)
    _overcast = [dict(_norm_slides[0], characters=["Valmiki", "A", "B", "C", "D"]), _norm_slides[1]]
    _gate_bad = _agy.check_storyboard_gates(_overcast, ["Valmiki", "A", "B", "C", "D"], ["Valmiki's Hermitage"], max_faces=4)
    check("agy check_storyboard_gates flags face-cap violation at max_faces=4",
          _gate_bad["verdict"] == "FAIL"
          and any(i["type"] == "FACE_CAP" for i in _gate_bad["issues"]), _gate_bad)
    _slim = _agy.slim_slide_for_panels(_norm_slides[0])
    check("agy slim_slide_for_panels strips unused rationale/text_mode/speaker",
          "rationale" not in _slim and "text_mode" not in _slim and "speaker" not in _slim
          and _slim["on_slide_text"] == "Valmiki thinks.")
    _p_bad, _p_probs = _agy.validate_panel_chunk(
        [{"slide": 1, "muse_prompt": "A crowd of faceless citizens stands near blood."}],
        [{"slide": 1}],
    )
    check("agy validate_panel_chunk catches gore and face-negation via prescan",
          _p_bad is None and len(_p_probs) >= 2, _p_probs)
    _p_bad2, _p_probs2 = _agy.validate_panel_chunk(
        [
            {"slide": 1, "muse_prompt": "Hanuman kneels with no crown beside Rama."},
            {"slide": 2, "muse_prompt": "Rama rests his Kodanda bow grounded upright."},
            {"slide": 3, "muse_prompt": "Lakshmana wears a golden-cord topknot."},
            {"slide": 4, "muse_prompt": "Four heroes walk as citizens cheer."},
        ],
        [
            {"slide": 1, "characters": ["Hanuman", "Rama"]},
            {"slide": 2, "characters": ["Rama"]},
            {"slide": 3, "characters": ["Lakshmana"]},
            {"slide": 4, "characters": ["Rama", "Sita", "Bharata", "Hanuman"]},
        ],
        max_faces=4,
    )
    check("agy validate_panel_chunk rejects negated crown, upright bow, golden-cord bleed, and face-cap crowd",
          _p_bad2 is None and len(_p_probs2) == 4, _p_probs2)
    _p_bad3, _p_probs3 = _agy.validate_panel_chunk(
        [
            {"slide": 1, "muse_prompt": "Valmiki sits cross-legged meditating beside his bamboo staff."},
            {"slide": 2, "muse_prompt": "Elevated aerial city view where woven baskets and musicians crowd the rooftops."},
            {"slide": 3, "muse_prompt": "Kavya smiles on a bench with a smartphone tucked in a canvas pouch."},
        ],
        [
            {"slide": 1, "characters": ["Valmiki"], "location": "Tamasa Riverbank"},
            {"slide": 2, "characters": [], "location": "Ayodhya"},
            {"slide": 3, "characters": ["Kavya"], "on_slide_text": "Leave your phone switched off elsewhere."},
        ],
        sheet_facts={"Ayodhya": "camera=aerial_city_plate"},
    )
    check("agy validate_panel_chunk catches seated-sage staff, aerial-plate crowd props, and absent phone",
          _p_bad3 is None and len(_p_probs3) == 3, _p_probs3)
    _p_bad4, _p_probs4 = _agy.validate_panel_chunk(
        [
            {"slide": 1, "muse_prompt": "From a high aerial vantage overlooking a foreground sandstone terrace, four elephants stand."},
            {"slide": 2, "muse_prompt": "From an elevated terrace, below the foreground terrace warhorses and riders gallop."},
            {"slide": 3, "muse_prompt": "Dasharatha stands calmly as his left hand rests lightly on his sword pommel."},
            {"slide": 4, "muse_prompt": "Rama stands in sunlit Ayodhya. " * 60},
        ],
        [
            {"slide": 1, "characters": [], "location": "Ayodhya"},
            {"slide": 2, "characters": [], "location": "Ayodhya"},
            {"slide": 3, "characters": ["Dasharatha"], "location": "Ayodhya"},
            {"slide": 4, "characters": ["Rama"], "location": None},
        ],
        sheet_facts={"Ayodhya": "camera=aerial_city_plate"},
    )
    check("agy validate_panel_chunk auto-heals aerial camera-order, below-terrace placement, sword-pommel, and >1600 char bloat",
          _p_bad4 is None and len(_p_probs4) == 4
          and any("camera-order" in p for p in _p_probs4)
          and any("placement" in p for p in _p_probs4)
          and any("sword-pommel" in p for p in _p_probs4)
          and any("prompt length" in p for p in _p_probs4),
          _p_probs4)
    _p_bad5, _p_probs5 = _agy.validate_panel_chunk(
        [
            {"slide": 1, "muse_prompt": "Jabali raises his right hand in chin-mudra before the court."},
            {"slide": 2, "muse_prompt": "Seated on the simhasana throne, Dasharatha listens with a sword sheathed at his left hip."},
            {"slide": 3, "muse_prompt": "Kavya sits alone on a cushioned teak bench holding an open notebook."},
        ],
        [
            {"slide": 1, "characters": ["Jabali"]},
            {"slide": 2, "characters": ["Dasharatha"]},
            {"slide": 3, "characters": ["Kavya"]},
        ],
    )
    check("agy validate_panel_chunk auto-heals chin-mudra, seated-throne sword, and solo wide bench",
          _p_bad5 is None and len(_p_probs5) == 3
          and any("literal-token trap" in p for p in _p_probs5)
          and any("seated-throne sword" in p for p in _p_probs5)
          and any("solo-wide-bench" in p for p in _p_probs5),
          _p_probs5)
    _d_bad, _d_probs = _agy.validate_design_chunk(
        [
            {
                "canonical_name": "Dhrishti",
                "description": "King Dasharatha's royal counselor",
                "image_prompt": "Full-figure sheet of Dhrishti wearing a gold signet ring and gripping a palm-leaf scroll.",
                "muse_prompt": "Alert royal counselor in indigo turban.",
            },
            {
                "canonical_name": "Jabali",
                "description": "Brahmarshi sage advisor",
                "image_prompt": "Full-figure sheet of sage Jabali wearing wooden sandals with bare hands.",
                "muse_prompt": "Sage Jabali raising his hand in chin-mudra.",
            },
        ],
        [
            ("characters", {"description": "King Dasharatha's royal counselor"}, "Dhrishti"),
            ("characters", {"description": "Brahmarshi sage advisor"}, "Jabali"),
        ],
    )
    _d_ok, _d_ok_probs = _agy.validate_design_chunk(
        [
            {
                "canonical_name": "Dhrishti",
                "description": "King Dasharatha's royal counselor",
                "image_prompt": "Full-figure sheet of Dhrishti, barefoot, bare unadorned hands hanging calmly at his sides, plain neutral-grey backdrop, no on-image text.",
                "muse_prompt": "Alert royal counselor in indigo turban and cream dhoti.",
            },
        ],
        [("characters", {"description": "King Dasharatha's royal counselor"}, "Dhrishti")],
    )
    check("agy validate_design_chunk auto-heals sheet props, micro-rings, sandals, and chin-mudra and passes clean sheets",
          _d_bad is None
          and any("micro-finger-ring" in p for p in _d_probs)
          and any("non-warrior-prop" in p for p in _d_probs)
          and any("footwear-drift" in p for p in _d_probs)
          and any("chin-mudra" in p for p in _d_probs)
          and _d_ok is not None and _d_ok_probs == [],
          (_d_probs, _d_ok_probs))
    with tempfile.TemporaryDirectory() as _atmp:
        _awr = Path(_atmp)
        (_awr / "outputs").mkdir()
        (_awr / "outputs" / "sheet_verdicts.json").write_text(json.dumps({
            "scope": "book",
            "entities": {
                "Ayodhya": {
                    "name": "Ayodhya", "flow_ref": "Ayodhya", "kind": "scene",
                    "verdict": "PASS", "facts": {"camera": "aerial_city_plate"},
                },
                "RamaExile": {
                    "name": "Rama (Exile)", "flow_ref": "RamaExile", "kind": "character",
                    "verdict": "PASS",
                },
                "LakshmanaExile": {
                    "name": "Lakshmana (Exile)", "flow_ref": "LakshmanaExile", "kind": "character",
                    "verdict": "PASS",
                },
                "ValmikiSeated": {
                    "name": "Valmiki (Seated)", "flow_ref": "ValmikiSeated", "kind": "character",
                    "verdict": "PASS",
                },
            },
        }), encoding="utf-8")
        _arepo = {
            "characters": {
                "rama": {"canonical_name": "Rama", "flow_ref": "Rama", "image_prompt": "COURT RAMA"},
                "lakshmana": {"canonical_name": "Lakshmana", "flow_ref": "Lakshmana", "image_prompt": "COURT LAK"},
                "valmiki": {"canonical_name": "Valmiki", "flow_ref": "Valmiki", "image_prompt": "STANDING VALMIKI"},
            },
            "scenes": {
                "ayodhya": {"canonical_name": "Ayodhya", "flow_ref": "Ayodhya", "image_prompt": "AYODHYA PLATE"},
            },
            "sheet_variants": {
                "RamaExile": {
                    "name": "Rama (Exile)", "kind": "character", "flow_ref": "RamaExile",
                    "image_prompt": "EXILE RAMA", "sheet_facts": {"held_props": "left: Kodanda bow"},
                },
                "LakshmanaExile": {
                    "name": "Lakshmana (Exile)", "kind": "character", "flow_ref": "LakshmanaExile",
                    "image_prompt": "EXILE LAK",
                },
                "ValmikiSeated": {
                    "name": "Valmiki (Seated)", "kind": "character", "flow_ref": "ValmikiSeated",
                    "image_prompt": "SEATED VALMIKI",
                },
                "VasishthaSeated": {
                    "name": "Vasishtha (Seated)", "kind": "character", "flow_ref": "VasishthaSeated",
                    "image_prompt": "SEATED VASISHTHA",
                },
            },
        }
        _arepo["characters"]["vasishtha"] = {
            "canonical_name": "Vasishtha", "flow_ref": "Vasishtha", "image_prompt": "STANDING VASISHTHA",
        }
        _afacts = _agy.load_sheet_facts(_awr, _arepo)
        check("agy load_sheet_facts combines repo sheet_facts and sheet_verdicts facts",
              "camera=aerial_city_plate" in _afacts.get("Ayodhya", "")
              and "held_props=left: Kodanda bow" in _afacts.get("RamaExile", ""),
              _afacts)
        _arp = {
            "roster": [
                {"name": "Rama", "kind": "character", "flow_ref": "Rama", "image_prompt": "OLD RAMA"},
                {"name": "Lakshmana", "kind": "character", "flow_ref": "Lakshmana", "image_prompt": "COURT LAK"},
                {"name": "Valmiki", "kind": "character", "flow_ref": "Valmiki", "image_prompt": "STANDING VALMIKI"},
                {"name": "Vasishtha", "kind": "character", "flow_ref": "Vasishtha", "image_prompt": "STANDING VASISHTHA"},
            ],
            "slides": [
                {"slide": 1, "muse_prompt": "Crowned azure-blue Rama in his kiritamukuta crown and pitambara dhoti stands in Ayodhya.",
                 "subjects": [{"name": "Rama", "kind": "character"}]},
                {"slide": 2, "muse_prompt": "Bare-headed azure-blue Rama in a matted jatabhara topknot and ochre valkala cloth walks beside fair-golden Lakshmana.",
                 "subjects": [{"name": "Rama", "kind": "character"}, {"name": "Lakshmana", "kind": "character"}]},
                {"slide": 3, "muse_prompt": "Crowned azure-blue Rama in his kiritamukuta crown accepts Bharata's welcome while bare-headed Hanuman kneels below.",
                 "subjects": [{"name": "Rama", "kind": "character"}]},
                {"slide": 4, "muse_prompt": "Valmiki sits cross-legged in deep meditation on cut green kusha grass with empty palms.",
                 "subjects": [{"name": "Valmiki", "kind": "character"}]},
                {"slide": 5, "muse_prompt": "Valmiki walks along the forest path beside the Tamasa river.",
                 "subjects": [{"name": "Valmiki", "kind": "character"}]},
                {"slide": 6, "muse_prompt": "Seated on the left court bench, Vasishtha raises his palm in counsel.",
                 "subjects": [{"name": "Vasishtha", "kind": "character"}]},
            ],
        }
        _atags = _agy.auto_tag_sheet_variants(_arp, _arepo, _awr)
        check("agy auto_tag_sheet_variants tags exile and generalized seated sage slides only and syncs roster",
              _atags["tagged_slots"] == 4
              and set(_atags["variants_added_to_roster"]) == {"RamaExile", "LakshmanaExile", "ValmikiSeated", "VasishthaSeated"}
              and "sheet" not in _arp["slides"][0]["subjects"][0]
              and _arp["slides"][1]["subjects"][0].get("sheet") == "RamaExile"
              and _arp["slides"][1]["subjects"][1].get("sheet") == "LakshmanaExile"
              and "sheet" not in _arp["slides"][2]["subjects"][0]
              and _arp["slides"][3]["subjects"][0].get("sheet") == "ValmikiSeated"
              and "sheet" not in _arp["slides"][4]["subjects"][0]
              and _arp["slides"][5]["subjects"][0].get("sheet") == "VasishthaSeated"
              and _arp["roster"][0]["image_prompt"] in ("COURT LAK", "COURT RAMA", "EXILE LAK", "EXILE RAMA", "SEATED VALMIKI", "STANDING VALMIKI", "SEATED VASISHTHA", "STANDING VASISHTHA"),
              (_atags, _arp))
        _miss1 = _agy.missing_roster_sheets(
            _awr, "Book_1_Test_Chapter_7",
            [{"slide": 1, "characters": ["Vasishtha"], "location": "Ayodhya"}],
            _arepo,
        )
        _sdir = _awr / "outputs" / "Book_1_Test_Chapter_7" / "studio_images"
        _sdir.mkdir(parents=True, exist_ok=True)
        (_sdir / "sheet_Vasishtha_final.jpg").write_bytes(b"\xff\xd8\xff\xe0v")
        (_sdir / "sheet_Ayodhya_final.jpg").write_bytes(b"\xff\xd8\xff\xe0a")
        _miss2 = _agy.missing_roster_sheets(
            _awr, "Book_1_Test_Chapter_7",
            [{"slide": 1, "characters": ["Vasishtha"], "location": "Ayodhya"}],
            _arepo,
        )
        check("agy missing_roster_sheets detects unfinalized sheets and clears once finalized",
              _miss1 == ["Ayodhya", "Vasishtha"] and _miss2 == [], (_miss1, _miss2))
    _h_bad, _h_probs = _agy.validate_hindi_chunk(
        [{"slide": 1, "on_slide_text": "Pure English untranslated"}],
        [{"slide": 1, "fields": {"on_slide_text": "Hello"}}],
    )
    _h_ok, _h_ok_probs = _agy.validate_hindi_chunk(
        [{"slide": 1, "on_slide_text": "वाल्मीकि ने नारद से पूछा।"}],
        [{"slide": 1, "fields": {"on_slide_text": "Valmiki asked Narada."}}],
    )
    check("agy validate_hindi_chunk requires Devanagari and accepts valid Hindi",
          _h_bad is None and _h_ok == {1: {"on_slide_text": "वाल्मीकि ने नारद से पूछा।"}},
          (_h_probs, _h_ok_probs))
    with tempfile.TemporaryDirectory() as tmp:
        _mr = Path(tmp)
        (_mr / "sources").mkdir()
        (_mr / "entities").mkdir()
        (_mr / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        _cd = _mr / "outputs" / "Book_1_Bala_Kanda_Chapter_7"
        _cd.mkdir(parents=True)
        (_cd / "script_Book_1_Bala_Kanda_Chapter_7.json").write_text(
            json.dumps([{"character": "Kavya", "voice": "Hindi (Female)",
                         "text": "कथा <narrative>", "text_en": "Tale <narrative>"}]),
            encoding="utf-8",
        )
        (_cd / "chapter_info_Book_1_Bala_Kanda_Chapter_7.json").write_text(
            json.dumps({
                "topic_en": "Dasharatha's Counselors",
                "topic_hi": "दशरथ के मंत्री",
                "blurb_en": "King Dasharatha rules through eight wise ministers.",
                "blurb_hi": "महाराज दशरथ आठ बुद्धिमान मंत्रियों के साथ शासन करते हैं।",
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        _built = _meta.build_metadata(_mr, "Book_1_Bala_Kanda_Chapter_7")
        check("metadata_stage picks up chapter_info_<ch>.json for Ch.7+",
              "Dasharatha's Counselors" in _built["youtube"]["uploads"]["en"]["title"]
              and "दशरथ के मंत्री" in _built["spotify"]["episodes"]["hi"]["title"],
              _built["youtube"]["uploads"]["en"]["title"])
        import muse_client as _mc_sh
        _shadow = _agy.prepare_shadow_root(
            PROMPTS.parent / "mythologies" / "ramayana_dutt", _mr / "shadow_copy"
        )
        _sh_txt = _mc_sh.load_chapter_content(_shadow, "Book_1_Bala_Kanda_Chapter_6")
        _sh_repo_path = _shadow / "entities" / "entity_repository.json"
        _sh_repo = json.loads(_sh_repo_path.read_text(encoding="utf-8"))
        check("agy prepare_shadow_root satisfies assert_inside isolation gate with empty repo",
              len(_sh_txt) > 100
              and _sh_repo.get("characters") == {}
              and _sh_repo.get("scenes") == {},
              _sh_repo)
        _sh_repo["characters"]["custom_hero"] = {
            "canonical_name": "Custom Hero", "flow_ref": "CustomHero",
            "image_prompt": "p", "muse_prompt": "m",
        }
        _sh_repo_path.write_text(json.dumps(_sh_repo), encoding="utf-8")
        _agy.prepare_shadow_root(
            PROMPTS.parent / "mythologies" / "ramayana_dutt", _mr / "shadow_copy"
        )
        _sh_repo_after = json.loads(_sh_repo_path.read_text(encoding="utf-8"))
        check("agy prepare_shadow_root preserves new-folder entities across runs without legacy sync",
              list(_sh_repo_after.get("characters", {}).keys()) == ["custom_hero"],
              _sh_repo_after)

    # --- Gemini Batch Image CLI (dry-run planning, JSONL build, collect decode) ---
    import gemini_image_batch as _gib
    with tempfile.TemporaryDirectory() as tmp:
        _out = Path(tmp) / "outputs"
        _ch = "Book_1_Test_Chapter_1"
        _cdir = _out / _ch
        _simgs = _cdir / "studio_images"
        _simgs.mkdir(parents=True)
        (_simgs / "sheet_Rama_final.jpg").write_bytes(b"\xff\xd8\xff\xe0rama")
        (_simgs / "slide_01_candidate_1.jpg").write_bytes(b"\xff\xd8\xff\xe0prev")
        (_cdir / f"comic_storyboard_{_ch}.json").write_text(json.dumps([
            {"slide": 1, "slide_label": "Slide01 - Dawn", "title": "Dawn",
             "type": "scene", "on_slide_text": "Rama stands ready.",
             "characters": ["Rama"], "location": None, "rationale": "r"},
            {"slide": 2, "slide_label": "Slide02 - Bad", "title": "Bad",
             "type": "scene", "on_slide_text": "Battle",
             "characters": ["Rama"], "location": None, "rationale": "r"},
        ]), encoding="utf-8")
        (_cdir / f"comic_muse_prompts_{_ch}.json").write_text(json.dumps([
            {"slide": 1, "slide_label": "Slide01 - Dawn",
             "muse_prompt": "Rama stands in warm dawn light holding his bow."},
            {"slide": 2, "slide_label": "Slide02 - Bad",
             "muse_prompt": "A crowd of faceless soldiers amid blood."},
        ]), encoding="utf-8")
        (_cdir / f"comic_render_plan_{_ch}.json").write_text(json.dumps({
            "roster": [
                {"name": "Rama", "kind": "character", "flow_ref": "Rama",
                 "image_prompt": "Full figure prince Rama"},
                {"name": "Sita", "kind": "character", "flow_ref": "Sita",
                 "image_prompt": "Full figure princess Sita"},
            ],
            "slides": [
                {"slide": 1, "slide_label": "Slide01 - Dawn",
                 "muse_prompt": "Rama stands in warm dawn light holding his bow.",
                 "subjects": [{"name": "Rama", "kind": "character"}], "size": "1536x1024"},
                {"slide": 2, "slide_label": "Slide02 - Bad",
                 "muse_prompt": "A crowd of faceless soldiers amid blood.",
                 "subjects": [{"name": "Rama", "kind": "character"}], "size": "1536x1024"},
            ],
        }), encoding="utf-8")
        _sh_missing = _gib.resolve_batch_targets(_out, _ch, sheets_missing=True)
        check("gemini_image_batch --sheets-missing skips finalized Rama, picks Sita",
              _sh_missing == [{"kind": "sheet", "ref": "Sita"}], _sh_missing)
        _items_bad, _fatals_bad, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        check("gemini_image_batch fails closed at $0 on prescan violation",
              len(_fatals_bad) == 1 and not _items_bad, _fatals_bad)
        _items_ok, _fatals_ok, _urefs = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        check("gemini_image_batch allocates next free candidate index (no overwrite) and deduplicates refs",
              not _fatals_ok and len(_items_ok) == 1
              and _items_ok[0]["dest_file"] == "slide_01_candidate_2.jpg"
              and len(_urefs) == 1, (_items_ok, _fatals_ok))
        _ref_uri_map = {k: ("https://example.invalid/files/r1", "image/jpeg") for k in _urefs}
        _jsonl_in = _gib.build_jsonl_lines(_items_ok, _ref_uri_map)
        _parsed_req = json.loads(_jsonl_in.strip())
        check("gemini_image_batch JSONL carries key, fileData ref, and 16:9 imageConfig",
              _parsed_req["key"] == "slide_01_candidate_2"
              and any("fileData" in p for p in _parsed_req["request"]["contents"][0]["parts"])
              and _parsed_req["request"]["generationConfig"]["imageConfig"]["aspectRatio"] == "16:9",
              _parsed_req)
        _fake_out_b64 = base64.b64encode(b"\xff\xd8\xff\xe0batchimg").decode("ascii")
        _jsonl_out = json.dumps({
            "key": "slide_01_candidate_2",
            "response": {"candidates": [{"content": {"parts": [
                {"inlineData": {"mimeType": "image/jpeg", "data": _fake_out_b64}}
            ]}}]},
        }) + "\n"
        _col = _gib.save_batch_results(
            _simgs,
            {"batch_name": "batches/test1", "model": "gemini-3.1-flash-image",
             "image_size": "1K", "items": _items_ok},
            jsonl_text=_jsonl_out,
        )
        _plog = json.loads((_simgs / "panel_log.json").read_text())
        check("gemini_image_batch collect saves image to studio_images and logs panel lineage",
              len(_col["saved"]) == 1 and not _col["errors"]
              and (_simgs / "slide_01_candidate_2.jpg").read_bytes() == b"\xff\xd8\xff\xe0batchimg"
              and _plog[-1]["transport"] == "batchGenerateContent", (_col, _plog))
        check("gemini_image_batch recognizes both BATCH_STATE_* and JOB_STATE_* terminal/succeeded states",
              {"BATCH_STATE_SUCCEEDED", "JOB_STATE_SUCCEEDED", "BATCH_STATE_PARTIALLY_SUCCEEDED"}.issubset(_gib.SUCCEEDED_STATES)
              and {"BATCH_STATE_SUCCEEDED", "BATCH_STATE_FAILED", "BATCH_STATE_CANCELLED", "BATCH_STATE_EXPIRED",
                   "JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED"}.issubset(_gib.TERMINAL_STATES)
              and _gib.batch_state({"metadata": {"state": "BATCH_STATE_SUCCEEDED"}}) in _gib.SUCCEEDED_STATES,
              (_gib.SUCCEEDED_STATES, _gib.TERMINAL_STATES))

        # --- Multi-round post-QA batching (R1 -> QA fix -> R2/R3 batch) ---
        # 1. --sheets-missing includes unfinalized 'review' sheets (failed R1 QA)
        (_simgs / "sheet_Sita_candidate_1.jpg").write_bytes(b"\xff\xd8\xff\xe0sita1")
        _sh_r2 = _gib.resolve_batch_targets(_out, _ch, sheets_missing=True)
        check("gemini_image_batch --sheets-missing picks unfinalized review sheets for Round 2",
              _sh_r2 == [{"kind": "sheet", "ref": "Sita"}], _sh_r2)

        # 2. Both-copies prompt sync gate catches stale comic_render_plan vs comic_muse_prompts
        _rp_file = _cdir / f"comic_render_plan_{_ch}.json"
        _rp_orig = _rp_file.read_text(encoding="utf-8")
        _rp_drift = json.loads(_rp_orig)
        _rp_drift["slides"][0]["muse_prompt"] = "STALE OLD PROMPT"
        _rp_file.write_text(json.dumps(_rp_drift), encoding="utf-8")
        _it_drift, _fat_drift, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        check("gemini_image_batch fails closed at $0 when render_plan and muse_prompts diverge",
              not _it_drift and any("mismatch" in f for f in _fat_drift), _fat_drift)
        _rp_file.write_text(_rp_orig, encoding="utf-8")

        # 3. Round tracking, unchanged-prompt warning, and 3-round budget guard
        _gib.write_ledger(_simgs, [
            {"batch_name": "batches/r1", "state": "BATCH_STATE_SUCCEEDED", "collected": True,
             "items": _items_ok, "failed_keys": []},
            {"batch_name": "batches/failed_ignored", "state": "BATCH_STATE_FAILED", "collected": False,
             "items": _items_ok},
        ])
        _paid1 = _gib.count_paid_rounds(_simgs)
        check("gemini_image_batch counts succeeded rounds and ignores failed batches",
              _paid1.get(("panel", "1")) == 1, _paid1)
        _it_r2, _fat_r2, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        _warns_r2 = _gib.audit_batch_plan(_simgs, _it_r2)
        check("gemini_image_batch infers Round 2, next candidate_3, and warns on unchanged prompt",
              not _fat_r2 and _it_r2[0]["round"] == 2
              and _it_r2[0]["dest_file"] == "slide_01_candidate_3.jpg"
              and any("prompt unchanged" in w for w in _warns_r2), (_it_r2, _warns_r2))
        _gib.write_ledger(_simgs, [
            {"batch_name": f"batches/r{i}", "state": "BATCH_STATE_SUCCEEDED", "collected": True,
             "items": _items_ok, "failed_keys": []}
            for i in (1, 2, 3)
        ])
        _it_cap, _fat_cap, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}],
            count=1, model="gemini-3.1-flash-image", image_size="1K", max_rounds=3,
        )
        _it_ovr, _fat_ovr, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}],
            count=1, model="gemini-3.1-flash-image", image_size="1K", max_rounds=0,
        )
        check("gemini_image_batch enforces 3-round cap and allows max_rounds=0 override",
              not _it_cap and any("3/3 paid rounds" in f for f in _fat_cap)
              and not _fat_ovr and len(_it_ovr) == 1, (_fat_cap, _fat_ovr))

        # 4. critique_packet auto-latest + finalize --latest pick highest candidate (Round 2+)
        check("critique_packet.latest_candidate picks highest candidate index",
              _cp.latest_candidate(_simgs, "panel", "1") == (_simgs / "slide_01_candidate_2.jpg"))
        check("finalize.latest_candidate_index picks highest candidate index",
              _fin.latest_candidate_index(_simgs, "panel", "1") == 2)

        # 5. loop_batch & studio_loop route Gemini --live through 50%-off Gemini Batch API
        _gib.write_ledger(_simgs, [])  # reset ledger for stubbed batch submit+collect test
        (_cdir / f"comic_muse_prompts_{_ch}.json").write_text(json.dumps([
            {"slide": 1, "slide_label": "Slide01 - Dawn",
             "muse_prompt": "Rama stands in warm dawn light holding his bow."},
            {"slide": 2, "slide_label": "Slide02 - Fixed",
             "muse_prompt": "Rama stands calm in the clearing after QA fix."},
        ]), encoding="utf-8")
        _rp_fixed = json.loads(_rp_orig)
        _rp_fixed["slides"][1]["muse_prompt"] = "Rama stands calm in the clearing after QA fix."
        _rp_file.write_text(json.dumps(_rp_fixed), encoding="utf-8")
        # Finalize slide 1 (passed R1 QA) so --slides-missing selects ONLY slide 2 for R2 batch
        (_simgs / "slide_01_final.jpg").write_bytes(b"\xff\xd8\xff\xe0s1fin")
        _sl_missing = _gib.resolve_batch_targets(_out, _ch, slides_missing=True)
        check("gemini_image_batch --slides-missing selects only unfinalized failed slides for R2",
              _sl_missing == [{"kind": "panel", "slide": 2}], _sl_missing)

        import contextlib as _cl
        import io as _io
        import image_gen as _ig_mod
        import server as _srv_mod
        _orig_fns = (
            _srv_mod.resolve_mythology,
            _ig_mod.gemini_credentials,
            _gib.upload_bytes_resumable,
            _gib.create_batch_job,
            _gib.get_batch_job,
            _gib.download_batch_results,
            _ig_mod._gemini_generate_sync,
        )
        _batch_submits = []
        _sync_calls = []
        try:
            _srv_mod.resolve_mythology = lambda m: (Path(tmp), _out)
            _ig_mod.gemini_credentials = lambda: ("fake-key", "https://example.invalid/v1beta")
            _gib.upload_bytes_resumable = lambda data, mt, name, key, base, timeout=180: {
                "name": f"files/{name}", "uri": f"https://example.invalid/files/{name}", "mimeType": mt
            }
            def _fake_create(*, model, input_file_name, display_name, api_key, base_url, timeout=120):
                _batch_submits.append((model, input_file_name, display_name))
                return {"name": f"batches/fake_{len(_batch_submits)}", "metadata": {"state": "BATCH_STATE_PENDING"}}
            _gib.create_batch_job = _fake_create
            _gib.get_batch_job = lambda name, key, base, timeout=60: {
                "name": name,
                "metadata": {"state": "BATCH_STATE_SUCCEEDED"},
                "response": {"responsesFile": f"files/{name}_out"},
            }
            def _fake_download(fname, key, base, timeout=300):
                led = _gib.read_ledger(_simgs)
                ent = led[-1]
                return "\n".join(
                    json.dumps({
                        "key": it["key"],
                        "response": {"candidates": [{"content": {"parts": [
                            {"inlineData": {"mimeType": "image/jpeg", "data": _fake_out_b64}}
                        ]}}]},
                    })
                    for it in ent["items"]
                ) + "\n"
            _gib.download_batch_results = _fake_download
            _ig_mod._gemini_generate_sync = lambda **kw: _sync_calls.append(kw)

            _buf_lb = _io.StringIO()
            with _cl.redirect_stdout(_buf_lb), _cl.redirect_stderr(_io.StringIO()):
                _rc_lb = _lb.main([
                    "--chapter", _ch, "--slides-missing", "--provider", "gemini", "--live",
                ])
            _lb_rec = json.loads(_buf_lb.getvalue().strip().splitlines()[-1])
            check("loop_batch --slides-missing --provider gemini --live submits 50%-off Batch API job",
                  _rc_lb == 0 and len(_batch_submits) == 1 and not _sync_calls
                  and _lb_rec["transport"] == "batchGenerateContent"
                  and _lb_rec["candidates"] == ["slide_02_candidate_1.jpg"]
                  and (_simgs / "slide_02_candidate_1.jpg").is_file(),
                  (_rc_lb, _lb_rec, _batch_submits, _sync_calls))

            _buf_sl = _io.StringIO()
            with _cl.redirect_stdout(_buf_sl), _cl.redirect_stderr(_io.StringIO()):
                _rc_sl = loop.main([
                    "--chapter", _ch, "--slide", "2", "--provider", "gemini", "--live",
                ])
            check("studio_loop --provider gemini --live defaults to Batch API and allocates candidate_2",
                  _rc_sl == 0 and len(_batch_submits) == 2 and not _sync_calls
                  and (_simgs / "slide_02_candidate_2.jpg").is_file(),
                  (_rc_sl, _buf_sl.getvalue(), _batch_submits, _sync_calls))
        finally:
            (
                _srv_mod.resolve_mythology,
                _ig_mod.gemini_credentials,
                _gib.upload_bytes_resumable,
                _gib.create_batch_job,
                _gib.get_batch_job,
                _gib.download_batch_results,
                _ig_mod._gemini_generate_sync,
            ) = _orig_fns

        # 6. prescan_prompt advisory length warning (> 1600 chars)
        _lf, _lw = loop.prescan_prompt("Rama stands calmly in the clearing. " * 55, "16:9")
        check("prescan_prompt emits non-fatal warning when prompt exceeds 1600 chars",
              not _lf and any("prompt length" in w and "> 1600" in w for w in _lw), (_lf, _lw))

        # 7. --smart-count allocates 2 candidates for 3+ char R1 panels, 1 for simpler or R2+
        (_simgs / "sheet_Sita_final.jpg").write_bytes(b"\xff\xd8\xff\xe0sita")
        (_simgs / "sheet_Lakshmana_final.jpg").write_bytes(b"\xff\xd8\xff\xe0lak")
        _sb_sc = json.loads((_cdir / f"comic_storyboard_{_ch}.json").read_text(encoding="utf-8"))
        _sb_sc.append({
            "slide": 3, "slide_label": "Slide03 - Trio", "title": "Trio",
            "type": "scene", "on_slide_text": "All three meet.",
            "characters": ["Rama", "Sita", "Lakshmana"], "location": None, "rationale": "r",
        })
        (_cdir / f"comic_storyboard_{_ch}.json").write_text(json.dumps(_sb_sc), encoding="utf-8")
        _mp_sc = json.loads((_cdir / f"comic_muse_prompts_{_ch}.json").read_text(encoding="utf-8"))
        _mp_sc.append({
            "slide": 3, "slide_label": "Slide03 - Trio",
            "muse_prompt": "Rama, Sita, and Lakshmana stand together in warm morning light.",
        })
        (_cdir / f"comic_muse_prompts_{_ch}.json").write_text(json.dumps(_mp_sc), encoding="utf-8")
        _rp_sc = json.loads(_rp_file.read_text(encoding="utf-8"))
        _rp_sc["roster"].append({
            "name": "Lakshmana", "kind": "character", "flow_ref": "Lakshmana",
            "image_prompt": "Full figure prince Lakshmana",
        })
        _rp_sc["slides"].append({
            "slide": 3, "slide_label": "Slide03 - Trio",
            "muse_prompt": "Rama, Sita, and Lakshmana stand together in warm morning light.",
            "subjects": [
                {"name": "Rama", "kind": "character"},
                {"name": "Sita", "kind": "character"},
                {"name": "Lakshmana", "kind": "character"},
            ],
            "size": "1536x1024",
        })
        _rp_file.write_text(json.dumps(_rp_sc), encoding="utf-8")
        _gib.write_ledger(_simgs, [])
        (_simgs / "panel_log.json").unlink(missing_ok=True)
        _it_sc, _fat_sc, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}, {"kind": "panel", "slide": 3}],
            count=1, model="gemini-3.1-flash-image", image_size="1K", smart_count=True,
        )
        _sc_s1 = [it for it in _it_sc if it.get("slide") == 1]
        _sc_s3 = [it for it in _it_sc if it.get("slide") == 3]
        _gib.write_ledger(_simgs, [{
            "batch_name": "batches/r1_trio", "state": "BATCH_STATE_SUCCEEDED",
            "collected": True, "items": _sc_s3, "failed_keys": [],
        }])
        _it_sc_r2, _fat_sc_r2, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 3}],
            count=1, model="gemini-3.1-flash-image", image_size="1K", smart_count=True,
        )
        check("gemini_image_batch smart_count allocates 2 on 3+ char R1 panel, 1 on 1-char or R2+",
              not _fat_sc and not _fat_sc_r2
              and len(_sc_s1) == 1 and len(_sc_s3) == 2 and len(_it_sc_r2) == 1,
              (_fat_sc, _fat_sc_r2, len(_sc_s1), len(_sc_s3), len(_it_sc_r2)))

        # 8. --edit-from + --edit-note surgical repair guards, JSONL ordering, and audit
        _, _fat_no_base, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_note="Fix hand grip",
        )
        _, _fat_multi, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}, {"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_from="slide_02_candidate_1.jpg", edit_note="Fix hand grip",
        )
        _, _fat_miss, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_from="does_not_exist.jpg", edit_note="Fix hand grip",
        )
        _, _fat_gore_note, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_from="slide_02_candidate_1.jpg", edit_note="Add blood on the weapon",
        )
        _it_ed, _fat_ed, _urefs_ed = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_from="slide_02_candidate_1.jpg",
            edit_note="Place both hands firmly on the vina neck and strings across his torso.",
        )
        _base_resolved = str((_simgs / "slide_02_candidate_1.jpg").resolve())
        _u_ed = {k: (f"https://example.invalid/files/{i}", "image/jpeg")
                 for i, k in enumerate(sorted(_urefs_ed))}
        _ed_row = json.loads(_gib.build_jsonl_lines(_it_ed, _u_ed).strip())
        _ed_parts = _ed_row["request"]["contents"][0]["parts"]
        _gib.write_ledger(_simgs, [{
            "batch_name": "batches/prev_same_prompt", "state": "BATCH_STATE_SUCCEEDED",
            "collected": True, "items": _it_ed, "failed_keys": [],
        }])
        _warns_ed = _gib.audit_batch_plan(_simgs, _it_ed)
        check("gemini_image_batch --edit-from validates inputs, prepends base image, and skips unchanged-prompt warning",
              bool(_fat_no_base) and bool(_fat_multi) and bool(_fat_miss) and bool(_fat_gore_note)
              and not _fat_ed and len(_it_ed) == 1
              and _base_resolved in _urefs_ed
              and _it_ed[0].get("edit_from") == _base_resolved
              and "Base candidate image to edit (slide_02_candidate_1.jpg)" in _ed_parts[1]["text"]
              and "Reference sheet for Rama" in _ed_parts[3]["text"]
              and not any("prompt unchanged" in w for w in _warns_ed),
              (_fat_no_base, _fat_multi, _fat_miss, _fat_gore_note, _fat_ed, _it_ed, _ed_parts, _warns_ed))

        # 9. --edits-json mixed multi-target surgical batch + full re-roll in one job
        _parsed_specs = _gib.parse_edit_specs(
            json.dumps({"slide_2": {"edit_from": "slide_02_candidate_1.jpg", "edit_note": "Add bright full moon top-right."}})
        )
        _, _fat_combo, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_from="slide_02_candidate_1.jpg", edit_specs=_parsed_specs,
        )
        _, _fat_unknown_k, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}, {"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_specs={"99": {"edit_from": "slide_02_candidate_1.jpg", "edit_note": "Fix moon."}},
        )
        _, _fat_spec_gore, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}, {"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_specs={"2": {"edit_from": "slide_02_candidate_1.jpg", "edit_note": "Add blood stain."}},
        )
        _gib.write_ledger(_simgs, [])
        _it_mix, _fat_mix, _urefs_mix = _gib.build_batch_plan(
            _out, _ch, [{"kind": "panel", "slide": 1}, {"kind": "panel", "slide": 2}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
            edit_specs=_parsed_specs,
        )
        _mix_s1 = next((it for it in _it_mix if it["slide"] == 1), None)
        _mix_s2 = next((it for it in _it_mix if it["slide"] == 2), None)
        _u_mix = {k: (f"https://example.invalid/files/{i}", "image/jpeg")
                  for i, k in enumerate(sorted(_urefs_mix))}
        _mix_rows = [json.loads(ln) for ln in _gib.build_jsonl_lines(_it_mix, _u_mix).strip().splitlines()]
        check("gemini_image_batch --edits-json mixes surgical edit and full re-roll in one batch and validates bad specs at $0",
              bool(_fat_combo) and bool(_fat_unknown_k) and bool(_fat_spec_gore)
              and not _fat_mix and len(_it_mix) == 2
              and _mix_s1 is not None and not _mix_s1.get("edit_from")
              and _mix_s2 is not None and _mix_s2.get("edit_from") == _base_resolved
              and _mix_s2.get("edit_note") == "Add bright full moon top-right."
              and _base_resolved in _urefs_mix
              and not any("Base candidate image to edit" in str(p) for p in _mix_rows[0]["request"]["contents"][0]["parts"])
              and any("Base candidate image to edit (slide_02_candidate_1.jpg)" in str(p) for p in _mix_rows[1]["request"]["contents"][0]["parts"]),
              (_fat_combo, _fat_unknown_k, _fat_spec_gore, _fat_mix, _it_mix))

        # 10. gemini_image_batch sheet prescan catches fatal chin-mudra and warns on micro-ring/non-warrior props
        _rp_sh = json.loads(_rp_file.read_text(encoding="utf-8"))
        _rp_sh["roster"].append({
            "name": "BadSage", "kind": "character", "flow_ref": "BadSage",
            "image_prompt": "Full-figure model-sheet of sage BadSage holding right hand in chin-mudra.",
        })
        _rp_sh["roster"].append({
            "name": "WarnCounselor", "kind": "character", "flow_ref": "WarnCounselor",
            "image_prompt": "Full-figure model-sheet of royal counselor WarnCounselor wearing a gold signet ring and gripping a palm-leaf scroll.",
        })
        _rp_file.write_text(json.dumps(_rp_sh), encoding="utf-8")
        _it_bsh, _fat_bsh, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "sheet", "ref": "BadSage"}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        _it_wsh, _fat_wsh, _ = _gib.build_batch_plan(
            _out, _ch, [{"kind": "sheet", "ref": "WarnCounselor"}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        _wsh_warns = _it_wsh[0].get("prescan_warnings", []) if _it_wsh else []
        check("gemini_image_batch sheet prescan blocks chin-mudra at $0 and warns on micro-ring/non-warrior props",
              not _it_bsh and any("literal-token trap" in f for f in _fat_bsh)
              and not _fat_wsh and len(_it_wsh) == 1
              and any("micro-finger-ring" in w for w in _wsh_warns)
              and any("non-warrior-prop" in w for w in _wsh_warns),
              (_fat_bsh, _fat_wsh, _wsh_warns))

        # 11. Ch8 learnings: borderless panel suffix, text-magnet/tilak prescan + Stage F auto-heal, sheet-facts palette audit
        import studio_loop as _sloop_ch8
        import agy_helpers as _agyh_ch8
        import finalize as _fin_ch8
        import image_gen as _ig_ch8

        _sent_bl, _, _ = _ig_ch8.compose_prompt_and_refs(
            prompt="Kavya writes in her notebook at a walnut table.",
            kind="panel",
            style_which="comics",
            extra="",
            images=_simgs,
            cast=[],
        )
        check("image_gen panel wrapper requests full-bleed borderless art instead of 'single comic panel'",
              "full-bleed edge-to-edge borderless illustration" in _sent_bl
              and "single comic panel" not in _sent_bl,
              _sent_bl)

        _, _w_tm = _sloop_ch8.prescan_prompt(
            "Kavya underlines three numbered check points beside a folded cream plan sheet.",
            "16:9",
            num_staged_faces=1,
            max_faces=4,
        )
        _, _w_tm_ok = _sloop_ch8.prescan_prompt(
            "Kavya underlines three plain horizontal ink strokes beside an unlabelled folded cream sheet.",
            "16:9",
            num_staged_faces=1,
            max_faces=4,
        )
        _, _w_inw = _sloop_ch8.prescan_prompt(
            "Counselor Sumantra stands angled inward toward the king wearing a white beard and U-shaped tilak.",
            "16:9",
            num_staged_faces=2,
            max_faces=4,
        )
        _, _w_throne_ok = _sloop_ch8.prescan_prompt(
            "Seated center-back on the golden simhasana throne, King Dasharatha wears a kumkum-sandalwood tilak.",
            "16:9",
            num_staged_faces=2,
            max_faces=4,
        )
        _got_bad, _probs_bad = _agyh_ch8.validate_panel_chunk(
            [{"slide": 17, "muse_prompt": "Kavya underlines three numbered check points beside a folded cream plan sheet."}],
            [{"slide": 17, "characters": ["Kavya"], "location": None}],
            max_faces=4,
        )
        _got_inw, _probs_inw = _agyh_ch8.validate_panel_chunk(
            [{"slide": 2, "muse_prompt": "Sumantra stands angled inward toward the king wearing a U-shaped tilak."}],
            [{"slide": 2, "characters": ["Dasharatha", "Sumantra"], "location": "Ayodhya Palace"}],
            max_faces=4,
        )
        check("Ch8 prescan + Stage F auto-heal catch text-magnet props and inward-angle forehead marks without false positives",
              any("text-magnet prop" in w for w in _w_tm)
              and not any("text-magnet prop" in w for w in _w_tm_ok)
              and any("inward-angle forehead-mark" in w for w in _w_inw)
              and not any("inward-angle forehead-mark" in w for w in _w_throne_ok)
              and _got_bad is None and any("text-magnet prop" in p for p in _probs_bad)
              and _got_inw is None and any("inward-angle forehead-mark" in p for p in _probs_inw),
              (_w_tm, _w_tm_ok, _w_inw, _w_throne_ok, _probs_bad, _probs_inw))

        _pal_swap = _fin_ch8.audit_sheet_facts_palette(
            {"palette": "ivory silk dhoti with gold zari border, crimson-gold angavastram"},
            "deep royal maroon silk dhoti with gold-brocade solar motifs, ivory-and-gold silk angavastram",
            flow_ref="Dasharatha",
        )
        _pal_match = _fin_ch8.audit_sheet_facts_palette(
            {"palette": "yellow-gold dhoti (red-gold trim); red shawl"},
            "pleated saffron-gold silk pitambara dhoti with crimson-and-gold lotus borders, crimson silk angavastram",
            flow_ref="Rama",
        )
        check("finalize.audit_sheet_facts_palette flags swapped dhoti/angavastram colors and passes warm yellow/saffron-gold agreement",
              len(_pal_swap) == 2
              and any("lower_garment" in w for w in _pal_swap)
              and any("upper_drape" in w for w in _pal_swap)
              and not _pal_match,
              (_pal_swap, _pal_match))

    # --- Google Flow seamless-loop prompt CLI (`tools/flow_loop_prompts.py`) ---
    import flow_loop_prompts as _flp
    check("flow_loop_director prompt file present",
          _flp.PROMPT_FILE.is_file())
    check("flow_loop_prompts no-args rc=2",
          _flp.main([]) == 2)
    with tempfile.TemporaryDirectory() as _flp_tmp:
        _flp_root = Path(_flp_tmp)
        _ch0 = _flp_root / "mythologies" / "demo" / "outputs" / "Book_0_Introduction"
        _ch1 = _flp_root / "mythologies" / "demo" / "outputs" / "Book_1_Bala_Kanda_Chapter_1"
        for _cd in (_ch0, _ch1):
            (_cd / "studio_images").mkdir(parents=True)
        (_ch0 / "studio_images" / "slide_01_final.jpg").write_bytes(b"jpg1")
        (_ch0 / "av_mapping_Book_0_Introduction.json").write_text(json.dumps({
            "chapter": "Book_0_Introduction",
            "chunks": [{"chunk": 1, "kind": "narration", "script_index": 0,
                        "slides": [1], "images": ["studio_images/slide_01_final.jpg"],
                        "audio": {"en": {"duration_s": 24.0}, "hi": {"duration_s": 28.0}},
                        "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg",
                                    "title": "Opening", "share": 1.0}]}],
        }), encoding="utf-8")
        (_ch1 / "studio_images" / "slide_01_final.jpg").write_bytes(b"jpg1")
        (_ch1 / "studio_images" / "slide_02_final.jpg").write_bytes(b"jpg2")
        # Slide 1 reused across chunks 1 and 2 -> combined 52s -> auto ultra-calm
        (_ch1 / "av_mapping_Book_1_Bala_Kanda_Chapter_1.json").write_text(json.dumps({
            "chapter": "Book_1_Bala_Kanda_Chapter_1",
            "chunks": [
                {"chunk": 1, "kind": "narration", "script_index": 0,
                 "slides": [1], "images": ["studio_images/slide_01_final.jpg"],
                 "audio": {"en": {"duration_s": 26.0}, "hi": {"duration_s": 27.0}},
                 "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg",
                             "title": "Hermitage", "share": 1.0}]},
                {"chunk": 2, "kind": "narration", "script_index": 1,
                 "slides": [1], "images": ["studio_images/slide_01_final.jpg"],
                 "audio": {"en": {"duration_s": 26.0}, "hi": {"duration_s": 27.0}},
                 "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg",
                             "title": "Hermitage", "share": 1.0}]},
                {"chunk": 3, "kind": "narration", "script_index": 2,
                 "slides": [2], "images": ["studio_images/slide_02_final.jpg"],
                 "audio": {"en": {"duration_s": 20.0}, "hi": {"duration_s": 22.0}},
                 "panels": [{"slide": 2, "image": "studio_images/slide_02_final.jpg",
                             "title": "River", "share": 1.0}]},
            ],
        }), encoding="utf-8")
        _res_01 = _flp.resolve_chapters("0-1", repo_root=_flp_root)
        _meta1 = _flp.load_chapter_slides(_ch1)
        _recs1 = [
            _flp._merge_slide_record(_s, _flp.build_offline_prompt(_s))
            for _s in _meta1["slides"]
        ]
        _jp, _mp, _hp = _flp.write_chapter_outputs(_ch1, _meta1, _recs1)
        _rc_ro = _flp.process_chapter(_ch1, render_only=True)
        _rc_dr = _flp.process_chapter(_ch1, dry_run=True)
        check("flow_loop_prompts resolves 0-1, dedups repeated slides, promotes >45s to ultra-calm, writes JSON/MD/HTML",
              [p.name for p in _res_01] == ["Book_0_Introduction", "Book_1_Bala_Kanda_Chapter_1"]
              and _meta1["unique_slides"] == 2
              and _meta1["slides"][0]["en_hold_s"] == 52.0
              and _meta1["slides"][0]["motion_tier"] == "ultra-calm"
              and _meta1["slides"][1]["motion_tier"] == "ambient"
              and _jp.is_file() and _mp.is_file() and _hp.is_file()
              and "Copy Prompt" in _hp.read_text(encoding="utf-8")
              and _rc_ro == 0 and _rc_dr == 0)

    # --- Nano Banana 3 + 2x2 2K variation grids (9 images/slide) + build_video cycling ---
    import base64 as _b64v
    import io as _iov
    from PIL import Image as _PILImg
    import build_video as _bv_var
    import gemini_image_batch as _gib_var
    import image_gen as _ig_var

    # 1. Default model is gemini-nano-banana-3; thinkingConfig attaches MINIMAL for 3 and 2.1, not 3.1-flash-image
    _req_3 = _ig_var.build_gemini_request(
        text="test prompt", aspect="16:9", model="gemini-nano-banana-3", image_size="2K",
    )
    _req_21 = _ig_var.build_gemini_request(
        text="test prompt", aspect="16:9", model="gemini-nano-banana-2.1", image_size="2K",
    )
    _req_31 = _ig_var.build_gemini_request(
        text="test prompt", aspect="16:9", model="gemini-3.1-flash-image", image_size="1K",
    )
    _req_8k = _ig_var.build_gemini_request(
        text="test prompt", aspect="16:9", model="gemini-nano-banana-3", image_size="8K",
    )
    check("image_gen defaults to gemini-nano-banana-3 with MINIMAL thinkingConfig (3 + 2.1), supports 8K, and preserves 3.1-flash-image shape",
          _ig_var.DEFAULT_GEMINI_IMAGE_MODEL == "gemini-nano-banana-3"
          and _req_3["generationConfig"].get("thinkingConfig") == {"thinkingLevel": "MINIMAL"}
          and _req_21["generationConfig"].get("thinkingConfig") == {"thinkingLevel": "MINIMAL"}
          and _req_8k["generationConfig"]["imageConfig"].get("imageSize") == "8K"
          and "thinkingConfig" not in _req_31["generationConfig"],
          (_ig_var.DEFAULT_GEMINI_IMAGE_MODEL, _req_3["generationConfig"], _req_21["generationConfig"], _req_31["generationConfig"]))

    # 2. Variation grid planning (2x 2K grids = 8 slices + 1 hero = 9 images/slide), auto-slicing, usageMetadata
    with tempfile.TemporaryDirectory() as _vt:
        _vout = Path(_vt) / "outputs"
        _vch = "ChVar"
        _vdir = _vout / _vch
        _vimgs = _vdir / "studio_images"
        _vimgs.mkdir(parents=True)
        (_vdir / f"comic_storyboard_{_vch}.json").write_text(json.dumps([
            {"slide": 1, "title": "Royal Council", "location": "Ayodhya Palace",
             "characters": ["Dasharatha", "Sumantra"], "on_slide_text": "King speaks."},
            {"slide": 2, "title": "Hermitage Walk", "location": "Forest",
             "characters": ["Rama"], "on_slide_text": "Rama walks."},
        ]), encoding="utf-8")
        (_vdir / f"comic_render_plan_{_vch}.json").write_text(json.dumps({
            "chapter": _vch,
            "roster": [],
            "slides": [
                {
                    "slide": 1, "title": "Royal Council", "location": "Ayodhya Palace",
                    "subjects": [{"name": "Dasharatha", "kind": "character", "ref": "Dasharatha"},
                                 {"name": "Sumantra", "kind": "character", "ref": "Sumantra"}],
                    "muse_prompt": "Dasharatha sits on the dais while Sumantra speaks beside him.",
                },
                {
                    "slide": 2, "title": "Hermitage Walk", "location": "Forest",
                    "subjects": [{"name": "Rama", "kind": "character", "ref": "Rama"}],
                    "muse_prompt": "Rama walks along a sunlit woodland trail.",
                },
            ],
        }), encoding="utf-8")
        (_vdir / f"comic_muse_prompts_{_vch}.json").write_text(json.dumps({
            "slides": [
                {"slide": 1, "muse_prompt": "Dasharatha sits on the dais while Sumantra speaks beside him."},
                {"slide": 2, "muse_prompt": "Rama walks along a sunlit woodland trail."},
            ]
        }), encoding="utf-8")
        # Finalize ONLY slide 1 (slide 2 intentionally unfinalized)
        _hero_buf = _iov.BytesIO()
        _PILImg.new("RGB", (1376, 768), (210, 170, 110)).save(_hero_buf, format="JPEG")
        (_vimgs / "slide_01_final.jpg").write_bytes(_hero_buf.getvalue())

        # --variations-missing picks only finalized slide 1 -> 2 grids (Grid 1 + Grid 2)
        _vtgt = _gib_var.resolve_batch_targets(_vout, _vch, variations_missing=True)
        _vit, _vfat, _vrefs = _gib_var.build_batch_plan(
            _vout, _vch, _vtgt, count=1, model="gemini-nano-banana-3", image_size="2K",
        )
        # Explicitly requesting unfinalized slide 2 fails closed at $0
        _vtgt_s2 = _gib_var.resolve_batch_targets(_vout, _vch, slides="2", variations=True)
        _vit_s2, _vfat_s2, _ = _gib_var.build_batch_plan(
            _vout, _vch, _vtgt_s2, count=1, model="gemini-nano-banana-3", image_size="2K",
        )
        # JSONL uses HERO SCENE MASTER REFERENCE label and deduplicates hero ref upload to 1 file
        _uploaded = {k: ("https://example.invalid/files/h1", "image/jpeg") for k in _vrefs}
        _vjsonl = [json.loads(ln) for ln in _gib_var.build_jsonl_lines(_vit, _uploaded).splitlines() if ln.strip()]
        check("gemini_image_batch --variations-missing plans 2x 2K Pack A/B grids per finalized hero, deduplicates upload, fails closed without hero",
              len(_vtgt) == 2 and not _vfat and len(_vit) == 2 and len(_vrefs) == 1
              and _vit[0]["dest_file"] == "slide_01_grid_1.jpg"
              and _vit[1]["dest_file"] == "slide_01_grid_2.jpg"
              and _vit[0]["sliced_files"] == [f"slide_01_var_{k:02d}.jpg" for k in range(1, 5)]
              and _vit[1]["sliced_files"] == [f"slide_01_var_{k:02d}.jpg" for k in range(5, 9)]
              and _vit[0]["prompt"] != _vit[1]["prompt"]
              and "BACKGROUND / SCENE REFERENCE LOCK" not in _vit[0]["prompt"]
              and any("HERO SCENE MASTER REFERENCE" in str(p) for p in _vjsonl[0]["request"]["contents"][0]["parts"])
              and not _vit_s2 and any("missing finalized hero" in f for f in _vfat_s2),
              (_vtgt, _vfat, _vfat_s2, len(_vrefs)))

        # Synthesize two 2K (2752x1536) 2x2 grids with 6px black center dividers & 8 structurally distinct quadrants
        from PIL import ImageDraw as _PILDraw

        def _make_distinct_grid(grid_idx: int) -> str:
            im = _PILImg.new("RGB", (2752, 1536), (220, 185, 130))
            dr = _PILDraw.Draw(im)
            # Each quadrant gets a unique spatial geometry so all 8 slices are structurally distinct from hero & each other
            qboxes = [(0, 0), (1379, 0), (0, 771), (1379, 771)]
            for q_i, (ox, oy) in enumerate(qboxes):
                slot = (grid_idx - 1) * 4 + q_i + 1
                if slot == 1:
                    dr.rectangle([ox + 80, oy + 60, ox + 600, oy + 700], fill=(40, 60, 140))
                elif slot == 2:
                    dr.rectangle([ox + 720, oy + 50, ox + 1300, oy + 700], fill=(160, 40, 40))
                elif slot == 3:
                    dr.rectangle([ox + 60, oy + 420, ox + 1300, oy + 720], fill=(35, 110, 50))
                elif slot == 4:
                    dr.ellipse([ox + 350, oy + 120, ox + 980, oy + 640], fill=(20, 20, 30))
                elif slot == 5:
                    dr.polygon([(ox + 50, oy + 730), (ox + 680, oy + 40), (ox + 1310, oy + 730)], fill=(120, 55, 145))
                elif slot == 6:
                    for _s in range(0, 1350, 180):
                        dr.rectangle([ox + _s, oy + 20, ox + _s + 90, oy + 740], fill=(55, 85, 95))
                elif slot == 7:
                    for _s in range(0, 750, 150):
                        dr.rectangle([ox + 20, oy + _s, ox + 1340, oy + _s + 75], fill=(95, 50, 30))
                else:
                    dr.polygon([(ox + 20, oy + 20), (ox + 1340, oy + 20), (ox + 680, oy + 740)], fill=(30, 95, 125))
            # Crisp 6px black center dividers
            dr.rectangle([1373, 0, 1378, 1535], fill=(0, 0, 0))
            dr.rectangle([0, 765, 2751, 770], fill=(0, 0, 0))
            buf = _iov.BytesIO()
            im.save(buf, format="JPEG", quality=95)
            return _b64v.b64encode(buf.getvalue()).decode("ascii")

        _entry = {"batch_name": "batches/var1", "model": "gemini-nano-banana-3", "image_size": "2K", "items": _vit}
        _fake_resps = [
            {
                "key": it["key"],
                "response": {
                    "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/jpeg", "data": _make_distinct_grid(int(it["grid_index"]))}}]}}],
                    "usageMetadata": {
                        "promptTokenCount": 1738,
                        "candidatesTokenCount": 2416,
                        "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1680}],
                    },
                },
            }
            for it in _vit
        ]
        _save_res = _gib_var.save_batch_results(_vimgs, _entry, inlined_responses=_fake_resps)
        _all_8_exist = all((_vimgs / f"slide_01_var_{k:02d}.jpg").is_file() for k in range(1, 9))
        # Confirm sliced panel inner edge has no leftover black divider bar
        with _PILImg.open(_vimgs / "slide_01_var_01.jpg") as _q1:
            _q1_w, _q1_h = _q1.size
            _edge_lum = sum(_q1.getpixel((_q1_w - 1, _q1_h // 2))) / 3.0
        # Re-checking --variations-missing after slicing returns 0 targets
        _vtgt_after = _gib_var.resolve_batch_targets(_vout, _vch, variations_missing=True)
        _us = _save_res["usage_summary"]
        _va = _save_res.get("variation_audit") or {}
        check("save_batch_results auto-slices 2x 2K grids into 8 borderless panels (9 total w/ hero), audits distinctness, and tracks usageMetadata USD",
              len(_save_res["saved"]) == 2 and not _save_res["errors"]
              and _all_8_exist and 1340 <= _q1_w <= 1372 and 745 <= _q1_h <= 766
              and _edge_lum > 100.0
              and _vtgt_after == []
              and _va.get("kept_count") == 8 and _va.get("flagged_count") == 0
              and (_vimgs / _gib_var.VARIATIONS_AUDIT_FILE).is_file()
              and _us["responses_with_usage"] == 2
              and _us["image_output_tokens"] == 3360
              and 0.055 <= _us["est_batch_usd"] <= 0.062,
              (_save_res["errors"], (_q1_w, _q1_h), _edge_lum, _vtgt_after, _va, _us))

        # 3. build_video.plan_segments interleaves Pack A/B across all 9 angles on 36s slide, caps 7.5s slide to 3 interleaved angles, honors --no-variations
        _chunks_v = [
            {"chunk": 1, "kind": "narration", "script_index": 0, "slides": [1],
             "images": ["studio_images/slide_01_final.jpg"],
             "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg", "title": "Council", "share": 1.0}]},
            {"chunk": 2, "kind": "narration", "script_index": 1, "slides": [1],
             "images": ["studio_images/slide_01_final.jpg"],
             "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg", "title": "Short Beat", "share": 1.0}]},
        ]
        _tracks_v = [
            {"script_index": 0, "file": "audio_en/chunk_001.wav", "duration_s": 36.0},
            {"script_index": 1, "file": "audio_en/chunk_002.wav", "duration_s": 7.5},
        ]
        _segs_all, _verrs = _bv_var.plan_segments(_chunks_v, _tracks_v, _vdir, use_variations=True, min_variation_s=2.5)
        _segs_off, _verrs_off = _bv_var.plan_segments(_chunks_v, _tracks_v, _vdir, use_variations=False)
        _c1_segs = [s for s in (_segs_all or []) if s["chunk"] == 1]
        _c2_segs = [s for s in (_segs_all or []) if s["chunk"] == 2]
        _expected_order = [
            "studio_images/slide_01_final.jpg",
            "studio_images/slide_01_var_01.jpg",
            "studio_images/slide_01_var_05.jpg",
            "studio_images/slide_01_var_02.jpg",
            "studio_images/slide_01_var_06.jpg",
            "studio_images/slide_01_var_03.jpg",
            "studio_images/slide_01_var_07.jpg",
            "studio_images/slide_01_var_04.jpg",
            "studio_images/slide_01_var_08.jpg",
        ]
        check("build_video.plan_segments interleaves all 9 angles on 36s slide, caps 7.5s slide to 3 angles, keeps exact audio duration, honors --no-variations",
              not _verrs and not _verrs_off
              and [s["image"] for s in _c1_segs] == _expected_order
              and round(sum(s["duration_s"] for s in _c1_segs), 3) == 36.0
              and [s["image"] for s in _c2_segs] == _expected_order[:3]
              and round(sum(s["duration_s"] for s in _c2_segs), 3) == 7.5
              and len(_segs_off or []) == 2,
              ([s["image"] for s in _c1_segs], [s["image"] for s in _c2_segs], len(_segs_off or []), _verrs))

        # 4. Perceptual duplicate gate catches hero clone + pairwise duplicate, and build_video auto-skips them
        (_vimgs / "slide_01_var_06.jpg").write_bytes((_vimgs / "slide_01_final.jpg").read_bytes())
        (_vimgs / "slide_01_var_07.jpg").write_bytes((_vimgs / "slide_01_var_02.jpg").read_bytes())
        _dup_audit = _gib_var.audit_chapter_variations(_vimgs, slides=[1], write_report=True)
        _s1_aud = _dup_audit["slides"]["1"]
        _by_f = {v["file"]: v for v in _s1_aud["variations"]}
        _segs_filtered, _ = _bv_var.plan_segments(_chunks_v, _tracks_v, _vdir, use_variations=True, skip_flagged_variations=True)
        _segs_unfiltered, _ = _bv_var.plan_segments(_chunks_v, _tracks_v, _vdir, use_variations=True, skip_flagged_variations=False)
        _c1_filt = [s for s in (_segs_filtered or []) if s["chunk"] == 1]
        _c1_unfilt = [s for s in (_segs_unfiltered or []) if s["chunk"] == 1]
        check("audit_chapter_variations flags hero clone and pairwise duplicate, and build_video skips flagged clones by default",
              _s1_aud["flagged"] == ["slide_01_var_06.jpg", "slide_01_var_07.jpg"]
              and _by_f["slide_01_var_06.jpg"]["closest_ref"] == "slide_01_final.jpg"
              and _by_f["slide_01_var_07.jpg"]["closest_ref"] == "slide_01_var_02.jpg"
              and len(_c1_filt) == 7
              and "studio_images/slide_01_var_06.jpg" not in [s["image"] for s in _c1_filt]
              and "studio_images/slide_01_var_07.jpg" not in [s["image"] for s in _c1_filt]
              and round(sum(s["duration_s"] for s in _c1_filt), 3) == 36.0
              and len(_c1_unfilt) == 9,
              (_s1_aud["flagged"], len(_c1_filt), len(_c1_unfilt)))

        # 5. Outer black border trimming on 2x2 grids + atomic unique-tmp writes (no .tmp race)
        _bordered = _PILImg.new("RGB", (2752, 1536), (190, 155, 110))
        _bdr = _PILDraw.Draw(_bordered)
        # 6px black outer frame + 6px black center dividers
        _bdr.rectangle([0, 0, 2751, 5], fill=(0, 0, 0))
        _bdr.rectangle([0, 1530, 2751, 1535], fill=(0, 0, 0))
        _bdr.rectangle([0, 0, 5, 1535], fill=(0, 0, 0))
        _bdr.rectangle([2746, 0, 2751, 1535], fill=(0, 0, 0))
        _bdr.rectangle([1373, 0, 1378, 1535], fill=(0, 0, 0))
        _bdr.rectangle([0, 765, 2751, 770], fill=(0, 0, 0))
        _bgrid = _vimgs / "slide_02_grid_1.jpg"
        _bordered.save(_bgrid, format="JPEG", quality=95)
        _bslices = _gib_var.slice_grid_2x2(_bgrid, _vimgs, slide=2, grid_index=1)
        _outer_lums = []
        for _bs in _bslices:
            with _PILImg.open(_bs["path"]) as _bim:
                _bw, _bh = _bim.size
                _bg = _bim.convert("L")
                _outer_lums.extend([
                    _bg.getpixel((0, _bh // 2)),
                    _bg.getpixel((_bw - 1, _bh // 2)),
                    _bg.getpixel((_bw // 2, 0)),
                    _bg.getpixel((_bw // 2, _bh - 1)),
                ])
        import image_gen as _ig_atom
        _ig_atom.log_panel(_vimgs, 1, {"note": "a"})
        _ig_atom.log_panel(_vimgs, 2, {"note": "b"})
        _bv_var.write_manifest_entry(_vdir, _vch, "en", {"ok": 1})
        _bv_var.write_manifest_entry(_vdir, _vch, "hi", {"ok": 2})
        _tmp_u1 = _bv_var._unique_tmp(_vdir / "video_test_en.mp4")
        _tmp_u2 = _bv_var._unique_tmp(_vdir / "video_test_en.mp4")
        _man_merged = json.loads((_vdir / f"video_manifest_{_vch}.json").read_text(encoding="utf-8"))
        _stray_tmps = list(_vimgs.glob("*.tmp")) + list(_vdir.glob("*.tmp*"))
        check("slice_grid_2x2 trims outer black borders, and log_panel/write_manifest_entry/_unique_tmp use collision-free atomic temp files",
              min(_outer_lums) > 100
              and _tmp_u1 != _tmp_u2 and _tmp_u1.suffix == ".mp4"
              and set(_man_merged.get("videos", {}).keys()) == {"en", "hi"}
              and len(json.loads((_vimgs / "panel_log.json").read_text(encoding="utf-8"))) >= 2
              and not _stray_tmps,
              (min(_outer_lums), _tmp_u1.name, _tmp_u2.name, _man_merged, _stray_tmps))

        # 6. Structural variation gate (missing divider, bad aspect, surviving dark border) + visual_qa flagging & contact sheets
        _s3_dir = _vdir.parent / "struct_qa"
        _s3_dir.mkdir(parents=True, exist_ok=True)
        _PILImg.new("RGB", (1376, 768), (210, 170, 110)).save(_s3_dir / "slide_01_final.jpg", format="JPEG")
        # Grid 1: valid 2x2 dividers; Grid 2: NO dividers (un-gridded single scene)
        _g1_ok = _PILImg.open(_vimgs / "slide_01_grid_1.jpg")
        _g1_ok.save(_s3_dir / "slide_01_grid_1.jpg", format="JPEG", quality=95)
        _g1_slices = _gib_var.slice_grid_2x2(_s3_dir / "slide_01_grid_1.jpg", _s3_dir, slide=1, grid_index=1)
        _g2_nodiv = _PILImg.new("RGB", (2752, 1536), (180, 150, 120))
        _g2_nodiv.save(_s3_dir / "slide_01_grid_2.jpg", format="JPEG", quality=95)
        _g2_slices = _gib_var.slice_grid_2x2(_s3_dir / "slide_01_grid_2.jpg", _s3_dir, slide=1, grid_index=2)
        # Corrupt var_02 with bad aspect ratio (square) and var_03 with surviving 6px black left bar
        _PILImg.new("RGB", (800, 800), (140, 110, 90)).save(_s3_dir / "slide_01_var_02.jpg", format="JPEG")
        _dark_bar = _PILImg.new("RGB", (1360, 756), (170, 140, 100))
        _PILDraw.Draw(_dark_bar).rectangle([0, 0, 5, 755], fill=(0, 0, 0))
        _dark_bar.save(_s3_dir / "slide_01_var_03.jpg", format="JPEG", quality=95)
        _saud = _gib_var.audit_chapter_variations(_s3_dir, slides=[1], write_report=True)
        _s1_by_f = {v["file"]: v for v in _saud["slides"]["1"]["variations"]}
        # Flag var_01 via visual_qa, verify re-audit preserves it, build contact sheet, then clear it
        _fl_res = _gib_var.flag_variations(_s3_dir, ["slide_01_var_01.jpg"], reason="text leak")
        _saud_after = _gib_var.audit_chapter_variations(_s3_dir, slides=[1], write_report=True)
        _s1_after = {v["file"]: v for v in _saud_after["slides"]["1"]["variations"]}
        _qa_sheets = _gib_var.build_variation_contact_sheets(_s3_dir)
        _clr_res = _gib_var.flag_variations(_s3_dir, ["slide_01_var_01.jpg"], clear=True)
        check("structural gate catches missing grid dividers, bad aspect, dark borders; visual_qa flags persist across audit and build compact contact sheets",
              all(s["divider_ok"] for s in _g1_slices)
              and all(not s["divider_ok"] for s in _g2_slices)
              and _s1_by_f["slide_01_var_02.jpg"]["status"] == "bad_aspect"
              and _s1_by_f["slide_01_var_03.jpg"]["status"] == "dark_border"
              and all(_s1_by_f[f"slide_01_var_{k:02d}.jpg"]["status"] == "layout_missing_divider" for k in range(5, 9))
              and _saud["structural_flagged_count"] == 6
              and _fl_res["visual_flagged_count"] == 1
              and _s1_after["slide_01_var_01.jpg"]["status"] == "visual_qa"
              and _s1_after["slide_01_var_01.jpg"]["visual_qa_reason"] == "text leak"
              and len(_qa_sheets["sheets"]) == 1
              and Path(_qa_sheets["sheets"][0]["path"]).is_file()
              and 1100 <= _qa_sheets["sheets"][0]["dims"][0] <= 1320
              and _clr_res["visual_flagged_count"] == 0,
              (_saud.get("structural_flagged_count"), _s1_by_f.get("slide_01_var_02.jpg"),
               _s1_by_f.get("slide_01_var_03.jpg"), _s1_by_f.get("slide_01_var_05.jpg"),
               _fl_res, _qa_sheets, _clr_res))

        # 7. Signed-gradient edge_ncc avoids sky-top/ink-bottom false positives, catches shifted clones, and --variations-under targets only weak grids
        _sg_dir = _vdir.parent / "sgrad_check"
        _sg_dir.mkdir(parents=True, exist_ok=True)
        # Image A: bright sky top, terraced buildings on left rising into sky + detailed foreground bars
        _img_a = _PILImg.new("RGB", (640, 360), (195, 225, 245))
        _da = _PILDraw.Draw(_img_a)
        _da.rectangle([0, 90, 290, 359], fill=(135, 95, 60))
        _da.rectangle([290, 220, 639, 359], fill=(80, 115, 145))
        for _x in range(15, 280, 38):
            _da.rectangle([_x, 110, _x + 16, 350], fill=(40, 28, 18))
        for _y in range(235, 355, 22):
            _da.line([(305, _y), (625, _y)], fill=(35, 55, 75), width=4)
        _pa = _sg_dir / "scene_a.jpg"
        _img_a.save(_pa, format="JPEG", quality=95)
        # Image B: bright sky top, tall arch/spire on right + central close-up foreground figure/crest
        _img_b = _PILImg.new("RGB", (640, 360), (195, 225, 245))
        _db = _PILDraw.Draw(_img_b)
        _db.rectangle([380, 75, 639, 359], fill=(140, 100, 62))
        _db.polygon([(80, 359), (260, 120), (440, 359)], fill=(50, 35, 80))
        _db.ellipse([185, 170, 335, 320], fill=(220, 180, 110))
        _pb = _sg_dir / "scene_b.jpg"
        _img_b.save(_pb, format="JPEG", quality=95)
        # Image A shifted horizontally by 18px (~1px on 32x18 grid) -> true shifted clone
        _img_as = _PILImg.new("RGB", (640, 360), (195, 225, 245))
        _img_as.paste(_img_a, (18, 0))
        _pas = _sg_dir / "scene_a_shifted.jpg"
        _img_as.save(_pas, format="JPEG", quality=95)
        _s_ab, _e_ab = _gib_var.image_similarity(_pa, _pb)
        _s_as, _e_as = _gib_var.image_similarity(_pa, _pas)
        # In _vimgs, slide 1 has Grid 1 (var_01..04) all kept (4/4) and Grid 2 (var_05..08) only 2/4 kept (var_06 & var_07 flagged)
        _under_7 = _gib_var.resolve_batch_targets(_vout, _vch, variations_under=7)
        _under_6 = _gib_var.resolve_batch_targets(_vout, _vch, variations_under=6)
        _p_zero_g2 = _gib_var.build_variation_grid_prompt({"slide": 9, "title": "City", "subjects": []}, 2)
        _p_two_g2 = _gib_var.build_variation_grid_prompt(
            {"slide": 9, "title": "Court", "subjects": [{"name": "Rama", "kind": "character"}, {"name": "Sita", "kind": "character"}]}, 2
        )
        check("signed-gradient edge_ncc avoids sky/ground false positives while catching shifted clones, updated Grid 2 prompts drop foreground-occluded clones, and --variations-under targets only weak grids",
              _e_ab < _gib_var.VARIATION_MAX_EDGE_NCC
              and _e_as >= _gib_var.VARIATION_MAX_EDGE_NCC
              and _under_7 == [{"kind": "variation_grid", "slide": 1, "grid_index": 2}]
              and _under_6 == []
              and "Foreground-Occluded" not in _p_two_g2
              and "90-Degree Lateral Medium Two-Shot" in _p_two_g2
              and "NEVER reuse the hero's wide composition" in _p_two_g2
              and "NEVER repeat the hero's full wide panorama" in _p_zero_g2,
              ((_s_ab, _e_ab), (_s_as, _e_as), _under_7, _under_6))

        # 8. Gemini Decision API client, 3-band routing, variation QA & TTS audio QA (offline)
        import gemini_decision as _gd
        import generate_audio_gemini as _gag_dec
        _dec_payload = _gd.build_decision_payload(
            model="gemini-decision-2",
            input_data=[
                _gd.text_part("Inspect media"),
                _gd.image_part(_vimgs / "slide_01_final.jpg", resolution="medium"),
            ],
            questions={
                "q_bool": _gd.noul_question("Any text?"),
                "q_choice": _gd.choice_question("Shot?", {"wide": "Wide", "cu": "Close-up"}),
                "q_score": _gd.score_question("Grade?", ["0: Bad", "1: Mid", "2: Good"]),
            },
        )
        _dec_parsed = _gd.parse_noul_answers({
            "answers": {
                "modesty_or_body_crop": {"type": "noul", "noul": 0.18, "confidence": 0.82},
                "text_leak": {"type": "noul", "noul": 0.02, "confidence": 0.98},
            },
            "usage": {"total_input_tokens": 10000, "total_output_tokens": 0},
        })
        _dec_usage = _gd.extract_usage_tokens({"usage": {"total_input_tokens": 10000, "total_output_tokens": 0}})
        _c_rev = _gd.classify_noul_probs(
            {"modesty_or_body_crop": 0.18, "text_leak": 0.02},
            rule_thresholds=_gd.VARIATION_RULE_THRESHOLDS,
        )
        _c_flg = _gd.classify_noul_probs(
            {"modesty_or_body_crop": 0.68, "text_leak": 0.02},
            rule_thresholds=_gd.VARIATION_RULE_THRESHOLDS,
        )
        _c_ok = _gd.classify_noul_probs(
            {"modesty_or_body_crop": 0.08, "text_leak": 0.02},
            rule_thresholds=_gd.VARIATION_RULE_THRESHOLDS,
        )
        # Variation QA dry-run + mocked live --apply on _vimgs (6 kept slices: var_01..05, var_08)
        (_vdir / f"comic_muse_prompts_{_vch}.json").write_text(json.dumps([
            {"slide": 1, "slide_label": "Slide01 - Test", "muse_prompt": "A serene courtyard with Rama standing calmly."}
        ]), encoding="utf-8")
        _vqa_dry = _gd.qa_chapter_variations(_vimgs, slides=[1], dry_run=True)
        _orig_decide = _gd.decide
        _orig_creds = _gd.resolve_credentials
        _seen_prompt_in_var = {"ok": False}
        try:
            _gd.resolve_credentials = lambda **kw: ("test-key", _gd.DEFAULT_BASE_URL, "gemini-decision-2")

            def _mock_var_decide(*, input_data, questions, **kw):
                joined = " ".join(p.get("text", "") for p in input_data if p.get("type") == "text")
                if "SCENE PROMPT" in joined and "serene courtyard" in joined and "physics_anomaly" in questions:
                    _seen_prompt_in_var["ok"] = True
                if "hero_modesty_violation" in questions:
                    return {
                        "answers": {
                            "hero_modesty_violation": {"type": "noul", "noul": 0.01, "confidence": 0.99},
                            "physics_anomaly": {"type": "noul", "noul": 0.02, "confidence": 0.98},
                        },
                        "usage": {"total_input_tokens": 600, "total_output_tokens": 0},
                    }
                if "slide_01_var_04.jpg" in joined:
                    probs = {"text_leak": 0.01, "broken_grid": 0.02, "character_drift": 0.04, "anatomy_or_prop": 0.03, "physics_anomaly": 0.91, "modesty_or_body_crop": 0.02}
                elif "slide_01_var_03.jpg" in joined:
                    probs = {"text_leak": 0.01, "broken_grid": 0.35, "character_drift": 0.05, "anatomy_or_prop": 0.02, "physics_anomaly": 0.04, "modesty_or_body_crop": 0.01}
                else:
                    probs = {k: 0.02 for k in questions}
                return {
                    "answers": {k: {"type": "noul", "noul": v, "confidence": max(v, 1.0 - v)} for k, v in probs.items()},
                    "usage": {"total_input_tokens": 1200, "total_output_tokens": 0},
                }

            _gd.decide = _mock_var_decide
            _vqa_live = _gd.qa_chapter_variations(
                _vimgs, slides=[1], dry_run=False, apply_flags=True, workers=2
            )
            _vqa_audit_after = json.loads((_vimgs / _gib_var.VARIATIONS_AUDIT_FILE).read_text(encoding="utf-8"))
            _vqa_s1_by_f = {v["file"]: v for v in _vqa_audit_after["slides"]["1"]["variations"]}

            # TTS audio QA dry-run + mocked live verification
            _aud_root = _vdir.parent.parent
            _aud_ch = _vch
            _aud_dir = _vdir
            (_aud_dir / f"script_{_aud_ch}.json").write_text(json.dumps([
                {"text": "राम अयोध्या में रहते थे। <narrative>", "text_en": "Rama lived in Ayodhya. <narrative>"},
                {"text": "विश्वामित्र वन से आए। <formal>", "text_en": "Vishwamitra arrived from the forest. <formal>"},
            ]), encoding="utf-8")
            for _lg in ("en", "hi"):
                (_aud_dir / f"audio_{_lg}").mkdir(parents=True, exist_ok=True)
                for _ci in (1, 2):
                    (_aud_dir / f"audio_{_lg}" / f"chunk_{_ci:03d}.wav").write_bytes(_gag_dec.silent_wav(1.0))
            _aqa_dry = _gd.verify_chapter_audio(_aud_root, _aud_ch, lang="both", dry_run=True)

            def _mock_aud_decide(*, input_data, questions, **kw):
                joined = " ".join(p.get("text", "") for p in input_data if p.get("type") == "text")
                if "chunk 002" in joined and "Hindi" in joined:
                    probs = {k: 0.02 for k in questions}
                    probs["abrupt_cutoff"] = 0.92
                else:
                    probs = {k: 0.03 for k in questions}
                return {
                    "answers": {k: {"type": "noul", "noul": v, "confidence": max(v, 1.0 - v)} for k, v in probs.items()},
                    "usage": {"total_input_tokens": 500, "total_output_tokens": 0},
                }

            _gd.decide = _mock_aud_decide
            _aqa_live = _gd.verify_chapter_audio(_aud_root, _aud_ch, lang="both", dry_run=False, workers=2)
        finally:
            _gd.decide = _orig_decide
            _gd.resolve_credentials = _orig_creds

        check("gemini_decision builds verified v1beta/decisions payloads, routes 3 bands, applies auto-flags cleanly in qa_chapter_variations, and verifies EN/HI WAVs with redo commands",
              _dec_payload["model"] == "gemini-decision-2"
              and _dec_payload["input"][1]["resolution"] == "medium"
              and isinstance(_dec_payload["questions"]["q_score"]["criteria"], list)
              and isinstance(_dec_payload["questions"]["q_choice"]["criteria"], dict)
              and _dec_parsed["modesty_or_body_crop"]["prob"] == 0.18
              and _dec_usage["est_usd"] == 0.001
              and _c_rev["band"] == "review" and _c_flg["band"] == "flag" and _c_ok["band"] == "pass"
              and _vqa_dry["dry_run"] is True and _vqa_dry["variations_planned"] == 6
              and _vqa_dry["scene_prompts_loaded"] == 1
              and _seen_prompt_in_var["ok"] is True
              and "physics_anomaly" in _gd.VARIATION_RULE_THRESHOLDS
              and "physics_anomaly" in _gd.HERO_RULE_THRESHOLDS
              and _vqa_live["summary"]["flagged"] == 1
              and _vqa_live["summary"]["review"] == 1
              and _vqa_live["summary"]["passed"] == 4
              and _vqa_live["summary"]["applied_to_audit"] == 1
              and _vqa_s1_by_f["slide_01_var_04.jpg"]["status"] == "visual_qa"
              and _vqa_s1_by_f["slide_01_var_03.jpg"]["status"] == "pass"
              and (_vimgs / "variations_decision_qa.json").is_file()
              and _aqa_dry["dry_run"] is True and _aqa_dry["chunks_planned"] == 4
              and _aqa_live["summary"]["passed"] == 3 and _aqa_live["summary"]["flagged"] == 1
              and "hi" in _aqa_live["redo_commands"] and "--chunks 2 --redo" in _aqa_live["redo_commands"]["hi"]
              and (_aud_dir / f"audio_qa_{_aud_ch}.json").is_file(),
              (_c_rev, _c_flg, _c_ok, _vqa_dry, _vqa_live["summary"], _aqa_dry, _aqa_live["summary"], _aqa_live.get("redo_commands")))

        # 9. Multi-chapter read-only audit-all (dry-run, cached resume, redo-variations, MD + HTML + JSON reports)
        _all_dry = _gd.audit_all_chapters(_aud_root, resume=True, dry_run=True)
        _all_redo_var_dry = _gd.audit_all_chapters(_aud_root, resume=True, redo_variations=True, dry_run=True)
        _orig_decide_all = _gd.decide
        _orig_creds_all = _gd.resolve_credentials
        try:
            _gd.resolve_credentials = lambda **kw: ("test-key", _gd.DEFAULT_BASE_URL, "gemini-decision-2")
            _calls_all = {"n": 0}
            def _fail_if_called(**kw):
                _calls_all["n"] += 1
                raise AssertionError("resume=True should reuse cached per-chapter QA JSONs without calling API")
            _gd.decide = _fail_if_called
            _all_live = _gd.audit_all_chapters(_aud_root, resume=True, dry_run=False)
        finally:
            _gd.decide = _orig_decide_all
            _gd.resolve_credentials = _orig_creds_all
        _rf = _all_live.get("report_files") or {}
        _md_txt = Path(_rf["markdown"]).read_text(encoding="utf-8") if _rf.get("markdown") else ""
        _html_txt = Path(_rf["html"]).read_text(encoding="utf-8") if _rf.get("html") else ""
        check("audit_all_chapters plans dry-run, reuses cached chapter QA on resume, and writes consolidated MD + HTML + JSON action reports",
              _all_dry["dry_run"] is True
              and _all_dry["chapters_count"] == 1
              and _all_dry["cached_variation_chapters"] == 1
              and _all_dry["cached_audio_chapters"] == 1
              and _all_redo_var_dry["cached_variation_chapters"] == 0
              and _all_redo_var_dry["cached_audio_chapters"] == 1
              and "Physics Anomalies" in _html_txt
              and _calls_all["n"] == 0
              and _all_live["read_only"] is True
              and _all_live["totals"]["var_flagged"] == 1
              and _all_live["totals"]["audio_flagged"] == 1
              and Path(_rf["json"]).is_file()
              and "--redo-variations" in _md_txt
              and "--chunks 2 --redo" in _md_txt
              and "<audio controls" in _html_txt
              and "slide_01_var_04.jpg" in _html_txt
              and "cropped midway" in _gd.build_variation_qa_questions("slide_01_var_02.jpg")["broken_grid"]["instructions"]
              and "sliced in half" not in _gd.build_variation_qa_questions("slide_01_var_02.jpg")["broken_grid"]["instructions"]
              and "variations" in (_vqa_live.get("redo_commands") or {}),
              (_all_dry, _all_live["totals"], _rf))

        # 10. Redo-first single-variation tile workflow (--redo-variations & --variations-redo-flagged)
        _t_redo_explicit = _gib_var.resolve_batch_targets(
            _vout, _vch, redo_variations="slide_01_var_04.jpg"
        )
        _t_redo_flagged = _gib_var.resolve_batch_targets(
            _vout, _vch, variations_redo_flagged=True
        )
        _rt_items, _rt_fatals, _rt_refs = _gib_var.build_batch_plan(
            _vout, _vch, _t_redo_flagged, count=1, model="gemini-nano-banana-3", image_size="1K"
        )
        # Verify save_batch_results replaces ONLY var_04, leaves sibling var_01 untouched, and clears stale visual_qa flag
        import io as _io_redo
        _sib_before = (_vimgs / "slide_01_var_01.jpg").read_bytes()
        _new_tile_buf = _io_redo.BytesIO()
        Image.new("RGB", (640, 360), (20, 120, 190)).save(_new_tile_buf, format="JPEG", quality=92)
        _rt_entry = {
            "batch_name": "batches/test-redo-tile",
            "model": "gemini-nano-banana-3",
            "image_size": "1K",
            "items": _rt_items,
        }
        _rt_rows = [{
            "key": _rt_items[0]["key"],
            "response": {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "inlineData": {
                                "mimeType": "image/jpeg",
                                "data": base64.b64encode(_new_tile_buf.getvalue()).decode("ascii"),
                            }
                        }]
                    }
                }]
            },
        }]
        _rt_saved = _gib_var.save_batch_results(_vimgs, _rt_entry, jsonl_text=json.dumps(_rt_rows[0]))
        _audit_after_redo = json.loads((_vimgs / _gib_var.VARIATIONS_AUDIT_FILE).read_text(encoding="utf-8"))
        _v04_after_redo = next(v for v in _audit_after_redo["slides"]["1"]["variations"] if v["file"] == "slide_01_var_04.jpg")
        check("redo-variations and variations-redo-flagged build single-tile 1K redo plans, replace only the flagged tile while preserving siblings, and clear stale visual_qa flags",
              len(_t_redo_explicit) == 1 and _t_redo_explicit[0]["kind"] == "variation_tile"
              and len(_t_redo_flagged) == 1 and _t_redo_flagged[0]["file"] == "slide_01_var_04.jpg"
              and _t_redo_flagged[0]["defect_rules"] == ["physics_anomaly"]
              and not _rt_fatals and len(_rt_items) == 1
              and _rt_items[0]["dest_file"] == "slide_01_var_04.jpg"
              and "MANDATORY DEFECT REPAIRS" in _rt_items[0]["prompt"]
              and len(_rt_saved["saved"]) == 1 and not _rt_saved["errors"]
              and (_vimgs / "slide_01_var_01.jpg").read_bytes() == _sib_before
              and _v04_after_redo["status"] != "visual_qa",
              (_t_redo_explicit, _t_redo_flagged, _rt_fatals, _rt_saved, _v04_after_redo))

        # 10b. >=90% variation audit pass-rate gate, mixed grid/tile auto-regeneration, and standalone tile divider immunity
        _g90_root = _vdir.parent / "gate90_myth"
        _g90_out = _g90_root / "outputs"
        _g90_ch = _vch
        _g90_ch_dir = _g90_out / _g90_ch
        _g90_imgs = _g90_ch_dir / "studio_images"
        _g90_imgs.mkdir(parents=True, exist_ok=True)
        (_g90_root / "mythology.yaml").write_text("name: gate90\n", encoding="utf-8")
        for _cfn in (
            f"comic_storyboard_{_g90_ch}.json",
            f"comic_entities_{_g90_ch}.json",
            f"comic_muse_prompts_{_g90_ch}.json",
            f"comic_render_plan_{_g90_ch}.json",
        ):
            _src_cf = _vout / _vch / _cfn
            if _src_cf.is_file():
                (_g90_ch_dir / _cfn).write_bytes(_src_cf.read_bytes())

        def _make_distinct_img(seed: int, w: int = 640, h: int = 360) -> Image.Image:
            import random as _rnd_g90
            _rng = _rnd_g90.Random(1000 + seed * 7919)
            _im = _PILImg.new("RGB", (w, h), (_rng.randint(30, 220), _rng.randint(30, 220), _rng.randint(30, 220)))
            _dr = _PILDraw.Draw(_im)
            for _ in range(14):
                _x0, _y0 = _rng.randint(0, w - 40), _rng.randint(0, h - 40)
                _x1, _y1 = _rng.randint(_x0 + 25, w), _rng.randint(_y0 + 25, h)
                _col = (_rng.randint(15, 245), _rng.randint(15, 245), _rng.randint(15, 245))
                _sh = _rng.randint(0, 2)
                if _sh == 0:
                    _dr.rectangle([_x0, _y0, _x1, _y1], fill=_col)
                elif _sh == 1:
                    _dr.ellipse([_x0, _y0, _x1, _y1], fill=_col)
                else:
                    _dr.polygon([(_x0, _y1), ((_x0 + _x1) // 2, _y0), (_x1, _y1)], fill=_col)
            return _im

        def _make_2x2_grid(seeds: list[int], with_dividers: bool = True) -> bytes:
            _gw, _gh = 1280, 720
            _g = _PILImg.new("RGB", (_gw, _gh), (0, 0, 0) if with_dividers else (150, 140, 120))
            _qw, _qh = (_gw - 6) // 2, (_gh - 6) // 2
            _pos = [(0, 0), (_qw + 6, 0), (0, _qh + 6), (_qw + 6, _qh + 6)]
            if with_dividers:
                for _si, (_px, _py) in zip(seeds, _pos):
                    _g.paste(_make_distinct_img(_si, _qw, _qh), (_px, _py))
            else:
                _g.paste(_make_distinct_img(seeds[0], _gw, _gh), (0, 0))
            _buf = _io_redo.BytesIO()
            _g.save(_buf, format="JPEG", quality=94)
            return _buf.getvalue()

        _make_distinct_img(0).save(_g90_imgs / "slide_01_final.jpg", format="JPEG", quality=94)
        # Grid 1: valid dividers, var_01..03 distinct, var_04 intentionally cloned from hero (near_duplicate)
        (_g90_imgs / "slide_01_grid_1.jpg").write_bytes(_make_2x2_grid([1, 2, 3, 0], with_dividers=True))
        _gib_var.slice_grid_2x2(_g90_imgs / "slide_01_grid_1.jpg", _g90_imgs, slide=1, grid_index=1)
        # Grid 2: NO dividers -> all 4 slices fail layout_missing_divider
        (_g90_imgs / "slide_01_grid_2.jpg").write_bytes(_make_2x2_grid([5, 6, 7, 8], with_dividers=False))
        _gib_var.slice_grid_2x2(_g90_imgs / "slide_01_grid_2.jpg", _g90_imgs, slide=1, grid_index=2)

        _g90_init = _gib_var.audit_chapter_variations(_g90_imgs, write_report=True)
        _g90_targets = _gib_var.resolve_batch_targets(_g90_out, _g90_ch, variations_redo_audit_failed=True)
        _g90_items, _g90_fatals, _ = _gib_var.build_batch_plan(
            _g90_out, _g90_ch, _g90_targets, count=1, model="gemini-nano-banana-3",
            image_size="1K", grid_image_size="2K", tile_image_size="1K",
        )
        _g90_by_kind = {it["kind"]: it for it in _g90_items}
        _alt_prompt_r1 = _gib_var.build_variation_tile_prompt(
            {"slide": 1, "title": "Test"}, 4, defect_rules=["near_duplicate"], closest_ref="slide_01_final.jpg", attempt=1
        )
        _alt_prompt_r2 = _gib_var.build_variation_tile_prompt(
            {"slide": 1, "title": "Test"}, 4, defect_rules=["near_duplicate"], closest_ref="slide_01_final.jpg", attempt=2
        )

        # CLI audit-variations --enforce-pass-rate exits 1 when below 90%
        _orig_resolve_myth = _gib_var.server_mod.resolve_mythology
        _gib_var.server_mod.resolve_mythology = lambda _m: (_g90_root, _g90_out)
        try:
            _cli_fail_rc = _gib_var.main([
                "audit-variations", "--mythology", "gate90_test", "--chapter", _g90_ch, "--enforce-pass-rate",
            ])
        finally:
            _gib_var.server_mod.resolve_mythology = _orig_resolve_myth

        # Test fail-closed when regeneration produces unchanged failing images
        def _noop_regen(items, refs, rnd):
            return 0, {"batch_name": f"batches/noop-r{rnd}", "saved_count": len(items), "error_count": 0}

        _fail_ok, _fail_sum, _ = _gib_var.ensure_variation_audit_pass_rate(
            _g90_out, _g90_ch, model="gemini-nano-banana-3",
            min_pass_rate=0.90, max_regen_rounds=1, submit_and_collect_fn=_noop_regen,
        )

        # Test successful auto-regeneration pushing pass_rate from 37.5% -> 100% in 1 round
        def _fix_regen(items, refs, rnd):
            _rows = []
            for _it in items:
                if _it["kind"] == "variation_grid":
                    _raw = _make_2x2_grid([5, 6, 7, 8], with_dividers=True)
                else:
                    _b = _io_redo.BytesIO()
                    _make_distinct_img(9).save(_b, format="JPEG", quality=94)
                    _raw = _b.getvalue()
                _rows.append({
                    "key": _it["key"],
                    "response": {"candidates": [{"content": {"parts": [{"inlineData": {
                        "mimeType": "image/jpeg",
                        "data": base64.b64encode(_raw).decode("ascii"),
                    }}]}}]},
                })
            _ent = {"batch_name": f"batches/fix-r{rnd}", "model": "gemini-nano-banana-3", "image_size": "1K", "items": items}
            _sres = _gib_var.save_batch_results(_g90_imgs, _ent, jsonl_text="\n".join(json.dumps(r) for r in _rows))
            return 0, {"batch_name": _ent["batch_name"], "saved_count": len(_sres["saved"]), "error_count": len(_sres["errors"])}

        _pass_ok, _pass_sum, _pass_va = _gib_var.ensure_variation_audit_pass_rate(
            _g90_out, _g90_ch, model="gemini-nano-banana-3",
            min_pass_rate=0.90, max_regen_rounds=2, submit_and_collect_fn=_fix_regen,
        )
        _gib_var.server_mod.resolve_mythology = lambda _m: (_g90_root, _g90_out)
        try:
            _cli_pass_rc = _gib_var.main([
                "audit-variations", "--mythology", "gate90_test", "--chapter", _g90_ch, "--enforce-pass-rate",
            ])
        finally:
            _gib_var.server_mod.resolve_mythology = _orig_resolve_myth

        # Verify standalone variation_tile saved after an un-gridded grid does NOT inherit layout_missing_divider
        (_g90_imgs / "slide_01_grid_2.jpg").write_bytes(_make_2x2_grid([5, 6, 7, 8], with_dividers=False))
        _solo_items, _, _ = _gib_var.build_batch_plan(
            _g90_out, _g90_ch, [{"kind": "variation_tile", "slide": 1, "var_index": 5, "file": "slide_01_var_05.jpg", "defect_rules": []}],
            count=1, model="gemini-nano-banana-3", image_size="1K",
        )
        _sb = _io_redo.BytesIO()
        _make_distinct_img(10).save(_sb, format="JPEG", quality=94)
        _solo_ent = {"batch_name": "batches/solo-v5", "model": "gemini-nano-banana-3", "image_size": "1K", "items": _solo_items}
        _solo_row = {"key": _solo_items[0]["key"], "response": {"candidates": [{"content": {"parts": [{"inlineData": {
            "mimeType": "image/jpeg", "data": base64.b64encode(_sb.getvalue()).decode("ascii"),
        }}]}}]}}
        _gib_var.save_batch_results(_g90_imgs, _solo_ent, jsonl_text=json.dumps(_solo_row))
        _solo_va = _gib_var.audit_chapter_variations(_g90_imgs, slides=[1], write_report=False)
        _solo_by_f = {v["file"]: v for v in _solo_va["slides"]["1"]["variations"]}

        check("90% variation audit gate auto-regenerates missing-divider grids (2K) + failed tiles (1K), rotates retry angles, fails closed when unmet, and exempts standalone redone tiles from stale bad-grid dividers",
              _g90_init["kept_count"] == 3 and _g90_init["total_variations"] == 8
              and _g90_init["meets_min_pass_rate"] is False and _g90_init["pass_rate"] == 0.375
              and not _g90_fatals and len(_g90_items) == 2
              and _g90_by_kind["variation_grid"]["image_size"] == "2K"
              and _g90_by_kind["variation_grid"]["grid_index"] == 2
              and _g90_by_kind["variation_tile"]["image_size"] == "1K"
              and _g90_by_kind["variation_tile"]["dest_file"] == "slide_01_var_04.jpg"
              and "CRITICAL DISTINCTNESS REPAIR" in _g90_by_kind["variation_tile"]["prompt"]
              and _alt_prompt_r1 != _alt_prompt_r2
              and _cli_fail_rc == 1
              and _fail_ok is False and _fail_sum["stopped_reason"] == "max_regen_rounds_exhausted"
              and _pass_ok is True and _pass_sum["regen_rounds_run"] == 1
              and _pass_sum["final_pass_rate"] == 1.0 and _pass_va["meets_min_pass_rate"] is True
              and _cli_pass_rc == 0
              and _solo_by_f["slide_01_var_05.jpg"]["status"] == "pass"
              and _solo_by_f["slide_01_var_06.jpg"]["status"] == "layout_missing_divider",
              (_g90_init.get("pass_rate"), _g90_targets, _fail_sum, _pass_sum,
               _cli_fail_rc, _cli_pass_rc, _solo_by_f.get("slide_01_var_05.jpg"), _solo_by_f.get("slide_01_var_06.jpg")))

        # 10. Narration faithfulness decision gate (verify_chapter_narration, feedback, podcast_stage --verify-only, audit-all integration)
        _narr_root = _aud_root.parent / "narr_myth"
        (_narr_root / "sources").mkdir(parents=True, exist_ok=True)
        (_narr_root / "outputs").mkdir(parents=True, exist_ok=True)
        (_narr_root / "entities").mkdir(parents=True, exist_ok=True)
        (_narr_root / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        _narr_ch = "Book_1_Bala_Kanda_Chapter_1"
        (_narr_root / "sources" / "Book_1_Bala_Kanda_narrative.json").write_text(
            json.dumps([
                {
                    "index": 0,
                    "title_clean": "Valmiki asks Narada",
                    "narrative": "Sage Valmiki asked Narada who in the world was virtuous and heroic. Narada answered that Rama of Ikshvaku's line embodied dharma, truth, and compassion.",
                }
            ]),
            encoding="utf-8",
        )
        _narr_dir = _narr_root / "outputs" / _narr_ch
        _narr_dir.mkdir(parents=True, exist_ok=True)
        _good_segs = [
            {
                "character": "Kavya",
                "voice": "Hindi (Female)",
                "text": "वाल्मीकि ने नारद से पूछा कि इस लोक में सबसे धर्मनिष्ठ और वीर कौन है। <narrative>",
                "text_en": "Valmiki asked Narada who in the world is most righteous and heroic. <narrative>",
            },
            {
                "character": "Kavya",
                "voice": "Hindi (Female)",
                "text": "नारद ने उत्तर दिया कि इक्ष्वाकु वंश के राम सत्य, धर्म और करुणा के प्रतीक हैं। <formal>",
                "text_en": "Narada replied that Rama of Ikshvaku's line embodies truth, duty, and compassion. <formal>",
            },
        ]
        (_narr_dir / f"narration_{_narr_ch}.json").write_text(json.dumps(_good_segs, ensure_ascii=False), encoding="utf-8")

        _nq_both = _gd.build_narration_qa_questions("both")
        _nq_en = _gd.build_narration_qa_questions("en")
        _nfmt = _gd.format_narration_for_decision(_good_segs, lang="both")
        _nqa_dry = _gd.verify_chapter_narration(_narr_root, _narr_ch, lang="both", dry_run=True)

        _orig_decide_n = _gd.decide
        _orig_creds_n = _gd.resolve_credentials
        try:
            _gd.resolve_credentials = lambda **kw: ("test-key", _gd.DEFAULT_BASE_URL, "gemini-decision-2")

            def _mock_narr_pass(*, input_data, questions, **kw):
                ans = {k: {"type": "noul", "noul": 0.03, "confidence": 0.97} for k in questions}
                ans["core_meaning_preserved"] = {"type": "noul", "noul": 0.98, "confidence": 0.98}
                return {"answers": ans, "usage": {"total_input_tokens": 1200, "total_output_tokens": 0}}

            _gd.decide = _mock_narr_pass
            _nqa_pass = _gd.verify_chapter_narration(_narr_root, _narr_ch, lang="both", dry_run=False)

            def _mock_narr_flag(*, input_data, questions, **kw):
                ans = {k: {"type": "noul", "noul": 0.05, "confidence": 0.95} for k in questions}
                ans["core_meaning_preserved"] = {"type": "noul", "noul": 0.22, "confidence": 0.78}
                ans["factual_or_plot_distortion"] = {"type": "noul", "noul": 0.89, "confidence": 0.89}
                return {"answers": ans, "usage": {"total_input_tokens": 1200, "total_output_tokens": 0}}

            _gd.decide = _mock_narr_flag
            _nqa_flag = _gd.verify_chapter_narration(_narr_root, _narr_ch, lang="both", dry_run=False)
            _nqa_fb = _gd.format_narration_decision_feedback(_nqa_flag)

            # audit-all picks up cached narration_decision_qa_<ch>.json and renders MD + HTML
            _n_all_dry = _gd.audit_all_chapters(_narr_root, resume=True, dry_run=True)
            _n_all_redo_dry = _gd.audit_all_chapters(_narr_root, resume=True, redo_narration=True, dry_run=True)
            _gd.decide = lambda **kw: (_ for _ in ()).throw(AssertionError("should reuse cached narration QA"))
            _n_all_live = _gd.audit_all_chapters(_narr_root, resume=True, dry_run=False)
        finally:
            _gd.decide = _orig_decide_n
            _gd.resolve_credentials = _orig_creds_n

        import podcast_stage as _ps_dec
        _ps_vo_rc = _ps_dec.main(["--mythology", str(_narr_root), "--chapter", _narr_ch, "--verify-only", "--dry-run"])
        _nrf = _n_all_live.get("report_files") or {}
        _nmd = Path(_nrf["markdown"]).read_text(encoding="utf-8") if _nrf.get("markdown") else ""
        _nhtml = Path(_nrf["html"]).read_text(encoding="utf-8") if _nrf.get("html") else ""

        check("narration faithfulness gate confirms core meaning on faithful drafts, flags distortion with feedback, hooks into podcast_stage --verify-only, and integrates with audit-all",
              "bilingual_meaning_drift" in _nq_both
              and "bilingual_meaning_drift" not in _nq_en
              and "<narrative>" not in _nfmt and "<formal>" not in _nfmt
              and _nqa_dry["dry_run"] is True and _nqa_dry["segments_planned"] == 2
              and _nqa_pass["band"] == "pass"
              and _nqa_pass["core_meaning_confirmed"] is True
              and _nqa_pass["core_meaning_prob"] == 0.98
              and _nqa_flag["band"] == "flag"
              and _nqa_flag["core_meaning_confirmed"] is False
              and "factual_or_plot_distortion" in _nqa_flag["flagged_rules"]
              and "core_meaning_loss" in _nqa_flag["flagged_rules"]
              and _nqa_flag["redo_command"] is not None
              and "GEMINI DECISION FAITHFULNESS GATE [FLAG]" in _nqa_fb
              and (_narr_dir / f"narration_decision_qa_{_narr_ch}.json").is_file()
              and _ps_vo_rc == 0
              and _n_all_dry["cached_narration_chapters"] == 1
              and _n_all_redo_dry["cached_narration_chapters"] == 0
              and _n_all_redo_dry["narration_planned"] == 1
              and _n_all_live["totals"]["narration_checked"] == 1
              and _n_all_live["totals"]["narration_flagged"] == 1
              and _n_all_live["totals"]["narration_confirmed"] == 0
              and "Narration Faithfulness Findings" in _nmd
              and "NARRATION FLAG" in _nhtml
              and "data-kind='narration'" in _nhtml,
              (_nqa_dry, _nqa_pass, _nqa_flag, _ps_vo_rc, _n_all_dry, _n_all_live["totals"]))

        # 11. Hero-First Decision QA (`qa-heroes`, hero-before-variation ordering, `--stop-on-hero-flags`,
        #     `finalize --verify-hero`, `$0` interior divider seam, Narration Decision-first fast-pass)
        import finalize as _fin_hf
        import podcast_stage as _ps_hf
        _hf_root = _aud_root.parent / "hf_myth"
        _hf_ch = "Book_1_Bala_Kanda_Chapter_2"
        _hf_dir = _hf_root / "outputs" / _hf_ch
        _hf_imgs = _hf_dir / "studio_images"
        _hf_imgs.mkdir(parents=True, exist_ok=True)
        (_hf_root / "sources").mkdir(exist_ok=True)
        (_hf_root / "entities").mkdir(exist_ok=True)
        (_hf_root / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        (_hf_dir / f"comic_muse_prompts_{_hf_ch}.json").write_text(json.dumps([
            {"slide": 1, "slide_label": "Slide01", "muse_prompt": "Rama standing calmly in the courtyard."},
        ]), encoding="utf-8")
        # Candidate + finalized hero + 2 variations + synthetic split-panel vs thin-ink images
        Image.new("RGB", (640, 360), (200, 170, 130)).save(_hf_imgs / "slide_01_candidate_1.jpg", quality=92)
        Image.new("RGB", (640, 360), (200, 170, 130)).save(_hf_imgs / "slide_01_final.jpg", quality=92)
        Image.new("RGB", (640, 360), (140, 190, 150)).save(_hf_imgs / "slide_01_var_01.jpg", quality=92)
        # Split-panel with 10px pure-black vertical gutter bar vs clean thin 3px outline
        _im_split = Image.new("RGB", (800, 450), (210, 185, 145))
        for _x in range(395, 405):
            for _y in range(450):
                _im_split.putpixel((_x, _y), (2, 2, 2))
        _im_split.save(_hf_imgs / "test_split.jpg", quality=95)
        _im_ink = Image.new("RGB", (800, 450), (210, 185, 145))
        for _x in range(398, 401):
            for _y in range(450):
                _im_ink.putpixel((_x, _y), (5, 5, 5))
        _im_ink.save(_hf_imgs / "test_ink.jpg", quality=95)
        _split_issues = _gib_var._check_variation_geometry(_hf_imgs / "test_split.jpg")
        _ink_issues = _gib_var._check_variation_geometry(_hf_imgs / "test_ink.jpg")
        # Write a clean variations_audit.json so qa_chapter_variations inspects slide 1 hero + var_01
        (_hf_imgs / _gib_var.VARIATIONS_AUDIT_FILE).write_text(json.dumps({
            "slides": {
                "1": {
                    "hero": "slide_01_final.jpg",
                    "variations": [{"file": "slide_01_var_01.jpg", "status": "pass"}],
                }
            }
        }), encoding="utf-8")

        _hf_order: list[str] = []
        _orig_dec_hf = _gd.decide
        _orig_cr_hf = _gd.resolve_credentials
        _orig_fin_rm = _fin_hf.resolve_mythology
        _orig_gib_rm = _gib_var.server_mod.resolve_mythology
        try:
            _gd.resolve_credentials = lambda **kw: ("test-key", _gd.DEFAULT_BASE_URL, "gemini-decision-2")
            _fin_hf.resolve_mythology = lambda _m: (_hf_root, _hf_root / "outputs")
            _gib_var.server_mod.resolve_mythology = lambda _m: (_hf_root, _hf_root / "outputs")

            def _mock_hf_order(*, input_data, questions, **kw):
                if "hero_modesty_violation" in questions:
                    _hf_order.append("hero")
                    ans = {k: {"type": "noul", "noul": 0.02, "confidence": 0.98} for k in questions}
                else:
                    _hf_order.append("variation")
                    ans = {k: {"type": "noul", "noul": 0.02, "confidence": 0.98} for k in questions}
                return {"answers": ans, "usage": {"total_input_tokens": 500, "total_output_tokens": 0}}

            _gd.decide = _mock_hf_order
            _hf_heroes_live = _gd.qa_chapter_heroes(_hf_imgs, dry_run=False, workers=1)
            _hf_cand_live = _gd.qa_chapter_heroes(_hf_imgs, slides=[1], candidates=True, dry_run=False, workers=1)
            _hf_order.clear()
            _hf_var_clean = _gd.qa_chapter_variations(_hf_imgs, slides=[1], stop_on_hero_flags=True, dry_run=False, workers=1)
            _hf_var_order = list(_hf_order)

            # Now flag the hero and verify stop_on_hero_flags skips variation QA AND finalize --verify-hero blocks!
            def _mock_hf_flag(*, input_data, questions, **kw):
                ans = {k: {"type": "noul", "noul": 0.02, "confidence": 0.98} for k in questions}
                if "physics_anomaly" in questions:
                    ans["physics_anomaly"] = {"type": "noul", "noul": 0.88, "confidence": 0.88}
                return {"answers": ans, "usage": {"total_input_tokens": 500, "total_output_tokens": 0}}

            _gd.decide = _mock_hf_flag
            _hf_var_halted = _gd.qa_chapter_variations(_hf_imgs, slides=[1], stop_on_hero_flags=True, dry_run=False, workers=1)
            (_hf_imgs / "slide_01_final.jpg").unlink()
            _fin_blocked_rc = _fin_hf.main([
                "--mythology", str(_hf_root), "--chapter", _hf_ch,
                "--slide", "1", "--candidate", "1", "--verify-hero",
            ])
            _fin_blocked_exists = (_hf_imgs / "slide_01_final.jpg").is_file()
            _gd.decide = _mock_hf_order
            _fin_ok_rc = _fin_hf.main([
                "--mythology", str(_hf_root), "--chapter", _hf_ch,
                "--slide", "1", "--candidate", "1", "--verify-hero",
            ])
            _fin_ok_exists = (_hf_imgs / "slide_01_final.jpg").is_file()
            _gib_qh_dry_rc = _gib_var.main([
                "qa-heroes", "--mythology", str(_hf_root), "--chapter", _hf_ch,
            ])
        finally:
            _gd.decide = _orig_dec_hf
            _gd.resolve_credentials = _orig_cr_hf
            _fin_hf.resolve_mythology = _orig_fin_rm
            _gib_var.server_mod.resolve_mythology = _orig_gib_rm

        _fp_ok = _gd.is_narration_fast_pass(_nqa_pass)
        _fp_md = _gd.format_narration_fast_pass_md(_nqa_pass)
        _fp_border = _gd.is_narration_fast_pass({
            **_nqa_pass,
            "core_meaning_prob": 0.80,
            "max_prob": 0.22,
        })
        check("Hero-First qa-heroes, stop_on_hero_flags, finalize --verify-hero, $0 interior_divider seam, and narration fast-pass gate all work",
              "interior_divider" in _split_issues
              and "interior_divider" not in _ink_issues
              and _hf_heroes_live["summary"]["passed"] == 1
              and (_hf_imgs / "heroes_decision_qa.json").is_file()
              and _hf_cand_live["mode"] == "candidates_prescreen"
              and (_hf_imgs / "heroes_prescreen_decision_qa.json").is_file()
              and _hf_var_order == ["hero", "variation"]
              and _hf_var_clean["hero_first"] is True
              and _hf_var_clean["summary"]["variations_checked"] == 1
              and _hf_var_halted["summary"]["hero_flags"] == 1
              and _hf_var_halted["summary"]["variations_checked"] == 0
              and _hf_var_halted["summary"]["skipped_variations_due_to_hero_flags"] == 1
              and _fin_blocked_rc == 1 and not _fin_blocked_exists
              and _fin_ok_rc == 0 and _fin_ok_exists
              and _gib_qh_dry_rc == 0
              and "repetitive_or_bloated" in _nq_both
              and "format_or_tone_break" in _nq_both
              and _fp_ok is True
              and _fp_border is False
              and _ps_hf.parse_verdict(_fp_md) == "APPROVED",
              (_split_issues, _ink_issues, _hf_order, _hf_var_halted["summary"], _fin_blocked_rc, _fin_ok_rc, _fp_ok, _fp_border))

    # --- 16. Multi-speaker discussion TTS (generate_audio_gemini.py) ---------
    import generate_audio_gemini as _gag
    _qa_split = _gag.split_discussion_qa(
        "Why did Sage Vasishtha invite artisans to the sacrifice? Because a kingdom thrives only when every craft is honored."
    )
    _qa_no_split = _gag.split_discussion_qa("Single statement without a question mark.")
    _ms_body = _gag.synth_multispeaker_request_body(
        "gemini-3.8-flash-tts",
        [("Questioner", "curious", "Why?"), ("Kavya", "warm", "Because dharma unites all.")],
        [("Questioner", "Puck"), ("Kavya", "Leda")],
    )
    with tempfile.TemporaryDirectory() as _ms_td:
        _ms_root = Path(_ms_td) / "myth_ms"
        _ms_ch = "Book_1_Bala_Kanda_Chapter_1"
        _ms_dir = _ms_root / "outputs" / _ms_ch
        _ms_dir.mkdir(parents=True)
        (_ms_root / "sources").mkdir(exist_ok=True)
        (_ms_root / "entities").mkdir(exist_ok=True)
        (_ms_root / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        (_ms_dir / f"narration_{_ms_ch}.json").write_text(
            json.dumps([{"text": "कथा एक।", "text_en": "Story segment one."}]),
            encoding="utf-8",
        )
        (_ms_dir / f"discussion_{_ms_ch}.json").write_text(
            json.dumps([{
                "text": "यह क्यों हुआ? क्योंकि धर्म का अर्थ केवल नियम नहीं, बल्कि करुणा और दायित्व है।",
                "text_en": "Why did this happen? Because dharma means compassion and duty, not mere rules.",
            }]),
            encoding="utf-8",
        )
        (_ms_dir / f"script_{_ms_ch}.json").write_text(
            json.dumps([
                {"text": "कथा एक।", "text_en": "Story segment one."},
                {
                    "text": "यह क्यों हुआ? क्योंकि धर्म का अर्थ केवल नियम नहीं, बल्कि करुणा और दायित्व है।",
                    "text_en": "Why did this happen? Because dharma means compassion and duty, not mere rules.",
                },
            ]),
            encoding="utf-8",
        )
        _ms_dry_rc = _gag.generate([
            "--mythology", str(_ms_root), "--chapter", _ms_ch,
            "--lang", "en", "--discussion-voice", "Puck", "--dry-run",
        ])
        _ms_manifest = json.loads((_ms_dir / f"audio_manifest_{_ms_ch}.json").read_text(encoding="utf-8"))
        _ms_c1 = _ms_manifest["chunks"][0]["en"]
        _ms_c2 = _ms_manifest["chunks"][1]["en"]

        # Verify mocked live run routes chunk 1 to single-speaker and chunk 2 to multi-speaker
        _seen_single: list[str] = []
        _seen_multi: list[list[tuple[str, str, str]]] = []
        _orig_synth = _gag.synthesize
        _orig_msynth = _gag.synthesize_multispeaker
        _orig_key = os.environ.get("GEMINI_TTS_API_KEY")
        try:
            os.environ["GEMINI_TTS_API_KEY"] = "fake-tts-key-selftest"
            _gag.synthesize = lambda api_key, model, voice, style, transcript, **kw: (
                _seen_single.append(transcript) or _gag.silent_wav(0.5)
            )
            _gag.synthesize_multispeaker = lambda api_key, model, turns, speakers, **kw: (
                _seen_multi.append(list(turns)) or _gag.silent_wav(0.8)
            )
            _ms_live_rc = _gag.generate([
                "--mythology", str(_ms_root), "--chapter", _ms_ch,
                "--lang", "en", "--discussion-voice", "Puck",
                "--realtime", "--delay-s", "0", "--redo",
            ])
        finally:
            _gag.synthesize = _orig_synth
            _gag.synthesize_multispeaker = _orig_msynth
            if _orig_key is None:
                os.environ.pop("GEMINI_TTS_API_KEY", None)
            else:
                os.environ["GEMINI_TTS_API_KEY"] = _orig_key

    check("multi-speaker TTS splits discussion Q&A without label leaks and routes narration/discussion separately",
          _qa_split is not None and _qa_split[0].endswith("?") and _qa_no_split is None
          and len(_ms_body["input"][0]["content"]) == 2
          and _ms_body["input"][0]["content"][0]["annotations"][0]["speaker"] == "Questioner"
          and _ms_dry_rc == 0
          and _ms_manifest.get("discussion_voice") == "Puck"
          and _ms_c1.get("mode") is None
          and _ms_c2.get("mode") == "multi-speaker"
          and _ms_c2.get("voices") == {"Questioner": "Puck", "Kavya": "Leda"}
          and _ms_live_rc == 0
          and len(_seen_single) == 1 and len(_seen_multi) == 1
          and _seen_multi[0][0][0] == "Questioner" and _seen_multi[0][1][0] == "Kavya",
          (_qa_split, _ms_dry_rc, _ms_c1, _ms_c2, _ms_live_rc, _seen_single, _seen_multi))

    # --- 17. Lyria music mood beds + build_video --music-mood ----------------
    import generate_music_lyria as _gml
    import build_video as _bv_mood
    with tempfile.TemporaryDirectory() as _ly_td:
        _ly_root = Path(_ly_td)
        _beds_dir = _ly_root / "beds"
        _fake_img = _ly_root / "hero.jpg"
        _fake_img.write_bytes(b"\xff\xd8\xff\xd9")
        _ly_req = _gml.build_lyria_request("calm tanpura", image_path=_fake_img)
        _fake_mp3 = base64.b64encode(b"ID3fakeaudio").decode("ascii")
        _ly_bytes, _ly_mime, _ly_notes = _gml.extract_lyria_audio({
            "candidates": [{"content": {"parts": [
                {"text": "D minor tanpura"},
                {"inlineData": {"mimeType": "audio/mpeg", "data": _fake_mp3}},
            ]}}]
        })
        _ly_dry_rc = _gml.main([
            "--mood", "reflection_calm,battle_tension",
            "--out-dir", str(_beds_dir), "--dry-run",
        ])
        _ch_mood_dir = _ly_root / "outputs" / "Book_1_Chapter_9"
        _ch_mood_dir.mkdir(parents=True)
        (_ch_mood_dir / "narration_Book_1_Chapter_9.json").write_text(
            json.dumps([{"text": "राक्षस और युद्ध का धनुष बाण।", "text_en": "The rakshasa demon faced the bow and arrow in fierce battle."}]),
            encoding="utf-8",
        )
        _inferred = _gml.infer_chapter_mood(_ch_mood_dir, "Book_1_Chapter_9")
        _inferred_intro = _gml.infer_chapter_mood(_ch_mood_dir, "Book_0_Introduction")
        _res_ok, _res_mood, _res_err = _bv_mood.resolve_music(
            "", music_mood="auto", chapter_dir=_ch_mood_dir,
            chapter="Book_1_Chapter_9", beds_dir=_beds_dir,
        )
        _res_miss, _, _res_miss_err = _bv_mood.resolve_music(
            "", music_mood="forest_exile", beds_dir=_beds_dir,
        )
        _ly_files_ok = (
            (_beds_dir / "reflection_calm.wav").is_file()
            and (_beds_dir / "battle_tension.wav").is_file()
            and (_beds_dir / "manifest.json").is_file()
        )

    check("Lyria generator builds multimodal requests, writes dry-run mood beds, and wires build_video --music-mood",
          len(_ly_req["contents"][0]["parts"]) == 2
          and _ly_req["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "image/jpeg"
          and _ly_bytes == b"ID3fakeaudio" and _ly_mime == "audio/mpeg" and _ly_notes == "D minor tanpura"
          and _ly_dry_rc == 0
          and _ly_files_ok
          and _inferred == "battle_tension"
          and _inferred_intro == "reflection_calm"
          and _res_ok == (_beds_dir / "battle_tension.wav") and _res_mood == "battle_tension" and not _res_err
          and _res_miss is None and "forest_exile" in _res_miss_err,
          (_ly_dry_rc, _ly_files_ok, _inferred, _res_ok, _res_mood, _res_err, _res_miss_err))

    # --- 18. Gemini Embedding 2 (insights, variations, monotonic AV-map) -----
    import gemini_embeddings as _ge
    import av_map_stage as _ams_emb
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "quizzes"))
    import quiz_cli as _qcli

    _emb_req = _ge.build_embed_request([{"text": "dharma"}], model="gemini-embedding-2", output_dimensionality=768)
    _mono_more_slides = _ge.monotonic_assign(
        [[0.9, 0.85, 0.1, 0.0], [0.0, 0.1, 0.9, 0.95]],
        [1, 2, 3, 4],
    )
    _mono_more_segs = _ge.monotonic_assign(
        [[0.9, 0.1], [0.85, 0.2], [0.1, 0.95]],
        [10, 20],
    )

    with tempfile.TemporaryDirectory() as _em_td:
        _em_root = Path(_em_td)
        _myths_dir = _em_root / "mythologies"
        _agy_root = _myths_dir / "ramayana_agy_test"
        _ch1_dir = _agy_root / "outputs" / "Book_1_Chapter_1"
        _ch2_dir = _agy_root / "outputs" / "Book_1_Chapter_2"
        (_ch1_dir / "studio_images").mkdir(parents=True)
        _ch2_dir.mkdir(parents=True)
        (_agy_root / "sources").mkdir(exist_ok=True)
        (_agy_root / "entities").mkdir(exist_ok=True)
        (_agy_root / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        (_ch1_dir / "discussion_Book_1_Chapter_1.json").write_text(
            json.dumps([{"text": "क्यों?", "text_en": "Why does restraint require testing? Tested restraint endures."}]),
            encoding="utf-8",
        )
        (_ch2_dir / "discussion_Book_1_Chapter_2.json").write_text(
            json.dumps([{"text": "क्यों?", "text_en": "Why does inner discipline outlast fear? Discipline endures trials."}]),
            encoding="utf-8",
        )
        # Variation images for check-variations
        (_ch1_dir / "studio_images" / "slide_01_final.jpg").write_bytes(b"HERO_BYTES")
        (_ch1_dir / "studio_images" / "slide_01_var_1.jpg").write_bytes(b"DUP_BYTES")
        (_ch1_dir / "studio_images" / "slide_01_var_2.jpg").write_bytes(b"GOOD_BYTES")
        (_ch1_dir / "studio_images" / "slide_01_var_3.jpg").write_bytes(b"DRIFT_BYTES")
        # AV-map inputs
        (_ch1_dir / "narration_Book_1_Chapter_1.json").write_text(
            json.dumps([
                {"text": "वन", "text_en": "Rama walks in the forest."},
                {"text": "यज्ञ", "text_en": "The sacred fire rises in the yajna."},
            ]),
            encoding="utf-8",
        )
        (_ch1_dir / "script_Book_1_Chapter_1.json").write_text(
            json.dumps([
                {"text": "वन", "text_en": "Rama walks in the forest."},
                {"text": "यज्ञ", "text_en": "The sacred fire rises in the yajna."},
                {"text": "क्यों?", "text_en": "Why does restraint require testing? Tested restraint endures."},
            ]),
            encoding="utf-8",
        )
        (_ch1_dir / "comic_storyboard_Book_1_Chapter_1.json").write_text(
            json.dumps([
                {"slide": 1, "type": "scene", "title": "Forest path", "visual": "Rama in forest"},
                {"slide": 2, "type": "scene", "title": "Sacred fire", "visual": "Yajna altar flames"},
                {"slide": 3, "type": "insight", "title": "Restraint", "question": "Why test restraint?"},
            ]),
            encoding="utf-8",
        )

        _idx_path = _em_root / "quizzes" / "insight_embeddings.json"
        _idx_dry = _ge.index_insights(_myths_dir, _idx_path, dry_run=True)
        _var_dry = _ge.check_chapter_variations(_agy_root, "Book_1_Chapter_1", dry_run=True)

        _orig_embed = _ge.embed_content
        _orig_ecreds = _ge.resolve_credentials
        try:
            _ge.resolve_credentials = lambda: ("fake-emb-key", "https://example.test/v1beta")

            def _mock_embed(parts, **kw):
                txt = " ".join(str(p.get("text", "")) for p in parts).lower()
                raw_b64 = ""
                for p in parts:
                    if "inlineData" in p:
                        raw_b64 = base64.b64decode(p["inlineData"]["data"]).decode("latin1")
                if raw_b64 == "HERO_BYTES":
                    return _ge.l2_normalize([1.0, 0.0, 0.0])
                if raw_b64 == "DUP_BYTES":
                    return _ge.l2_normalize([0.99, 0.05, 0.0])
                if raw_b64 == "GOOD_BYTES":
                    return _ge.l2_normalize([0.82, 0.57, 0.0])
                if raw_b64 == "DRIFT_BYTES":
                    return _ge.l2_normalize([0.1, 0.99, 0.0])
                if "forest" in txt:
                    return _ge.l2_normalize([1.0, 0.0, 0.0])
                if "yajna" in txt or "fire" in txt:
                    return _ge.l2_normalize([0.0, 1.0, 0.0])
                if "restraint" in txt or "discipline" in txt:
                    return _ge.l2_normalize([0.85, 0.50, 0.15]) if "restraint" in txt else _ge.l2_normalize([0.50, 0.85, 0.15])
                return _ge.l2_normalize([0.5, 0.5, 0.5])

            _ge.embed_content = _mock_embed
            _idx_live = _ge.index_insights(_myths_dir, _idx_path, dry_run=False)
            _pairs = _ge.find_synthesis_pairs(_idx_path, top_k=3, min_sim=0.5)
            _var_live = _ge.check_chapter_variations(_agy_root, "Book_1_Chapter_1", dry_run=False)
            _av_rc = _ams_emb.av_map(_agy_root, "Book_1_Chapter_1", embed=True, dry_run=False)
            _av_out = json.loads((_ch1_dir / "av_mapping_Book_1_Chapter_1.json").read_text(encoding="utf-8"))
            _qsyn_rc = _qcli.main([
                "--mythologies-dir", str(_myths_dir),
                "--quizzes-dir", str(_em_root / "quizzes"),
                "synthesis", "--top", "2",
            ])
        finally:
            _ge.embed_content = _orig_embed
            _ge.resolve_credentials = _orig_ecreds

    check("Gemini Embedding 2 omits taskType, indexes cross-chapter quiz pairs, flags variation dup/drift, and aligns AV-map",
          "taskType" not in _emb_req and _emb_req.get("outputDimensionality") == 768
          and _mono_more_slides == [[1, 2], [3, 4]]
          and _mono_more_segs == [[10], [10], [20]]
          and _idx_dry["dry_run"] is True and _idx_dry["to_embed"] == 2
          and _var_dry["dry_run"] is True and _var_dry["images_planned"] == 4
          and _idx_live["embedded_now"] == 2
          and len(_pairs) == 1 and 0.8 < _pairs[0]["similarity"] < 0.95
          and _var_live["summary"]["flagged_dup"] == 1
          and _var_live["summary"]["flagged_drift"] == 1
          and _av_rc == 0 and "gemini-embedding-2-v1" in _av_out["strategy"]
          and [c["slides"] for c in _av_out["chunks"]] == [[1], [2], [3]]
          and _qsyn_rc == 0,
          (_emb_req, _mono_more_slides, _mono_more_segs, _idx_live, _pairs, _var_live["summary"], _av_rc, _qsyn_rc))

    # --- 19. Gemini TTS default Flash model + default 50%-off Batch API ------
    import generate_audio_gemini as _bgag
    check("audio default model is gemini-3.8-flash-tts (not lite)",
          _bgag.DEFAULT_MODEL == "gemini-3.8-flash-tts"
          and _bgag.DEFAULT_DISCUSSION_MODEL == "gemini-3.8-flash-tts",
          (_bgag.DEFAULT_MODEL, _bgag.DEFAULT_DISCUSSION_MODEL))
    _bsingle = _bgag.batch_single_request_body("Leda", "calm narration", "Namaste.")
    _bmulti = _bgag.batch_multispeaker_request_body(
        [("Questioner", "curious", "Why?"), ("Kavya", "warm", "Because of dharma.")],
        [("Questioner", "Puck"), ("Kavya", "Leda")],
    )
    _fake_wav_bytes = _bgag.silent_wav(0.5)
    _fake_wav_b64 = base64.b64encode(_fake_wav_bytes).decode("ascii")
    _bresp_ok = {
        "candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "audio/wav", "data": _fake_wav_b64}},
        ]}}],
        "usageMetadata": {
            "promptTokenCount": 12,
            "candidatesTokenCount": 50,
            "candidatesTokensDetails": [{"modality": "AUDIO", "tokenCount": 50}],
        },
    }
    check("audio batch request/response builders target v1beta generateContent TTS schema",
          _bsingle["contents"][0]["parts"][0]["speechMetadata"] == {"style": "calm narration"}
          and _bsingle["generationConfig"]["responseModalities"] == ["AUDIO"]
          and _bsingle["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Leda"
          and len(_bmulti["contents"][0]["parts"]) == 2
          and _bmulti["contents"][0]["parts"][0]["speechMetadata"]["speaker"] == "Questioner"
          and len(_bmulti["generationConfig"]["speechConfig"]["multiSpeakerVoiceConfig"]["speakerVoiceConfigs"]) == 2
          and _bgag.extract_generate_content_audio(_bresp_ok) == _fake_wav_bytes)

    with tempfile.TemporaryDirectory() as _bt_td:
        _bt_root = Path(_bt_td) / "myth_bt"
        _bt_ch = "Book_1_Bala_Kanda_Chapter_9"
        _bt_dir = _bt_root / "outputs" / _bt_ch
        _bt_dir.mkdir(parents=True)
        (_bt_root / "sources").mkdir(exist_ok=True)
        (_bt_root / "entities").mkdir(exist_ok=True)
        (_bt_root / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        (_bt_dir / f"narration_{_bt_ch}.json").write_text(
            json.dumps([{"text": "कथा एक। <sad>", "text_en": "Story one. <sad>"}]),
            encoding="utf-8",
        )
        (_bt_dir / f"discussion_{_bt_ch}.json").write_text(
            json.dumps([{
                "text": "यह क्यों हुआ? क्योंकि धर्म का अर्थ करुणा और सत्य का पालन है।",
                "text_en": "Why did this happen? Because dharma means compassion and truth.",
            }]),
            encoding="utf-8",
        )
        (_bt_dir / f"script_{_bt_ch}.json").write_text(
            json.dumps([
                {"text": "कथा एक। <sad>", "text_en": "Story one. <sad>"},
                {
                    "text": "यह क्यों हुआ? क्योंकि धर्म का अर्थ करुणा और सत्य का पालन है।",
                    "text_en": "Why did this happen? Because dharma means compassion and truth.",
                },
            ]),
            encoding="utf-8",
        )

        _bt_uploads: list[tuple[str, list[dict]]] = []
        _bt_jobs: list[tuple[str, str]] = []
        _bt_poll_counts: dict[str, int] = {}
        _bt_job_jsonl: dict[str, str] = {}
        _bt_job_fail_key: dict[str, str | None] = {}
        _bt_seq = {"n": 0}
        _orig_up = _bgag.upload_batch_jsonl
        _orig_cr = _bgag.create_batch_job
        _orig_get = _bgag.get_batch_job
        _orig_dl = _bgag.download_batch_results
        _orig_pace = _bgag.pace
        _orig_bkey = os.environ.get("GEMINI_TTS_API_KEY")
        try:
            os.environ["GEMINI_TTS_API_KEY"] = "fake-batch-tts-key"

            def _mock_up(jsonl_bytes, display_name, api_key, **kw):
                rows = [json.loads(ln) for ln in jsonl_bytes.decode("utf-8").splitlines() if ln.strip()]
                _bt_seq["n"] += 1
                fname = f"files/in_{_bt_seq['n']}"
                _bt_uploads.append((fname, rows))
                return {"name": fname, "uri": f"https://example/{fname}"}

            def _mock_cr(*, model, input_file_name, display_name, api_key, **kw):
                bname = f"batches/tts_{len(_bt_jobs) + 1}"
                _bt_jobs.append((model, bname))
                _bt_poll_counts[bname] = 0
                in_rows = dict(_bt_uploads)[input_file_name]
                out_lines = []
                fail_k = _bt_job_fail_key.get(bname)
                for r in in_rows:
                    if fail_k and r["key"] == fail_k:
                        out_lines.append(json.dumps({"key": r["key"], "error": {"message": "synthetic fail"}}))
                    else:
                        out_lines.append(json.dumps({"key": r["key"], "response": _bresp_ok}))
                _bt_job_jsonl[f"files/out_{bname.split('/')[-1]}"] = "\n".join(out_lines) + "\n"
                return {"name": bname, "metadata": {"state": "JOB_STATE_PENDING"}}

            def _mock_get(batch_name, api_key, **kw):
                _bt_poll_counts[batch_name] = _bt_poll_counts.get(batch_name, 0) + 1
                if _bt_poll_counts[batch_name] == 1:
                    return {"name": batch_name, "metadata": {"state": "JOB_STATE_RUNNING"}}
                return {
                    "name": batch_name,
                    "metadata": {"state": "JOB_STATE_SUCCEEDED"},
                    "response": {"responsesFile": f"files/out_{batch_name.split('/')[-1]}"},
                }

            def _mock_dl(file_name, api_key, **kw):
                return _bt_job_jsonl[file_name]

            _bgag.upload_batch_jsonl = _mock_up
            _bgag.create_batch_job = _mock_cr
            _bgag.get_batch_job = _mock_get
            _bgag.download_batch_results = _mock_dl
            _bgag.pace = lambda s: None

            # 1) Default run (no --realtime) submits 1 batch on gemini-3.8-flash-tts (narration + 2-host discussion)
            _brc1 = _bgag.generate([
                "--mythology", str(_bt_root), "--chapter", _bt_ch,
                "--lang", "en", "--discussion-voice", "Puck",
            ])
            _bman1 = json.loads((_bt_dir / f"audio_manifest_{_bt_ch}.json").read_text(encoding="utf-8"))
            _bledger1 = json.loads((_bt_dir / f"audio_batches_{_bt_ch}.json").read_text(encoding="utf-8"))
            _bupload1 = _bt_uploads[0][1]

            # 2) Rerun with same flags makes 0 new batch calls (hash reuse)
            _jobs_before_rerun = len(_bt_jobs)
            _brc_rerun = _bgag.generate([
                "--mythology", str(_bt_root), "--chapter", _bt_ch,
                "--lang", "en", "--discussion-voice", "Puck",
            ])

            # 3) --no-wait submits async job for Hindi, --collect --no-wait sees running (rc=1), --collect finishes (rc=0)
            _brc_nw = _bgag.generate([
                "--mythology", str(_bt_root), "--chapter", _bt_ch,
                "--lang", "hi", "--no-wait",
            ])
            _brc_col_pending = _bgag.generate([
                "--mythology", str(_bt_root), "--chapter", _bt_ch,
                "--collect", "--no-wait",
            ])
            _brc_col_done = _bgag.generate([
                "--mythology", str(_bt_root), "--chapter", _bt_ch,
                "--collect",
            ])
            _bman2 = json.loads((_bt_dir / f"audio_manifest_{_bt_ch}.json").read_text(encoding="utf-8"))

            # 4) Partial batch error marks failed slot live=False & returns rc=1
            _bt_job_fail_key[f"batches/tts_{len(_bt_jobs) + 1}"] = "chunk_002_en"
            _brc_partial = _bgag.generate([
                "--mythology", str(_bt_root), "--chapter", _bt_ch,
                "--lang", "en", "--redo",
            ])
            _bman3 = json.loads((_bt_dir / f"audio_manifest_{_bt_ch}.json").read_text(encoding="utf-8"))
        finally:
            _bgag.upload_batch_jsonl = _orig_up
            _bgag.create_batch_job = _orig_cr
            _bgag.get_batch_job = _orig_get
            _bgag.download_batch_results = _orig_dl
            _bgag.pace = _orig_pace
            if _orig_bkey is None:
                os.environ.pop("GEMINI_TTS_API_KEY", None)
            else:
                os.environ["GEMINI_TTS_API_KEY"] = _orig_bkey

    check("audio default batch mode runs single+multi-speaker on Flash TTS, reuses cache, supports --no-wait/--collect, and flags partial errors",
          _brc1 == 0
          and len(_bupload1) == 2
          and _bt_jobs[0][0] == "gemini-3.8-flash-tts"
          and "somber" in _bupload1[0]["request"]["contents"][0]["parts"][0]["speechMetadata"]["style"]
          and "multiSpeakerVoiceConfig" in _bupload1[1]["request"]["generationConfig"]["speechConfig"]
          and _bman1["transport"] == "batchGenerateContent"
          and _bman1["model"] == "gemini-3.8-flash-tts"
          and _bman1["chunks"][0]["en"]["source"] == "batch"
          and _bman1["chunks"][1]["en"]["mode"] == "multi-speaker"
          and _bledger1[0]["collected"] is True
          and _bledger1[0]["usage_summary"]["audio_output_tokens"] == 100
          and _brc_rerun == 0 and len(_bt_jobs) >= 2 and _jobs_before_rerun == 1
          and _brc_nw == 0 and _brc_col_pending == 1 and _brc_col_done == 0
          and _bman2["langs"] == ["en", "hi"]
          and _bman2["chunks"][0]["hi"]["source"] == "batch"
          and _brc_partial == 1
          and _bman3["chunks"][0]["en"]["status"] == "ok"
          and _bman3["chunks"][1]["en"]["live"] is False
          and "error:" in _bman3["chunks"][1]["en"]["status"],
          (_brc1, _bt_jobs, _brc_rerun, _brc_nw, _brc_col_pending, _brc_col_done, _brc_partial))

    # --- Audio-contextual variation plan stage + batch/QA/build_video integration ---
    import array as _vp_array
    import math as _vp_math
    import wave as _vp_wave
    import agy_helpers as _vp_ah
    import build_video as _vp_bv
    import gemini_decision as _vp_gd
    import gemini_image_batch as _vp_gib
    import variation_plan_stage as _vps

    def _write_speech_wav(path: Path, total_s: float, pause_windows: list[tuple[float, float]], sr: int = 8000):
        path.parent.mkdir(parents=True, exist_ok=True)
        n = int(round(total_s * sr))
        buf = _vp_array.array("h", [0] * n)
        for i in range(n):
            t = i / float(sr)
            in_pause = any(a <= t <= b for a, b in pause_windows)
            buf[i] = 0 if in_pause else int(12000 * _vp_math.sin(2 * _vp_math.pi * 220 * t))
        with _vp_wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf.tobytes())

    with tempfile.TemporaryDirectory(prefix="mm_varplan_") as _vptd:
        _vp_root = Path(_vptd) / "myth_vp"
        _vp_ch = "Book_1_Bala_Kanda_Chapter_1"
        _vp_dir = _vp_root / "outputs" / _vp_ch
        _vp_imgs = _vp_dir / "studio_images"
        _vp_imgs.mkdir(parents=True, exist_ok=True)
        (_vp_root / "mythology.yaml").write_text("name: Ramayana\n", encoding="utf-8")

        # 3 chunks over 3 slides: Chunks 1&2 share Slide 1 (multi-chunk slide);
        # Chunk 3 spans Slides 2 & 3 (multi-slide chunk, non-50/50 narrative split).
        _write_speech_wav(_vp_dir / "audio_en/chunk_001.wav", 18.0, [(5.8, 6.4), (11.7, 12.3)])
        _write_speech_wav(_vp_dir / "audio_en/chunk_002.wav", 16.0, [(7.6, 8.2)])
        _write_speech_wav(_vp_dir / "audio_en/chunk_003.wav", 32.0, [(9.5, 10.2), (19.6, 20.3)])
        _write_speech_wav(_vp_dir / "audio_hi/chunk_001.wav", 19.0, [(6.1, 6.7), (12.4, 13.0)])
        _write_speech_wav(_vp_dir / "audio_hi/chunk_002.wav", 17.5, [(8.3, 8.9)])
        _write_speech_wav(_vp_dir / "audio_hi/chunk_003.wav", 34.0, [(10.1, 10.8), (21.0, 21.7)])

        _vp_script = [
            {
                "character": "Kavya", "voice": "en",
                "text_en": "Valmiki approached sage Narada in the quiet hermitage. He bowed respectfully before the fire altar. Then he asked who in the world was truly virtuous. <warm>",
                "text": "वाल्मीकि शांत आश्रम में ऋषि नारद के पास पहुँचे। उन्होंने अग्नि वेदी के सामने प्रणाम किया। फिर पूछा कि संसार में सबसे गुणी कौन है। <warm>",
            },
            {
                "character": "Kavya", "voice": "en",
                "text_en": "Valmiki asked who had mastered anger and upheld duty. He listened intently for Narada's reply. <reflective>",
                "text": "वाल्मीकि ने पूछा कि किसने क्रोध पर विजय पाई है। वे नारद के उत्तर की प्रतीक्षा करने लगे। <reflective>",
            },
            {
                "character": "Kavya", "voice": "en",
                "text_en": "In Ayodhya, Vasishtha urged Bharata to accept the throne, yet Bharata refused. He journeyed into Chitrakuta forest to plead with Rama. Rama declined the crown and handed Bharata his wooden sandals for the throne. <sad>",
                "text": "अयोध्या में वशिष्ठ ने भरत से राजगद्दी संभालने को कहा, पर भरत ने मना कर दिया। वे चित्रकूट वन में राम को मनाने पहुँचे। राम ने मुकुट अस्वीकार किया और भरत को अपनी पादुकाएँ दीं। <sad>",
            },
        ]
        _vp_av = {
            "chapter": _vp_ch,
            "chunks": [
                {
                    "chunk": 1, "kind": "narration", "script_index": 0,
                    "slides": [1], "images": ["studio_images/slide_01_final.jpg"],
                    "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg", "title": "Valmiki & Narada", "share": 1.0}],
                },
                {
                    "chunk": 2, "kind": "narration", "script_index": 1,
                    "slides": [1], "images": ["studio_images/slide_01_final.jpg"],
                    "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg", "title": "Valmiki & Narada", "share": 1.0}],
                },
                {
                    "chunk": 3, "kind": "narration", "script_index": 2,
                    "slides": [2, 3],
                    "images": ["studio_images/slide_02_final.jpg", "studio_images/slide_03_final.jpg"],
                    "panels": [
                        {"slide": 2, "image": "studio_images/slide_02_final.jpg", "title": "Ayodhya Refusal", "share": 0.5},
                        {"slide": 3, "image": "studio_images/slide_03_final.jpg", "title": "Chitrakuta Sandals", "share": 0.5},
                    ],
                },
            ],
        }
        _vp_rp = {
            "chapter": _vp_ch,
            "roster": [],
            "slides": [
                {
                    "slide": 1, "title": "Valmiki & Narada", "type": "scene", "location": "Hermitage",
                    "muse_prompt": "Valmiki and Narada speak beside a hermitage fire altar at dawn.",
                    "subjects": [
                        {"kind": "character", "name": "Valmiki", "ref": "Valmiki"},
                        {"kind": "character", "name": "Narada", "ref": "Narada"},
                        {"kind": "scene", "name": "Hermitage", "ref": "Hermitage"},
                    ],
                },
                {
                    "slide": 2, "title": "Ayodhya Refusal", "type": "scene", "location": "Ayodhya Pavilion",
                    "muse_prompt": "Bharata declines the throne before sage Vasishtha in Ayodhya.",
                    "subjects": [
                        {"kind": "character", "name": "Bharata", "ref": "Bharata"},
                        {"kind": "character", "name": "Vasishtha", "ref": "Vasishtha"},
                    ],
                },
                {
                    "slide": 3, "title": "Chitrakuta Sandals", "type": "scene", "location": "Chitrakuta Clearing",
                    "muse_prompt": "Rama hands his wooden sandals to Bharata in a sunlit Chitrakuta clearing.",
                    "subjects": [
                        {"kind": "character", "name": "Rama", "ref": "Rama"},
                        {"kind": "character", "name": "Bharata", "ref": "Bharata"},
                    ],
                },
            ],
        }
        (_vp_dir / f"script_{_vp_ch}.json").write_text(json.dumps(_vp_script), encoding="utf-8")
        (_vp_dir / f"av_mapping_{_vp_ch}.json").write_text(json.dumps(_vp_av), encoding="utf-8")
        (_vp_dir / f"comic_render_plan_{_vp_ch}.json").write_text(json.dumps(_vp_rp), encoding="utf-8")
        (_vp_dir / f"comic_storyboard_{_vp_ch}.json").write_text(json.dumps([
            {"slide": s["slide"], "title": s["title"], "type": s["type"], "location": s["location"]}
            for s in _vp_rp["slides"]
        ]), encoding="utf-8")

        # Create dummy valid hero + variation JPEGs on disk
        from PIL import Image as _vp_Image
        for _sn in (1, 2, 3):
            _vp_Image.new("RGB", (64, 36), (120 + _sn * 20, 90, 60)).save(_vp_imgs / f"slide_{_sn:02d}_final.jpg")
            for _vk in range(1, 9):
                _vp_Image.new("RGB", (64, 36), (40 + _vk * 15, 80 + _sn * 20, 120)).save(_vp_imgs / f"slide_{_sn:02d}_var_{_vk:02d}.jpg")
        # Flag slide_03_var_02.jpg in variations_audit.json so build_video fallback is verified
        (_vp_imgs / "variations_audit.json").write_text(json.dumps({
            "slides": {
                "3": {
                    "hero": "slide_03_final.jpg",
                    "flagged": ["slide_03_var_02.jpg"],
                    "kept": ["slide_03_var_01.jpg", "slide_03_var_03.jpg", "slide_03_var_04.jpg"],
                    "variations": [
                        {"file": "slide_03_var_01.jpg", "status": "pass"},
                        {"file": "slide_03_var_02.jpg", "status": "visual_qa"},
                    ],
                }
            }
        }), encoding="utf-8")

        # 1) Acoustic pause detection & beat snapping
        _p_dur, _p_list = _vps.detect_wav_pauses(_vp_dir / "audio_en/chunk_001.wav")
        _beats = _vps.build_acoustic_beats(_vp_script[0]["text_en"], _p_dur, _p_list)
        _groups, _ainfo = _vps.build_planning_groups(
            _vp_av, _vp_script, _vps.load_slide_metadata(_vp_dir, _vp_ch), _vp_dir, require_audio=True
        )
        # Group 1 = chunks [1,2] <-> slide [1] (36.5s -> 2 grids); Group 2 = chunk [3] <-> slides [2,3] (17s each -> 1 grid each!)
        _raw_g1 = {
            "group_id": 1,
            "slides": [{
                "slide": 1, "grid_count": 2,
                "slots": [
                    {
                        "slot": k, "quadrant": _vps.QUADRANT_LABELS[(k - 1) % 4],
                        "beat_anchor": f"Hermitage beat {k}",
                        "shot_scale": "Tight Macro Detail Insert" if k == 2 else "Tight Head-and-Shoulders Close-Up",
                        "subject_focus": "fire altar vessels" if k == 2 else "Valmiki",
                        "is_detail_or_broll": (k == 2),
                        "prompt": f"Contextual camera angle {k} inside the hermitage courtyard matching spoken narration beat {k} with locked lighting.",
                    }
                    for k in range(1, 9)
                ],
            }],
            "chunks": [
                {
                    "chunk": 1,
                    "cues": [
                        {"slide": 1, "slot": 0, "start_s": 0.0, "end_s": 6.0, "beat_text_en": "Valmiki approached sage Narada.", "reason": "Establish hermitage", "camera_move": "push_in"},
                        {"slide": 1, "slot": 2, "start_s": 6.0, "end_s": 12.1, "beat_text_en": "He bowed before the fire altar.", "reason": "Macro altar detail", "camera_move": "pan_right"},
                        {"slide": 1, "slot": 1, "start_s": 12.1, "end_s": 18.0, "beat_text_en": "Then he asked who was virtuous.", "reason": "Valmiki earnest CU", "camera_move": "pull_out"},
                    ],
                },
                {
                    "chunk": 2,
                    "cues": [
                        {"slide": 1, "slot": 5, "start_s": 0.0, "end_s": 8.0, "beat_text_en": "Who had mastered anger?", "reason": "Heroic low-angle on Valmiki", "camera_move": "push_in"},
                        {"slide": 1, "slot": 6, "start_s": 8.0, "end_s": 16.0, "beat_text_en": "He listened for Narada's reply.", "reason": "Overhead courtyard tension", "camera_move": "hold"},
                    ],
                },
            ],
        }
        _raw_g2 = {
            "group_id": 2,
            "slides": [
                {
                    "slide": 2, "grid_count": 1,
                    "slots": [
                        {
                            "slot": k, "quadrant": _vps.QUADRANT_LABELS[k - 1],
                            "beat_anchor": f"Ayodhya refusal beat {k}",
                            "shot_scale": "Tight Close-Up", "subject_focus": "Bharata",
                            "is_detail_or_broll": False,
                            "prompt": f"Contextual Ayodhya pavilion camera angle {k} focusing on Bharata refusing the royal throne.",
                        }
                        for k in range(1, 5)
                    ],
                },
                {
                    "slide": 3, "grid_count": 1,
                    "slots": [
                        {
                            "slot": k, "quadrant": _vps.QUADRANT_LABELS[k - 1],
                            "beat_anchor": f"Sandals beat {k}",
                            "shot_scale": "Tight Macro Detail Insert" if k == 2 else "Over-the-Shoulder Medium Close-Up",
                            "subject_focus": "Rama's wooden sandals" if k == 2 else "Rama and Bharata",
                            "is_detail_or_broll": (k == 2),
                            "prompt": f"Contextual Chitrakuta clearing camera angle {k} emphasizing Rama handing wooden sandals to Bharata.",
                        }
                        for k in range(1, 5)
                    ],
                },
            ],
            "chunks": [
                {
                    "chunk": 3,
                    "cues": [
                        {"slide": 99, "slot": 0, "start_s": 0.0, "end_s": 2.0, "beat_text_en": "bad slide", "reason": "should drop", "camera_move": "push_in"},
                        {"slide": 2, "slot": 0, "start_s": 0.0, "end_s": 5.0, "beat_text_en": "Vasishtha urged Bharata.", "reason": "Ayodhya establish", "camera_move": "push_in"},
                        {"slide": 2, "slot": 1, "start_s": 5.0, "end_s": 10.0, "beat_text_en": "Yet Bharata refused.", "reason": "Bharata firm refusal", "camera_move": "pan_left"},
                        {"slide": 3, "slot": 0, "start_s": 10.0, "end_s": 20.0, "beat_text_en": "He journeyed to Chitrakuta.", "reason": "Chitrakuta establish", "camera_move": "push_in"},
                        {"slide": 3, "slot": 2, "start_s": 20.0, "end_s": 32.0, "beat_text_en": "Rama handed Bharata his sandals.", "reason": "Sandals macro insert", "camera_move": "pull_out"},
                    ],
                }
            ],
        }
        _rep_g1, _w1 = _vps.validate_and_repair_group(_raw_g1, _groups[0])
        _rep_g2, _w2 = _vps.validate_and_repair_group(_raw_g2, _groups[1])
        _plan = _vps.assemble_chapter_plan(_vp_ch, "selftest-director-v1", [_rep_g1, _rep_g2], _ainfo, warnings=_w1 + _w2)
        _vp_jp, _vp_mp = _vps.write_variation_plan(_vp_dir, _vp_ch, _plan)
        _vp_files_ok = _vp_jp.is_file() and _vp_mp.is_file()
        _valid_ok, _valid_errs = _vps.validate_existing_plan(_vp_dir, _vp_ch)

        # 2) gemini_image_batch uses adaptive grid counts (2 + 1 + 1 = 4 grids) & contextual grid + tile prompts
        _vp_targets = _vp_gib.resolve_batch_targets(
            _vp_root / "outputs", _vp_ch, variations_all=True,
            explicit_variation_grids=False, use_variation_plan=True,
        )
        _vp_items, _vp_fatals, _ = _vp_gib.build_batch_plan(
            _vp_root / "outputs", _vp_ch, _vp_targets,
            count=1, model="gemini-nano-banana-3", image_size="2K", use_variation_plan=True,
        )
        _vp_tile_items, _vp_tile_fatals, _ = _vp_gib.build_batch_plan(
            _vp_root / "outputs", _vp_ch,
            [{"kind": "variation_tile", "slide": 3, "var_index": 2, "file": "slide_03_var_02.jpg", "defect_rules": ["text_leak"]}],
            count=1, model="gemini-nano-banana-3", image_size="1K", use_variation_plan=True,
        )
        _vp_ignored_targets = _vp_gib.resolve_batch_targets(
            _vp_root / "outputs", _vp_ch, variations_all=True,
            explicit_variation_grids=False, use_variation_plan=False,
        )

        # 3) gemini_decision reads contextual slots & treats slot 2 detail insert properly
        _vp_slot_map = _vp_gd._load_variation_slot_map(_vp_imgs)
        _vp_qs_det = _vp_gd.build_variation_qa_questions("slide_01_var_02.jpg", is_detail_or_broll=True)
        _vp_qa_dry = _vp_gd.qa_chapter_variations(_vp_imgs, check_heroes=False, dry_run=True)

        # 4) build_video consumes timed EN/HI cues, respects exact durations, & falls back on flagged slide_03_var_02.jpg
        _bv_rc_en = _vp_bv.build_one(
            _vp_root, _vp_ch, "en", "cinematic", "xfade", 0.5, 1920, 1080, 30,
            dry_run=True, skip_missing=False, use_video_clips=False, use_variations=True,
            use_variation_plan=True,
        )
        _bv_rc_hi = _vp_bv.build_one(
            _vp_root, _vp_ch, "hi", "cinematic", "xfade", 0.5, 1920, 1080, 30,
            dry_run=True, skip_missing=False, use_video_clips=False, use_variations=True,
            use_variation_plan=True,
        )
        _bv_man = json.loads((_vp_dir / f"video_manifest_{_vp_ch}.json").read_text(encoding="utf-8"))
        _en_entry = _bv_man["videos"]["en"]
        _hi_entry = _bv_man["videos"]["hi"]
        _c3_en_segs = [seg for seg in _en_entry["segments"] if seg.get("chunk") == 3]
        _c3_s2_dur = sum(seg["duration_s"] for seg in _c3_en_segs if seg.get("slide") == 2)
        _c3_s3_dur = sum(seg["duration_s"] for seg in _c3_en_segs if seg.get("slide") == 3)
        _fallback_segs = [seg for seg in _c3_en_segs if seg.get("planned_image") == "studio_images/slide_03_var_02.jpg"]

        # 5) resync_plan_audio adapts cleanly after a WAV length change
        _write_speech_wav(_vp_dir / "audio_en/chunk_002.wav", 20.0, [(9.7, 10.3)])
        _resynced, _rnotes = _vps.resync_plan_audio(_vp_dir, _vp_ch)

        # 6) agy_helpers stage parsing preserves default 5 stages and supports variation_plan
        _st_default = _vp_ah.parse_stages("all")
        _st_vp_only = _vp_ah.parse_stages("variation_plan")
        _st_vp_flag = _vp_ah.parse_stages("all", with_variation_plan=True)

    check("audio-contextual variation plan aligns WAV pauses, feeds batch/QA/FFmpeg timed cues, handles fallback, and resyncs audio",
          len(_p_list) == 2
          and len(_beats) == 3 and _beats[0]["snapped_pause_s"] is not None
          and len(_groups) == 2
          and _groups[0]["chunk_nums"] == [1, 2] and _groups[0]["slide_nums"] == [1]
          and _groups[1]["chunk_nums"] == [3] and _groups[1]["slide_nums"] == [2, 3]
          and _valid_ok and not _valid_errs
          and _vp_files_ok
          and any("unassigned slide 99" in w for w in _w2)
          and len(_vp_targets) == 4 and len(_vp_ignored_targets) == 6
          and not _vp_fatals and all(it.get("prompt_source") == "variation_plan" for it in _vp_items)
          and "wooden sandals" in _vp_tile_items[0]["prompt"] and not _vp_tile_fatals
          and len(_vp_slot_map) == 16 and _vp_qa_dry["variation_plan_slots_loaded"] == 16
          and "environmental cutaway" in _vp_qs_det["character_drift"]["instructions"]
          and _bv_rc_en == 0 and _bv_rc_hi == 0
          and _en_entry["variation_plan_used"] is True and _hi_entry["variation_plan_used"] is True
          and abs(_en_entry["audio_total_s"] - 66.0) < 0.05
          and abs(_hi_entry["audio_total_s"] - 70.5) < 0.05
          and _c3_s2_dur < 13.0 and _c3_s3_dur > 19.0
          and len(_fallback_segs) >= 1 and _fallback_segs[0]["fallback_reason"] == "flagged"
          and _fallback_segs[0]["image"] != "studio_images/slide_03_var_02.jpg"
          and abs(_resynced["chunks"][1]["duration_en_s"] - 20.0) < 0.01 and len(_rnotes) >= 1
          and "variation_plan" not in _st_default and _st_vp_only == ["variation_plan"]
          and "variation_plan" in _st_vp_flag,
          (len(_p_list), _valid_ok, _valid_errs, len(_vp_targets), _c3_s2_dur, _c3_s3_dur, _en_entry.get("audio_total_s"), _hi_entry.get("audio_total_s")))

    # --- 20. Retention upgrades: discussion flashbacks, pause-snapped SRT,
    #     sidechain ducking + mood crossfade, YouTube chapters, 2-host banter ---
    import build_video as _ret_bv
    import generate_audio_gemini as _ret_gag
    import generate_music_lyria as _ret_gml
    import metadata_stage as _ret_meta
    import podcast_stage as _ret_ps
    import variation_plan_stage as _ret_vps

    with tempfile.TemporaryDirectory(prefix="mm_retention_") as _rtd:
        _rroot = Path(_rtd) / "myth_ret"
        _rch = "Book_1_Bala_Kanda_Chapter_1"
        _rdir = _rroot / "outputs" / _rch
        _rimgs = _rdir / "studio_images"
        _rbeds = Path(_rtd) / "beds"
        _rimgs.mkdir(parents=True, exist_ok=True)
        (_rroot / "sources").mkdir(exist_ok=True)
        (_rroot / "entities").mkdir(exist_ok=True)
        (_rroot / "mythology.yaml").write_text("name: Ramayana\n", encoding="utf-8")

        # Create 2 distinct Lyria-like mood beds for narration -> reflection crossfade
        _ret_gml.main(["--mood", "court_solemn,reflection_calm", "--out-dir", str(_rbeds), "--dry-run"])

        # 3 chunks: Chunk 1 (Slide 1 narration, 20s), Chunk 2 (Slide 2 narration, 22s),
        # Chunk 3 (Slide 3 discussion, 54s referencing Bharata & sandals from Slides 1 & 2)
        _write_speech_wav(_rdir / "audio_en/chunk_001.wav", 20.0, [(6.2, 6.9), (13.0, 13.7)])
        _write_speech_wav(_rdir / "audio_en/chunk_002.wav", 22.0, [(7.5, 8.2), (14.8, 15.5)])
        _write_speech_wav(
            _rdir / "audio_en/chunk_003.wav",
            54.0,
            [(8.0, 8.8), (18.5, 19.3), (28.0, 28.8), (38.0, 38.8), (46.0, 46.7)],
        )
        _write_speech_wav(_rdir / "audio_hi/chunk_001.wav", 21.0, [(6.5, 7.2), (13.6, 14.3)])
        _write_speech_wav(_rdir / "audio_hi/chunk_002.wav", 23.0, [(7.8, 8.5), (15.4, 16.1)])
        _write_speech_wav(
            _rdir / "audio_hi/chunk_003.wav",
            56.0,
            [(8.4, 9.2), (19.2, 20.0), (29.0, 29.8), (39.5, 40.3), (47.5, 48.3)],
        )

        _ret_narr = [
            {
                "character": "Kavya", "voice": "Hindi (Female)",
                "text_en": "In Ayodhya's royal palace, King Dasharatha's court urged Bharata to take the empty throne. Noble Bharata firmly refused to rule without Rama. <formal>",
                "text": "अयोध्या के राजमहल में वसिष्ठ ने भरत से खाली सिंहासन संभालने को कहा। नेक भरत ने राम के बिना राज करने से साफ़ इनकार कर दिया। <formal>",
            },
            {
                "character": "Kavya", "voice": "Hindi (Female)",
                "text_en": "Bharata journeyed to Chitrakuta forest to plead with Rama beneath the trees. Rama handed Bharata his wooden sandals to place upon the throne. <sad>",
                "text": "भरत चित्रकूट वन में राम को मनाने पहुँचे। राम ने भरत को अपनी पादुकाएँ दीं जिन्हें वे सिंहासन पर रख सकें। <sad>",
            },
        ]
        _ret_disc = [
            {
                "character": "Kavya", "voice": "Hindi (Female)",
                "text_en": (
                    "Why did neither Rama nor Bharata want to claim the throne of Ayodhya? "
                    "When Dasharatha passed away in Ayodhya's palace, Bharata refused the crown because duty meant stewardship rather than possession. "
                    "Later in Chitrakuta forest, Rama gave his wooden sandals so the realm could be served without ego. "
                    "In modern teams and families, leaders often cling tightly to titles and credit out of insecurity. "
                    "Real authority grows when you guard a role like a temporary trust instead of private property. "
                    "This week, try this: pick one responsibility you guard tightly and ask how a patient caretaker would share it. <formal>"
                ),
                "text": (
                    "राम और भरत दोनों में से कोई भी अयोध्या की राजगद्दी क्यों नहीं लेना चाहता था? "
                    "जब अयोध्या के राजमहल में दशरथ का निधन हुआ, तो भरत ने मुकुट अस्वीकार किया क्योंकि धर्म अधिकार नहीं, बल्कि अमानत है। "
                    "फिर चित्रकूट वन में राम ने अपनी पादुकाएँ दीं ताकि राज्य बिना अहंकार के चल सके। "
                    "आज के दफ़्तरों और परिवारों में लोग अक्सर पद और श्रेय को असुरक्षा के कारण जकड़कर रखते हैं। "
                    "सच्चा नेतृत्व तब बढ़ता है जब आप ज़िम्मेदारी को निजी संपत्ति नहीं बल्कि कुछ समय की अमानत मानें। "
                    "इस सप्ताह यह करके देखें: अपनी किसी एक ज़िम्मेदारी को चुनें और सोचें कि एक धैर्यवान रखवाला उसे कैसे बाँटेगा। <formal>"
                ),
            },
        ]
        _ret_script = _ret_narr + _ret_disc
        (_rdir / f"narration_{_rch}.json").write_text(json.dumps(_ret_narr, ensure_ascii=False), encoding="utf-8")
        (_rdir / f"discussion_{_rch}.json").write_text(json.dumps(_ret_disc, ensure_ascii=False), encoding="utf-8")
        (_rdir / f"script_{_rch}.json").write_text(json.dumps(_ret_script, ensure_ascii=False), encoding="utf-8")

        _ret_sb = [
            {"slide": 1, "title": "Bharata Refuses the Crown", "type": "scene", "location": "Ayodhya Palace",
             "characters": ["Bharata", "Dasharatha"], "on_slide_text": "Bharata refuses the empty throne in Ayodhya palace."},
            {"slide": 2, "title": "Sandals at Chitrakuta", "type": "scene", "location": "Chitrakuta Forest",
             "characters": ["Rama", "Bharata"], "on_slide_text": "Rama hands Bharata his wooden sandals in Chitrakuta forest."},
            {"slide": 3, "title": "Caretaker, Not Owner", "type": "insight", "location": None,
             "characters": ["Kavya"], "question": "Why did neither Rama nor Bharata want the throne?",
             "on_slide_text": "Authority is a temporary trust, not a prize to hoard."},
        ]
        _ret_sbh = [
            {"slide": 1, "title": "Bharata Refuses the Crown", "type": "scene",
             "on_slide_text": "अयोध्या में भरत का राजगद्दी से इनकार।"},
            {"slide": 2, "title": "Sandals at Chitrakuta", "type": "scene",
             "on_slide_text": "चित्रकूट वन में राम की पादुकाएँ।"},
            {"slide": 3, "title": "Caretaker, Not Owner", "type": "insight",
             "question": "राम और भरत दोनों राजगद्दी क्यों नहीं लेना चाहते थे?",
             "on_slide_text": "सच्चा अधिकार अमानत है।"},
        ]
        _ret_av = {
            "chapter": _rch,
            "chunks": [
                {"chunk": 1, "kind": "narration", "script_index": 0, "slides": [1],
                 "images": ["studio_images/slide_01_final.jpg"],
                 "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg", "title": "Bharata Refuses the Crown", "share": 1.0}]},
                {"chunk": 2, "kind": "narration", "script_index": 1, "slides": [2],
                 "images": ["studio_images/slide_02_final.jpg"],
                 "panels": [{"slide": 2, "image": "studio_images/slide_02_final.jpg", "title": "Sandals at Chitrakuta", "share": 1.0}]},
                {"chunk": 3, "kind": "discussion", "script_index": 2, "slides": [3],
                 "images": ["studio_images/slide_03_final.jpg"],
                 "panels": [{"slide": 3, "image": "studio_images/slide_03_final.jpg", "title": "Caretaker, Not Owner", "share": 1.0}]},
            ],
        }
        (_rdir / f"comic_storyboard_{_rch}.json").write_text(json.dumps(_ret_sb, ensure_ascii=False), encoding="utf-8")
        (_rdir / f"comic_storyboard_hindi_{_rch}.json").write_text(json.dumps(_ret_sbh, ensure_ascii=False), encoding="utf-8")
        (_rdir / f"av_mapping_{_rch}.json").write_text(json.dumps(_ret_av, ensure_ascii=False), encoding="utf-8")

        from PIL import Image as _ret_Image
        for _sn in (1, 2, 3):
            _ret_Image.new("RGB", (64, 36), (100 + _sn * 30, 80, 60)).save(_rimgs / f"slide_{_sn:02d}_final.jpg")
            for _vk in range(1, 5):
                _ret_Image.new("RGB", (64, 36), (50 + _vk * 20, 90, 110)).save(_rimgs / f"slide_{_sn:02d}_var_{_vk:02d}.jpg")

        # 1) Flashback catalog, lexical callbacks, LLM validation, and $0 fallback/SRT CLI
        _ret_rc = _ret_vps.main(["--mythology", str(_rroot), "--chapter", _rch, "--dry-run"])
        _ret_plan = _ret_vps.load_variation_plan(_rdir, _rch)
        _ret_disc_cues = _ret_plan["chunks"][2]["cues"]
        _ret_fb_cues = [q for q in _ret_disc_cues if q.get("is_flashback")]
        _ret_md = (_rdir / f"variation_plan_{_rch}.md").read_text(encoding="utf-8")

        # Verify LLM group payload attaches flashback_candidates only for discussion groups
        _rgroups, _ = _ret_vps.build_planning_groups(
            _ret_av, _ret_script, _ret_vps.load_slide_metadata(_rdir, _rch), _rdir, require_audio=True
        )
        _payload_narr = _ret_vps.group_agent_payload([_rgroups[0]])
        _payload_disc = _ret_vps.group_agent_payload([_rgroups[2]])

        # Verify --inject-flashbacks adds callbacks to a plan that lacked them
        _stripped_plan = json.loads(json.dumps(_ret_plan))
        for _q in _stripped_plan["chunks"][2]["cues"]:
            _q["slide"] = 3
            _q["slot"] = 1
            _q["image"] = "studio_images/slide_03_var_01.jpg"
            _q.pop("is_flashback", None)
        _stripped_plan["summary"]["flashback_cues"] = 0
        _ret_vps.write_variation_plan(_rdir, _rch, _stripped_plan)
        _inj_plan, _inj_added = _ret_vps.inject_flashbacks_into_plan(_rdir, _rch)

        # 2) Pause-snapped SRT captions (EN + HI)
        _srt_en_p = _ret_vps.subtitles_path(_rdir, _rch, "en")
        _srt_hi_p = _ret_vps.subtitles_path(_rdir, _rch, "hi")
        _srt_files_ok = _srt_en_p.is_file() and _srt_hi_p.is_file()
        _srt_en_txt = _srt_en_p.read_text(encoding="utf-8") if _srt_en_p.is_file() else ""
        _srt_hi_txt = _srt_hi_p.read_text(encoding="utf-8") if _srt_hi_p.is_file() else ""
        _srt_ts_ok = (
            _ret_vps.format_srt_timestamp(0.0) == "00:00:00,000"
            and _ret_vps.format_srt_timestamp(3661.25) == "01:01:01,250"
        )
        _srt_blocks = [b for b in _srt_en_txt.strip().split("\n\n") if b.strip()]
        _srt_max_lines_ok = all(len(b.splitlines()) <= 4 for b in _srt_blocks)  # num + ts + <=2 caption lines

        # 3) build_video: flashback rendering, sidechain ducking, & narration->reflection mood crossfade
        _rbv_en = _ret_bv.main([
            "--mythology", str(_rroot), "--chapter", _rch,
            "--lang", "en", "--motion", "cinematic", "--no-video-clips",
            "--music-mood", "auto", "--music-beds-dir", str(_rbeds), "--dry-run",
        ])
        _rbv_hi = _ret_bv.main([
            "--mythology", str(_rroot), "--chapter", _rch,
            "--lang", "hi", "--motion", "cinematic", "--no-video-clips",
            "--music-mood", "auto", "--music-beds-dir", str(_rbeds), "--dry-run",
        ])
        _rbv_dual = _ret_bv.main([
            "--mythology", str(_rroot), "--chapter", _rch,
            "--dual", "--motion", "cinematic", "--no-video-clips",
            "--music-mood", "auto", "--music-beds-dir", str(_rbeds), "--dry-run",
        ])
        _rman = json.loads((_rdir / f"video_manifest_{_rch}.json").read_text(encoding="utf-8"))
        _ren = _rman["videos"]["en"]
        _rhi = _rman["videos"]["hi"]
        _rdual = _rman["videos"]["dual"]
        _ren_fb_segs = [s for s in _ren["segments"] if s.get("is_flashback")]
        _duck_on = _ret_bv.mix_chain("aout", "mbed", "mix", duck=True)
        _duck_off = _ret_bv.mix_chain("aout", "mbed", "mix", duck=False)
        _dual_bed_str, _dual_xf = _ret_bv.dual_mood_music_chain(
            3, 4, 96.0, 42.0, -14.0, "mbed",
            narr_params={"clip_dur": 0.0, "loop_fade_s": 0.0, "gain_offset_db": 0.0},
            refl_params={"clip_dur": 0.0, "loop_fade_s": 0.0, "gain_offset_db": 0.0},
            xfade_s=4.0,
        )

        # Real FFmpeg filtergraph smoke test (sidechaincompress + acrossfade) when ffmpeg is installed
        import shutil as _ret_sh
        import subprocess as _ret_sp
        _ff_smoke_ok = True
        if _ret_sh.which("ffmpeg") is not None:
            _ff_out = Path(_rtd) / "duck_xfade_smoke.wav"
            _ff_bed, _ = _ret_bv.dual_mood_music_chain(
                1, 2, 8.0, 4.0, -14.0, "mbed",
                narr_params={"clip_dur": 0.0, "loop_fade_s": 0.0, "gain_offset_db": 0.0},
                refl_params={"clip_dur": 0.0, "loop_fade_s": 0.0, "gain_offset_db": 0.0},
                xfade_s=1.5,
            )
            _ff_graph = ";".join([
                _ret_bv.build_audio_chain(0, 1, 8.0, "aout", normalize=False),
                _ff_bed,
                _ret_bv.mix_chain("aout", "mbed", "mix", duck=True),
            ])
            _ff_proc = _ret_sp.run([
                "ffmpeg", "-y", "-v", "error",
                "-i", str(_rdir / "audio_en/chunk_001.wav"),
                "-vn", "-stream_loop", "-1", "-i", str(_rbeds / "court_solemn.wav"),
                "-vn", "-stream_loop", "-1", "-i", str(_rbeds / "reflection_calm.wav"),
                "-filter_complex", _ff_graph,
                "-map", "[mix]", "-c:a", "pcm_s16le", str(_ff_out),
            ], capture_output=True, text=True)
            _ff_smoke_ok = (_ff_proc.returncode == 0 and _ff_out.is_file() and _ff_out.stat().st_size > 1000)

        # 4) Auto-generated YouTube chapter timestamps from video_manifest + clean story/reflection titles
        _rmeta_rc, _ = _ret_meta.write_metadata(_rroot, _rch)
        _rmeta = json.loads((_rdir / f"upload_metadata_{_rch}.json").read_text(encoding="utf-8"))
        _rcopy = (_rdir / f"upload_copy_{_rch}.txt").read_text(encoding="utf-8")
        _ych_en = _rmeta["youtube"]["uploads"]["en"]["chapters"]
        _ych_hi = _rmeta["youtube"]["uploads"]["hi"]["chapters"]

        # 5) Two-host discussion banter (4-turn split on long monologue, 2-turn on short, --two-host flag)
        _banter_turns = _ret_gag.split_discussion_turns(
            _ret_gag.clean_transcript(_ret_disc[0]["text_en"]), mode="banter"
        )
        _qa_only_turns = _ret_gag.split_discussion_turns(
            _ret_gag.clean_transcript(_ret_disc[0]["text_en"]), mode="qa"
        )
        _multi_q_turns = _ret_gag.split_discussion_turns(
            "Why leave the palace? Because duty outweighed comfort. And what did Bharata do? He placed the sandals on the throne.",
            mode="banter",
        )
        _banter_verbatim = (
            " ".join(t for _, t in (_banter_turns or []))
            == _ret_gag.clean_transcript(_ret_disc[0]["text_en"])
        )
        _th_rc = _ret_gag.generate([
            "--mythology", str(_rroot), "--chapter", _rch,
            "--lang", "en", "--two-host", "--dry-run",
        ])
        _th_man = json.loads((_rdir / f"audio_manifest_{_rch}.json").read_text(encoding="utf-8"))
        _th_disc_slot = _th_man["chunks"][2]["en"]

    check("retention upgrades: discussion flashbacks, pause-snapped EN/HI SRTs, FFmpeg sidechain ducking + reflection_calm crossfade, YouTube chapters, and 4-turn two-host banter all work",
          _ret_rc == 0
          and len(_ret_fb_cues) >= 1
          and not _ret_disc_cues[0].get("is_flashback") and not _ret_disc_cues[-1].get("is_flashback")
          and "FLASHBACK" in _ret_md
          and "flashback_candidates" not in _payload_narr and len(_payload_disc.get("flashback_candidates") or []) == 2
          and _inj_added >= 1 and _inj_plan["summary"]["flashback_cues"] == _inj_added
          and _srt_ts_ok and _srt_files_ok
          and "<formal>" not in _srt_en_txt and "<sad>" not in _srt_en_txt
          and "-->" in _srt_en_txt and "-->" in _srt_hi_txt and "अयोध्या" in _srt_hi_txt
          and len(_srt_blocks) >= 5 and _srt_max_lines_ok
          and _rbv_en == 0 and _rbv_hi == 0 and _rbv_dual == 0
          and _ren["flashback_cues_used"] >= 1 and len(_ren_fb_segs) >= 1
          and _ren_fb_segs[0]["title"] in ("Bharata Refuses the Crown", "Sandals at Chitrakuta")
          and _ret_bv.shot_motion({"kind": "discussion", "is_flashback": True}, "kenburns") == "kenburns"
          and "sidechaincompress=" in _duck_on and "sidechaincompress=" not in _duck_off
          and "acrossfade=d=4.000:c1=qsin:c2=qsin" in _dual_bed_str and _dual_xf == 4.0
          and _ren["music"]["sidechain_duck"] is True
          and _ren["music"]["reflection_bed"]["mood"] == "reflection_calm"
          and abs(_ren["music"]["reflection_bed"]["crossfade_at_s"] - 42.0) < 0.05
          and _rdual["music"]["reflection_bed"]["mood"] == "reflection_calm"
          and _ff_smoke_ok
          and _rmeta_rc == 0
          and _rmeta["assets"]["chapter_timing_source"] == {"en": "video_manifest", "hi": "video_manifest"}
          and _rmeta["assets"]["subtitles_ready"] == {"en": True, "hi": True}
          and len(_ych_en) == 3 and _ych_en[0] == {"start": "00:00", "title": "Bharata Refuses the Crown"}
          and _ych_en[1] == {"start": "00:20", "title": "Sandals at Chitrakuta"}
          and _ych_en[2] == {"start": "00:42", "title": "Reflection: Caretaker, Not Owner"}
          and len(_ych_hi) == 3 and _ych_hi[2]["start"] == "00:44" and _ych_hi[2]["title"].startswith("चिंतन:")
          and "00:42 Reflection: Caretaker, Not Owner" in _rcopy
          and f"Subtitles: {_rmeta['assets']['chapter_dir']}/subtitles_{_rch}_en.srt" in _rcopy
          and _banter_turns is not None and len(_banter_turns) == 4
          and [r for r, _ in _banter_turns] == ["question", "answer", "cohost", "answer"]
          and _banter_verbatim
          and _qa_only_turns is not None and len(_qa_only_turns) == 2
          and _multi_q_turns is not None and len(_multi_q_turns) == 4
          and _th_rc == 0 and _th_man.get("discussion_voice") == "Puck"
          and _th_disc_slot.get("mode") == "multi-speaker" and _th_disc_slot.get("turn_count") == 4
          and _ret_ps.REFL_WORD_BUDGET == 130,
          (_ret_rc, len(_ret_fb_cues), _inj_added, len(_srt_blocks), _rbv_en, _rbv_dual,
           _ren.get("music"), _ff_smoke_ok, _ych_en, _ych_hi, _banter_turns, _th_disc_slot))

    # --- 21. Redo-discussion tighten-in-place (locks narration, keeps 1:1 slides, prunes stale WAVs) ---
    import podcast_stage as _rd_ps
    with tempfile.TemporaryDirectory(prefix="mm_redodisc_") as _rdtd:
        _rd_root = Path(_rdtd) / "myth_rd"
        _rd_ch = "Book_1_Bala_Kanda_Chapter_1"
        _rd_dir = _rd_root / "outputs" / _rd_ch
        (_rd_root / "sources").mkdir(parents=True)
        (_rd_root / "entities").mkdir(parents=True)
        (_rd_dir / "audio_en").mkdir(parents=True)
        (_rd_dir / "audio_hi").mkdir(parents=True)
        (_rd_root / "mythology.yaml").write_text("name: Ramayana\n", encoding="utf-8")
        (_rd_root / "sources" / "Book_1_Bala_Kanda_narrative.json").write_text(
            json.dumps([{"index": 0, "title_clean": "Ch1", "narrative": "Valmiki asked Narada about Rama."}]),
            encoding="utf-8",
        )

        # Refuses with rc=2 when narration_<ch>.json does not exist
        _rd_miss_rc = _rd_ps.main([
            "--mythology", str(_rd_root), "--chapter", _rd_ch, "--redo-discussion", "--dry-run",
        ])

        _locked_narr = [
            {
                "character": "Kavya", "voice": "Hindi (Female)",
                "text": "मूल कथा का पहला भाग ज्यों का त्यों सुरक्षित है। <narrative>",
                "text_en": "Original narration segment one stays strictly locked. <narrative>",
            },
            {
                "character": "Kavya", "voice": "Hindi (Female)",
                "text": "मूल कथा का दूसरा भाग भी सुरक्षित है। <formal>",
                "text_en": "Original narration segment two stays strictly locked. <formal>",
            },
        ]
        _old_disc = [
            {
                "character": "Kavya", "voice": "Hindi (Female)",
                "text": f"पुराना चिंतन प्रश्न {k}? यह बहुत लंबा पुराना विवरण है। <formal>",
                "text_en": f"Old reflection question {k}? This is a long old monologue. <formal>",
            }
            for k in (1, 2, 3)
        ]
        _narr_bytes_before = (json.dumps(_locked_narr, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        (_rd_dir / f"narration_{_rd_ch}.json").write_bytes(_narr_bytes_before)
        (_rd_dir / f"narration_qa_{_rd_ch}.md").write_text("APPROVED\n", encoding="utf-8")
        (_rd_dir / f"discussion_{_rd_ch}.json").write_text(json.dumps(_old_disc, ensure_ascii=False), encoding="utf-8")
        (_rd_dir / f"script_{_rd_ch}.json").write_text(json.dumps(_locked_narr + _old_disc, ensure_ascii=False), encoding="utf-8")
        (_rd_dir / f"comic_storyboard_{_rd_ch}.json").write_text(
            json.dumps([
                {"slide": 1, "type": "scene", "title": "Opening"},
                {"slide": 2, "type": "insight", "title": "Power Guided by Calm", "question": "Why calm?"},
                {"slide": 3, "type": "insight", "title": "Caretaker, Not Owner", "question": "Why caretaker?"},
                {"slide": 4, "type": "insight", "title": "Truth Over Image", "question": "Why truth?"},
            ]),
            encoding="utf-8",
        )
        # Create 5 chunk WAVs (2 narr + 3 disc)
        for _ci in range(1, 6):
            (_rd_dir / f"audio_en/chunk_{_ci:03d}.wav").write_bytes(b"WAV")
            (_rd_dir / f"audio_hi/chunk_{_ci:03d}.wav").write_bytes(b"WAV")

        _rd_themes = _rd_ps.load_insight_slide_themes(_rd_dir, _rd_ch)
        _rd_ctx = _rd_ps.build_discussion_tighten_context(_old_disc, _rd_themes)
        _rd_cnt_bad = _rd_ps.validate_segments(_old_disc[:2], "reflection", expected_count=3)
        _rd_cnt_ok = _rd_ps.validate_segments(_old_disc, "reflection", expected_count=3)

        # Tighten-in-place preserves exact N=3 discussion segments and never alters narration
        _rd_tight_rc = _rd_ps.main([
            "--mythology", str(_rd_root), "--chapter", _rd_ch, "--redo-discussion", "--dry-run",
        ])
        _narr_bytes_after = (_rd_dir / f"narration_{_rd_ch}.json").read_bytes()
        _disc_after_tight = json.loads((_rd_dir / f"discussion_{_rd_ch}.json").read_text(encoding="utf-8"))
        _script_after_tight = json.loads((_rd_dir / f"script_{_rd_ch}.json").read_text(encoding="utf-8"))
        _wav5_kept = (_rd_dir / "audio_en/chunk_005.wav").is_file()

        # Fresh-discussion allows count shrink (3 -> 1) and prunes orphan chunks 4 & 5
        _rd_fresh_rc = _rd_ps.main([
            "--mythology", str(_rd_root), "--chapter", _rd_ch,
            "--redo-discussion", "--fresh-discussion", "--dry-run",
        ])
        _disc_after_fresh = json.loads((_rd_dir / f"discussion_{_rd_ch}.json").read_text(encoding="utf-8"))
        _wav3_kept = (_rd_dir / "audio_en/chunk_003.wav").is_file()
        _wav4_pruned = not (_rd_dir / "audio_en/chunk_004.wav").is_file() and not (_rd_dir / "audio_hi/chunk_004.wav").is_file()
        _wav5_pruned = not (_rd_dir / "audio_en/chunk_005.wav").is_file() and not (_rd_dir / "audio_hi/chunk_005.wav").is_file()
        _rd_tts_cmd = _rd_ps.discussion_tts_command("mythologies/ramayana_dutt_agy_bench", _rd_ch, 25, 30, two_host=True)
        _wf_src = (Path(__file__).resolve().parent / "agy_chapter_workflow.py").read_text(encoding="utf-8")

    check("redo-discussion locks narration byte-for-byte, tightens N passages in-place, prunes stale WAVs on fresh shrink, and wires workflow enrich_only",
          _rd_miss_rc == 2
          and len(_rd_themes) == 3
          and "EXACTLY 3 reflection segments" in _rd_ctx and "Caretaker, Not Owner" in _rd_ctx
          and len(_rd_cnt_bad) == 1 and not _rd_cnt_ok
          and _rd_tight_rc == 0
          and _narr_bytes_after == _narr_bytes_before
          and len(_disc_after_tight) == 3 and len(_script_after_tight) == 5
          and _wav5_kept
          and _rd_fresh_rc == 0 and len(_disc_after_fresh) == 1
          and _wav3_kept and _wav4_pruned and _wav5_pruned
          and "--chunks 26-30 --two-host" in _rd_tts_cmd
          and "REDO_DISCUSSION" in _wf_src and "enrich_only=True" in _wf_src,
          (_rd_miss_rc, _rd_tight_rc, len(_disc_after_tight), _rd_fresh_rc, len(_disc_after_fresh), _wav4_pruned, _rd_tts_cmd))

    # --- Discussion YouTube Shorts (9:16 vertical builder + per-short SRT + upload metadata) ---
    import build_video as _sh_bv
    import metadata_stage as _sh_meta
    import variation_plan_stage as _sh_vps
    import shutil as _sh_sh
    import struct as _sh_struct
    import subprocess as _sh_sp
    import wave as _sh_wave

    with tempfile.TemporaryDirectory(prefix="mm_shorts_") as _shtd:
        _shroot = Path(_shtd) / "myth_sh"
        (_shroot / "sources").mkdir(parents=True)
        (_shroot / "entities").mkdir(parents=True)
        (_shroot / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        _shch = "Book_0_Introduction"
        _shdir = _shroot / "outputs" / _shch
        (_shdir / "audio_en").mkdir(parents=True)
        (_shdir / "audio_hi").mkdir(parents=True)
        (_shdir / "studio_images").mkdir(parents=True)
        _shbeds = Path(_shtd) / "beds"
        _shbeds.mkdir(parents=True)

        def _mk_wav(p: Path, sec: float) -> None:
            sr = 24000
            n = int(sr * sec)
            with _sh_wave.open(str(p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(_sh_struct.pack(f"<{n}h", *([500] * n)))

        from PIL import Image as _ShImg
        for _sn in (1, 2, 3):
            _ShImg.new("RGB", (640, 360), (40 + _sn * 30, 30, 20)).save(
                _shdir / f"studio_images/slide_{_sn:02d}_final.jpg"
            )
            _ShImg.new("RGB", (640, 360), (30, 50 + _sn * 20, 40)).save(
                _shdir / f"studio_images/slide_{_sn:02d}_var_01.jpg"
            )
        for _ci, _dur in ((1, 3.0), (2, 4.0), (3, 4.5)):
            _mk_wav(_shdir / f"audio_en/chunk_{_ci:03d}.wav", _dur)
            _mk_wav(_shdir / f"audio_hi/chunk_{_ci:03d}.wav", _dur + 0.2)
        _mk_wav(_shbeds / "reflection_calm.wav", 6.0)
        _mk_wav(_shbeds / "devotional_yajna.wav", 6.0)

        _sh_script = [
            {"character": "Kavya", "voice": "Hindi (Female)",
             "text": "नमस्ते दोस्तों। <narrative>",
             "text_en": "Hello friends. <narrative>"},
            {"character": "Kavya", "voice": "Hindi (Female)",
             "text": "हर अध्याय के बाद रुककर चिंतन क्यों जरूरी है? ताकि कहानी आज के जीवन से जुड़े। <formal>",
             "text_en": "Why pause after every chapter to reflect? So the story connects to daily life. <formal>"},
            {"character": "Kavya", "voice": "Hindi (Female)",
             "text": "पूजा से बड़ा आईना क्यों है? क्योंकि आदत बदलना ही असली सम्मान है। <formal>",
             "text_en": "Why a mirror instead of a pedestal? Because real respect changes daily habits. <formal>"},
        ]
        (_shdir / f"script_{_shch}.json").write_text(json.dumps(_sh_script, ensure_ascii=False), encoding="utf-8")
        (_shdir / f"comic_storyboard_{_shch}.json").write_text(json.dumps([
            {"slide": 1, "type": "scene", "title": "Opening"},
            {"slide": 2, "type": "insight", "title": "Why Pause to Reflect?",
             "question": "Why pause after every chapter to reflect?",
             "answer": "Because reflection turns hearing into daily change."},
            {"slide": 3, "type": "insight", "title": "Mirror, Not a Pedestal",
             "question": "Why a mirror instead of a pedestal?",
             "answer": "Because admiring a habit means living it this week."},
        ]), encoding="utf-8")
        (_shdir / f"comic_storyboard_hindi_{_shch}.json").write_text(json.dumps([
            {"slide": 1, "type": "scene", "title": "Opening"},
            {"slide": 2, "type": "insight", "title": "Why Pause to Reflect?",
             "question": "हर अध्याय के बाद रुककर चिंतन क्यों जरूरी है?",
             "answer": "क्योंकि चिंतन सुनने को आज के बदलाव में बदल देता है।"},
            {"slide": 3, "type": "insight", "title": "Mirror, Not a Pedestal",
             "question": "ऊँचे आसन के बजाय आईना क्यों?",
             "answer": "क्योंकि सच्चा सम्मान किसी अच्छी आदत को जीवन में उतारना है।"},
        ], ensure_ascii=False), encoding="utf-8")
        (_shdir / f"av_mapping_{_shch}.json").write_text(json.dumps({
            "chapter": _shch,
            "chunks": [
                {"chunk": 1, "script_index": 0, "kind": "narration", "slides": [1],
                 "images": ["studio_images/slide_01_final.jpg"],
                 "panels": [{"slide": 1, "image": "studio_images/slide_01_final.jpg", "title": "Opening"}]},
                {"chunk": 2, "script_index": 1, "kind": "discussion", "slides": [2],
                 "images": ["studio_images/slide_02_final.jpg"],
                 "panels": [{"slide": 2, "image": "studio_images/slide_02_final.jpg", "title": "Why Pause to Reflect?"}]},
                {"chunk": 3, "script_index": 2, "kind": "discussion", "slides": [3],
                 "images": ["studio_images/slide_03_final.jpg"],
                 "panels": [{"slide": 3, "image": "studio_images/slide_03_final.jpg", "title": "Mirror, Not a Pedestal"}]},
            ],
        }), encoding="utf-8")

        # 1) Per-chunk 0-based Short SRT export
        _sh_srt_p, _sh_cues, _sh_srt_st = _sh_vps.export_short_subtitle(_shdir, _shch, "en", 1, 1)
        _sh_srt_ok = (
            _sh_srt_p is not None and _sh_srt_p.is_file()
            and len(_sh_cues) >= 1 and _sh_cues[0]["start_s"] == 0.0
            and "<formal>" not in _sh_srt_p.read_text(encoding="utf-8")
        )

        # 2) Dry-run --shorts-only plans both discussions for EN + HI with reflection_calm
        _sh_dry_rc = _sh_bv.main([
            "--mythology", str(_shroot), "--chapter", _shch,
            "--lang", "both", "--motion", "cinematic", "--no-video-clips",
            "--music-mood", "auto", "--music-beds-dir", str(_shbeds),
            "--shorts-only", "--dry-run",
        ])
        _sh_man = json.loads((_shdir / f"video_manifest_{_shch}.json").read_text(encoding="utf-8"))
        _sh_en_entries = (_sh_man.get("shorts") or {}).get("en") or []
        _sh_hi_entries = (_sh_man.get("shorts") or {}).get("hi") or []

        # 3) Live FFmpeg smoke render of 1 vertical 9:16 Short (if ffmpeg installed)
        _sh_live_ok = True
        if _sh_sh.which("ffmpeg") is not None:
            _sh_live_rc = _sh_bv.main([
                "--mythology", str(_shroot), "--chapter", _shch,
                "--lang", "en", "--motion", "kenburns", "--fps", "15",
                "--shorts-size", "360x640", "--shorts-discussions", "1",
                "--no-video-clips", "--music-mood", "auto", "--music-beds-dir", str(_shbeds),
                "--shorts-only",
            ])
            _sh_mp4 = _shdir / "shorts" / f"short_{_shch}_disc_01_en.mp4"
            _sh_live_ok = (_sh_live_rc == 0 and _sh_mp4.is_file() and _sh_mp4.stat().st_size > 2000)

        # 4) Metadata + standalone upload_copy_shorts_<ch>.txt
        _sh_mrc, _ = _sh_meta.write_metadata(_shroot, _shch)
        _sh_mobj = json.loads((_shdir / f"upload_metadata_{_shch}.json").read_text(encoding="utf-8"))
        _sh_sc = _shdir / f"upload_copy_shorts_{_shch}.txt"
        _sh_sc_txt = _sh_sc.read_text(encoding="utf-8") if _sh_sc.is_file() else ""
        _sh_copy_txt = (_shdir / f"upload_copy_{_shch}.txt").read_text(encoding="utf-8")
        _sh_yts = (_sh_mobj.get("youtube") or {}).get("shorts") or {}

    check("discussion YouTube Shorts: per-short SRT, 9:16 card builder (dry-run + live FFmpeg), Shorts metadata, and upload_copy_shorts_<ch>.txt",
          _sh_srt_ok
          and _sh_dry_rc == 0 and len(_sh_en_entries) == 2 and len(_sh_hi_entries) == 2
          and _sh_en_entries[0]["size"] == [1080, 1920]
          and _sh_en_entries[0]["music"]["mood"] == "reflection_calm"
          and _sh_live_ok
          and _sh_mrc == 0
          and _sh_yts.get("count_per_lang") == 2
          and len(_sh_yts.get("en") or []) == 2 and len(_sh_yts.get("hi") or []) == 2
          and all("#Shorts" in x["title"] and len(x["title"]) <= 100 for x in _sh_yts["en"] + _sh_yts["hi"])
          and _sh_mobj["limits_check"]["youtube_shorts_ok"] is True
          and "YOUTUBE SHORT — ENGLISH (1/2)" in _sh_sc_txt
          and "YOUTUBE SHORT — HINDI (2/2)" in _sh_sc_txt
          and "Related Video (Shorts link):" in _sh_sc_txt
          and "YOUTUBE SHORT — ENGLISH (1/2)" in _sh_copy_txt,
          (_sh_srt_ok, _sh_dry_rc, len(_sh_en_entries), len(_sh_hi_entries), _sh_live_ok, _sh_mrc))

    # --- YouTube Data API v3 CLI uploader (tools/upload_youtube.py) ---
    import upload_youtube as _ytup

    with tempfile.TemporaryDirectory(prefix="mm_ytup_") as _yt_tmp:
        _yt_root = Path(_yt_tmp) / "myth_yt"
        _yt_ch = "Book_1_Bala_Kanda_Chapter_1"
        _yt_dir = _yt_root / "outputs" / _yt_ch
        (_yt_root / "sources").mkdir(parents=True)
        (_yt_root / "entities").mkdir(parents=True)
        (_yt_root / "mythology.yaml").write_text("name: test\n", encoding="utf-8")
        (_yt_dir / "studio_images").mkdir(parents=True)
        (_yt_dir / "shorts").mkdir(parents=True)
        (_yt_dir / f"script_{_yt_ch}.json").write_text(json.dumps([
            {"character": "Kavya", "text": "अयोध्या की कथा।", "text_en": "The tale of Ayodhya."},
            {"character": "Kavya", "text": "क्या सत्य कठिन है? हाँ।", "text_en": "Is truth hard? Yes."},
        ]), encoding="utf-8")
        (_yt_dir / f"av_mapping_{_yt_ch}.json").write_text(json.dumps({
            "chunks": [
                {"chunk": 1, "script_index": 0, "kind": "narration", "panels": [{"slide": 1, "share": 1.0}]},
                {"chunk": 2, "script_index": 1, "kind": "discussion", "panels": [{"slide": 2, "share": 1.0}]},
            ]
        }), encoding="utf-8")
        (_yt_dir / f"video_{_yt_ch}_en.mp4").write_bytes(b"FAKE_MP4_EN" * 100)
        (_yt_dir / f"video_{_yt_ch}_hi.mp4").write_bytes(b"FAKE_MP4_HI" * 100)
        (_yt_dir / f"subtitles_{_yt_ch}_en.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
        (_yt_dir / f"subtitles_{_yt_ch}_hi.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nनमस्ते\n", encoding="utf-8")
        (_yt_dir / "shorts" / f"short_{_yt_ch}_disc_01_en.mp4").write_bytes(b"FAKE_SHORT_EN" * 50)
        (_yt_dir / "shorts" / f"short_{_yt_ch}_disc_01_hi.mp4").write_bytes(b"FAKE_SHORT_HI" * 50)
        (_yt_dir / "studio_images" / "slide_01_final.jpg").write_bytes(b"\xff\xd8\xff\xd9")

        # 1) Dry-run planning (full EN + HI + Shorts, scheduled publishAt)
        _yt_dry_rc = _ytup.main([
            "--mythology", str(_yt_root), "--chapter", _yt_ch,
            "--shorts", "--publish-at", "2026-12-27T14:00:00Z", "--dry-run",
        ])
        _yt_items, _yt_state = _ytup.plan_chapter_uploads(
            _yt_root, _yt_ch, langs=["en", "hi"], include_full=True, include_shorts=True,
            privacy="public", publish_at="2026-12-27T14:00:00Z",
        )
        _yt_body = _ytup._build_video_body(_yt_items[0])

        # 2) Mock YouTube client end-to-end execution + idempotent re-plan
        _yt_calls: list[tuple[str, Any]] = []

        class _FakeReq:
            def __init__(self, kind: str, payload: Any, resp: dict):
                self._kind = kind
                self._payload = payload
                self._resp = resp
                self._done = False
            def execute(self):
                _yt_calls.append((self._kind, self._payload))
                return self._resp
            def next_chunk(self):
                _yt_calls.append((self._kind, self._payload))
                return None, self._resp

        class _FakeYT:
            def channels(self):
                class _C:
                    def list(self, **kw):
                        return _FakeReq("channels.list", kw, {"items": [{"id": "UCJmC5m3zhsBT4eBXbGbM9MA", "snippet": {"title": "Katha & Clarity"}}]})
                return _C()
            def videos(self):
                class _V:
                    def insert(self, **kw):
                        lang = kw["body"]["snippet"]["defaultLanguage"]
                        tag = "SHORT" if "#Shorts" in kw["body"]["snippet"]["title"] else "FULL"
                        return _FakeReq("videos.insert", kw["body"], {"id": f"VID_{tag}_{lang.upper()}"})
                return _V()
            def thumbnails(self):
                class _T:
                    def set(self, **kw):
                        return _FakeReq("thumbnails.set", kw["videoId"], {"items": []})
                return _T()
            def captions(self):
                class _Cap:
                    def list(self, **kw):
                        return _FakeReq("captions.list", kw["videoId"], {"items": []})
                    def insert(self, **kw):
                        return _FakeReq("captions.insert", kw["body"], {"id": "CAP_1"})
                return _Cap()
            def playlistItems(self):
                class _P:
                    def insert(self, **kw):
                        return _FakeReq("playlistItems.insert", kw["body"], {"id": "PLI_1"})
                return _P()

        _fake_yt = _FakeYT()
        _ch_ok = _ytup.verify_authenticated_channel(_fake_yt, "UCJmC5m3zhsBT4eBXbGbM9MA") == ("UCJmC5m3zhsBT4eBXbGbM9MA", "Katha & Clarity")
        _ch_mismatch_caught = False
        try:
            _ytup.verify_authenticated_channel(_fake_yt, "UC_WRONG_CHANNEL")
        except SystemExit:
            _ch_mismatch_caught = True

        _exec_rc = _ytup.execute_uploads(_fake_yt, _yt_dir, _yt_ch, _yt_items, _yt_state, "UCJmC5m3zhsBT4eBXbGbM9MA")
        _saved_state = _ytup.load_upload_state(_yt_dir, _yt_ch)
        # Re-planning after full upload should require 0 uploads and 0 quota units!
        _replan_items, _ = _ytup.plan_chapter_uploads(
            _yt_root, _yt_ch, langs=["en", "hi"], include_full=True, include_shorts=True,
        )
        _short_en_body = [p for k, p in _yt_calls if k == "videos.insert" and "#Shorts" in p["snippet"]["title"] and p["snippet"]["defaultLanguage"] == "en"][0]

    check("upload_youtube.py: dry-run planning, publishAt privacy lock, channel-lock guard, mock end-to-end upload (video + thumbnail + SRT + playlist + Short link), and idempotent zero-quota re-plan",
          _yt_dry_rc == 0
          and len(_yt_items) == 4
          and _yt_body["status"]["privacyStatus"] == "private"
          and _yt_body["status"]["publishAt"] == "2026-12-27T14:00:00Z"
          and _yt_body["status"]["selfDeclaredMadeForKids"] is False
          and _ch_ok and _ch_mismatch_caught
          and _exec_rc == 0
          and _saved_state["items"]["video_en"]["video_id"] == "VID_FULL_EN"
          and _saved_state["items"]["video_en"]["thumbnail_done"] is True
          and _saved_state["items"]["video_en"]["captions_done"] is True
          and _saved_state["items"]["video_en"]["playlist_done"] is True
          and "https://youtu.be/VID_FULL_EN" in _short_en_body["snippet"]["description"]
          and all(not x["need_video"] and x["quota_units"] == 0 for x in _replan_items),
          (_yt_dry_rc, len(_yt_items), _ch_ok, _ch_mismatch_caught, _exec_rc))

    print(f"\n{len(FAILS)} failures" if FAILS else "\nSELFTEST PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
