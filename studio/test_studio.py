#!/usr/bin/env python3
"""Studio offline tests: no key, no network, tmp dirs only."""

import json
import sys
import tempfile
from pathlib import Path

STUDIO = Path(__file__).resolve().parent
sys.path.insert(0, str(STUDIO))

import bundle as bundle_mod
import image_gen as image_gen_mod
import state as state_mod


def test_review_roundtrip():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        (out / "Ch1").mkdir()
        state_mod.set_slide(out, "Ch1", 2, "needs_redo", "reorder insight")
        state_mod.set_chapter(out, "Ch1", "approved", "looks good")
        data = state_mod.load_review(out, "Ch1")
        assert data["slides"]["2"]["decision"] == "needs_redo"
        assert data["chapter_decision"] == "approved"
        try:
            state_mod.set_slide(out, "Ch1", 1, "bogus")
            raise AssertionError("bad decision accepted")
        except ValueError:
            pass
    print("ok review roundtrip")


def test_bundle_assembly():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        d = out / "Ch9"
        d.mkdir()
        board = [{"slide": 1, "slide_label": "Slide01 - Dawn", "title": "Dawn",
                  "type": "scene", "on_slide_text": "text here",
                  "characters": ["Rama"], "location": "Ayodhya", "rationale": "why"}]
        (d / "comic_storyboard_Ch9.json").write_text(json.dumps(board))
        (d / "comic_muse_prompts_Ch9.json").write_text(json.dumps(
            [{"slide": 1, "muse_prompt": "paint Rama at dawn"}]))
        (d / "comic_storyboard_hindi_Ch9.json").write_text(json.dumps(
            [{"slide": 1, "on_slide_text": "hindi"}]))
        (d / "comic_eval_Ch9.json").write_text(json.dumps(
            {"verdict": "PASS", "dry_run": False}))
        (d / "comic_progress_Ch9.json").write_text(json.dumps({"eval": "PASS"}))
        (d / "comic_render_plan_Ch9.json").write_text(json.dumps(
            {"roster": [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
                         "image_prompt": "tall archer"}],
             "slides": [{"slide": 1, "subjects": ["Rama"], "size": "1536x864"}]}))
        b = bundle_mod.chapter_bundle(out, "Ch9")
        assert b["counts"] == {"board": 1, "prompts": 1, "hindi": 1, "roster": 1}
        assert b["slides"][0]["muse_prompt"].startswith("paint Rama")
        assert b["slides"][0]["hindi_text"] == "hindi"
        assert "mock_panel" in b["slides"][0] and "mock_sheet" in b["roster"][0]
        assert bundle_mod.list_chapters(out) == ["Ch9"]
    print("ok bundle assembly")


def test_subject_ref_resolution():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        d = out / "Ch9"
        d.mkdir()
        (d / "comic_storyboard_Ch9.json").write_text(json.dumps(
            [{"slide": 1, "slide_label": "S1", "title": "T", "type": "scene",
              "on_slide_text": "x", "characters": ["Rama"], "location": "L",
              "rationale": "r"}]))
        (d / "comic_muse_prompts_Ch9.json").write_text(json.dumps(
            [{"slide": 1, "muse_prompt": "paint Rama"}]))
        (d / "comic_storyboard_hindi_Ch9.json").write_text(json.dumps([]))
        (d / "comic_eval_Ch9.json").write_text(json.dumps({"verdict": "PASS"}))
        (d / "comic_progress_Ch9.json").write_text(json.dumps({}))
        (d / "comic_render_plan_Ch9.json").write_text(json.dumps(
            {"roster": [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
                         "image_prompt": "tall archer"}],
             "slides": [{"slide": 1, "subjects": [{"name": "Rama",
                         "kind": "character"}], "size": "1536x864"}]}))
        b = bundle_mod.chapter_bundle(out, "Ch9")
        assert b["slides"][0]["subjects"] == [
            {"name": "Rama", "kind": "character", "flow_ref": "Rama",
             "sheet_state": "missing", "sheet_final": "",
             "sheet_candidates": [], "generatable": True}]
        assert b["roster"][0]["sheet_state"] == "missing"
        imgs = out / "Ch9" / "studio_images"
        imgs.mkdir()
        (imgs / "sheet_Rama_candidate_1.jpg").write_bytes(b"fakejpeg")
        (imgs / "sheet_Rama_candidate_2.jpg").write_bytes(b"fakejpeg")
        refs = image_gen_mod.collect_refs(
            imgs, b["slides"][0]["subjects"])
        assert len(refs) == 0  # no final picked yet: panels use finals only
        b2 = bundle_mod.chapter_bundle(out, "Ch9")
        sub = b2["slides"][0]["subjects"][0]
        assert sub["sheet_state"] == "review"
        assert sub["sheet_candidates"] == ["sheet_Rama_candidate_1.jpg",
                                           "sheet_Rama_candidate_2.jpg"]
        final = image_gen_mod.select_candidate(
            out, "Ch9", "Rama", "sheet_Rama_candidate_2.jpg")
        assert final == "sheet_Rama_final.jpg"
        assert (imgs / "sheet_Rama_candidate_1.jpg").exists()  # kept
        b3 = bundle_mod.chapter_bundle(out, "Ch9")
        assert b3["slides"][0]["subjects"][0]["sheet_state"] == "ready"
        assert b3["roster"][0]["sheet_state"] == "ready"
        refs2 = image_gen_mod.collect_refs(
            imgs, b3["slides"][0]["subjects"])
        assert len(refs2) == 1 and refs2[0].name == "sheet_Rama_final.jpg"
    print("ok subject ref resolution feeds panel refs + readiness")



def test_shared_sheet_final_visible_across_chapters():
    """Common entities must not need regeneration per chapter.

    A final picked in Ch1 must surface as ready in Ch2 (same mythology
    outputs dir): bundle state, panel ref attachment, and collect_refs.
    Writes stay per-chapter; local finals still win over shared ones.
    """
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        roster = [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
                   "image_prompt": "tall archer"}]
        subjects = [{"name": "Rama", "kind": "character"}]
        _write_ch9_plan(out, "Ch1", roster, subjects)
        _write_ch9_plan(out, "Ch2", roster, subjects)
        imgs1 = out / "Ch1" / "studio_images"
        imgs1.mkdir(parents=True)
        (imgs1 / "sheet_Rama_final.jpg").write_bytes(b"shared-bytes")
        # Ch2 has no local studio_images content: shared final still reads ready.
        b2 = bundle_mod.chapter_bundle(out, "Ch2")
        assert b2["roster"][0]["sheet_state"] == "ready", b2["roster"][0]
        assert b2["roster"][0]["sheet_final"] == "sheet_Rama_final.jpg"
        assert b2["slides"][0]["subjects"][0]["sheet_state"] == "ready"
        imgs2 = out / "Ch2" / "studio_images"
        refs = image_gen_mod.collect_refs(imgs2, ["Rama", "Nobody"])
        assert len(refs) == 1 and refs[0].name == "sheet_Rama_final.jpg"
        assert refs[0].read_bytes() == b"shared-bytes"
        import server as server_mod
        h = server_mod.Handler.__new__(server_mod.Handler)
        resolved = h._resolve_target(out, "Ch2", {"kind": "panel", "slide": 1})
        assert resolved["ref_names"] == ["Rama"], resolved
        # Local pick overrides the shared look (per-chapter override kept).
        imgs2.mkdir(parents=True, exist_ok=True)
        (imgs2 / "sheet_Rama_final.jpg").write_bytes(b"local-bytes")
        assert image_gen_mod.sheet_final(
            imgs2, "Rama").read_bytes() == b"local-bytes"
    print("ok shared sheet finals surface across chapters, local wins")


def _write_ch9_plan(out, chapter, roster, subjects, prompt="paint scene"):
    d = out / chapter
    d.mkdir(exist_ok=True)
    (d / f"comic_storyboard_{chapter}.json").write_text(json.dumps(
        [{"slide": 1, "slide_label": "S1", "title": "T", "type": "scene",
          "on_slide_text": "x", "characters": [], "location": "L",
          "rationale": "r"}]))
    (d / f"comic_muse_prompts_{chapter}.json").write_text(json.dumps(
        [{"slide": 1, "muse_prompt": prompt}]))
    (d / f"comic_storyboard_hindi_{chapter}.json").write_text(json.dumps([]))
    (d / f"comic_eval_{chapter}.json").write_text(json.dumps(
        {"verdict": "PASS"}))
    (d / f"comic_progress_{chapter}.json").write_text(json.dumps({}))
    (d / f"comic_render_plan_{chapter}.json").write_text(json.dumps(
        {"roster": roster,
         "slides": [{"slide": 1, "subjects": subjects,
                     "size": "1536x864"}]}))


def test_subject_sheet_override_selects_variant():
    """Per-slide look variants (exile Rama): a subject `sheet` key resolves
    readiness against the variant sheet while the staged name stays, so the
    panel attaches the variant final instead of the base look. Unknown
    variants fail closed (missing) rather than rendering the base."""
    import server as server_mod
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        roster = [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
                   "image_prompt": "crowned prince"},
                  {"name": "Rama (Exile)", "flow_ref": "RamaExile",
                   "kind": "character", "image_prompt": "bare-headed exile"}]
        subjects = [{"name": "Rama", "kind": "character",
                     "sheet": "RamaExile"}]
        _write_ch9_plan(out, "Ch9", roster, subjects)
        b = bundle_mod.chapter_bundle(out, "Ch9")
        sub = b["slides"][0]["subjects"][0]
        assert sub["name"] == "Rama" and sub["sheet"] == "RamaExile", sub
        assert sub["flow_ref"] == "RamaExile", sub
        assert sub["sheet_state"] == "missing" and sub["generatable"] is True
        h = server_mod.Handler.__new__(server_mod.Handler)
        r = h._resolve_target(out, "Ch9", {"kind": "panel", "slide": 1})
        assert r["cast"] == [{"name": "Rama", "ref": "RamaExile", "kind": "character"}], r
        assert r["ref_names"] == [], r  # gate blocks until variant picked
        imgs = out / "Ch9" / "studio_images"
        imgs.mkdir(parents=True, exist_ok=True)
        (imgs / "sheet_Rama_final.jpg").write_bytes(b"prince")
        b2 = bundle_mod.chapter_bundle(out, "Ch9")
        assert b2["slides"][0]["subjects"][0]["sheet_state"] == "missing"
        (imgs / "sheet_RamaExile_final.jpg").write_bytes(b"exile")
        b3 = bundle_mod.chapter_bundle(out, "Ch9")
        sub3 = b3["slides"][0]["subjects"][0]
        assert sub3["sheet_state"] == "ready"
        assert sub3["sheet_final"] == "sheet_RamaExile_final.jpg"
        r3 = h._resolve_target(out, "Ch9", {"kind": "panel", "slide": 1})
        assert r3["cast"] == [{"name": "Rama", "ref": "RamaExile", "kind": "character"}], r3
        assert r3["ref_names"] == ["Rama"], r3
        refs = image_gen_mod.collect_refs(
            imgs, b3["slides"][0]["subjects"])
        assert [p.name for p in refs] == ["sheet_RamaExile_final.jpg"]
        # Unknown variant fails closed: no silent fallback to the base look.
        _write_ch9_plan(out, "ChX", roster,
                        [{"name": "Rama", "kind": "character",
                          "sheet": "RamaNope"}])
        bx = bundle_mod.chapter_bundle(out, "ChX")
        subx = bx["slides"][0]["subjects"][0]
        assert subx["flow_ref"] == "" and subx["sheet_state"] == "missing"
        assert subx["generatable"] is False, subx
        # Pre-trim preserves the variant link when it rebuilds subjects.
        sys.path.insert(0, str(STUDIO.parent / "tools"))
        import pretrim as pretrim_mod
        rep = pretrim_mod.trim_slide(
            out / "Ch9", "Ch9", 1, ["Rama"], None, "apex why", "paint Rama")
        assert rep["kept"] == ["Rama"], rep
        rp = json.loads(
            (out / "Ch9" / "comic_render_plan_Ch9.json").read_text())
        subs = next(s["subjects"] for s in rp["slides"] if s["slide"] == 1)
        assert isinstance(subs, list), f"subjects must be a list, got {type(subs)}"
        assert {"name": "Rama", "kind": "character",
                "sheet": "RamaExile"} in subs, subs
        b4 = bundle_mod.chapter_bundle(out, "Ch9")
        sub4 = b4["slides"][0]["subjects"][0]
        assert sub4["flow_ref"] == "RamaExile" and sub4["sheet_state"] == "ready", sub4
    print("ok subject sheet override selects variant, unknown fails closed")


def test_junk_subject_not_generatable():
    """Kavya-like junk (kind unknown, no flow_ref) must never offer Generate."""
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        _write_ch9_plan(
            out, "Ch9",
            [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
              "image_prompt": "tall archer"},
             {"name": "Kavya", "kind": "unknown", "flow_ref": None,
              "image_prompt": None}],
            [{"name": "Rama", "kind": "character"},
             {"name": "Kavya", "kind": "unknown"}])
        b = bundle_mod.chapter_bundle(out, "Ch9")
        subs = {s["name"]: s for s in b["slides"][0]["subjects"]}
        assert subs["Rama"]["flow_ref"] == "Rama"
        assert subs["Rama"]["generatable"] is True
        assert subs["Kavya"]["flow_ref"] == ""
        assert subs["Kavya"]["generatable"] is False
        assert b["slides"][0]["panel_candidates"] == []
    print("ok junk subjects are flagged, never offered for generation")


def test_panel_candidates_resurface():
    """Panel renders must survive a reload like sheet candidates do."""
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        _write_ch9_plan(
            out, "Ch9",
            [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
              "image_prompt": "tall archer"}],
            [{"name": "Rama", "kind": "character"}])
        imgs = out / "Ch9" / "studio_images"
        imgs.mkdir()
        (imgs / "slide_01_candidate_2.jpg").write_bytes(b"fakejpeg")
        (imgs / "slide_01_candidate_1.jpg").write_bytes(b"fakejpeg")
        (imgs / "slide_02_candidate_1.jpg").write_bytes(b"fakejpeg")
        b = bundle_mod.chapter_bundle(out, "Ch9")
        assert b["slides"][0]["panel_candidates"] == [
            "slide_01_candidate_1.jpg", "slide_01_candidate_2.jpg"]
    print("ok panel renders resurface after reload")


def test_sheet_resolve_errors():
    """Sheet resolution: exact ref, name fallback, and errors that name the ref."""
    import server as server_mod
    resolve = server_mod.Handler._resolve_target
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        _write_ch9_plan(
            out, "Ch9",
            [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
              "image_prompt": "tall archer"},
             {"name": "Sita", "flow_ref": "SitaRef", "kind": "character",
              "image_prompt": "princess"},
             {"name": "Kavya", "kind": "unknown", "flow_ref": None,
              "image_prompt": None}],
            [{"name": "Rama", "kind": "character"}])
        got = resolve(None, out, "Ch9", {"kind": "sheet", "ref": "Rama"})
        assert got["sheet_ref"] == "Rama" and got["prompt"] == "tall archer"
        got2 = resolve(None, out, "Ch9", {"kind": "sheet", "ref": "Sita"})
        assert got2["sheet_ref"] == "SitaRef", got2
        for bad, needle in [("Nope", "Nope"), ("", "roster ref"),
                            ("Kavya", "Kavya")]:
            try:
                resolve(None, out, "Ch9", {"kind": "sheet", "ref": bad})
            except ValueError as e:
                assert needle in str(e), str(e)
            else:
                raise AssertionError(f"no error for ref {bad!r}")
        try:
            resolve(None, out, "Ch9", {"kind": "sheet", "ref": "Kavya"})
        except ValueError as e:
            assert "image prompt" in str(e), str(e)
        else:
            raise AssertionError("junk subject generated no error")
    print("ok sheet resolution names bad refs, falls back to names")



def test_panel_select_validation():
    """Panel finalize copies winner to slide final, keeps candidates."""
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        d = out / "Ch9" / "studio_images"
        d.mkdir(parents=True)
        (d / "slide_01_candidate_1.jpg").write_bytes(b"fakejpeg")
        (d / "slide_01_candidate_2.jpg").write_bytes(b"fakejpeg")
        final = image_gen_mod.select_panel_candidate(
            out, "Ch9", 1, "slide_01_candidate_2.jpg")
        assert final == "slide_01_final.jpg"
        assert (d / "slide_01_candidate_1.jpg").exists()  # kept
        for bad in ["../evil.jpg", "slide_01_final.jpg",
                    "slide_02_candidate_1.jpg",
                    "sheet_Rama_candidate_1.jpg"]:
            try:
                image_gen_mod.select_panel_candidate(out, "Ch9", 1, bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"accepted {bad}")
        try:
            image_gen_mod.select_panel_candidate(
                out, "Ch9", 1, "slide_01_candidate_9.jpg")
        except ValueError as e:
            assert str(e) == "not found", str(e)
        else:
            raise AssertionError("missing file accepted")
        try:
            image_gen_mod.select_panel_candidate(
                out, "Ch9", "x", "slide_01_candidate_1.jpg")
        except ValueError:
            pass
        else:
            raise AssertionError("garbage slide accepted")
    print("ok panel finalize validates + copies (keeps candidates)")


def test_panel_final_resurfaces():
    """A picked panel final must resurface after reload."""
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        _write_ch9_plan(
            out, "Ch9",
            [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
              "image_prompt": "tall archer"}],
            [{"name": "Rama", "kind": "character"}])
        imgs = out / "Ch9" / "studio_images"
        imgs.mkdir()
        (imgs / "slide_01_candidate_1.jpg").write_bytes(b"fakejpeg")
        (imgs / "slide_01_final.jpg").write_bytes(b"fakejpeg")
        b = bundle_mod.chapter_bundle(out, "Ch9")
        assert b["slides"][0]["panel_final"] == "slide_01_final.jpg"
        assert b["slides"][0]["panel_candidates"] == [
            "slide_01_candidate_1.jpg"]
    print("ok picked panel final resurfaces after reload")


def test_panel_select_endpoint_routes():
    """POST /api/select kind=panel must reach the panel finalize."""
    import server as server_mod
    Harness = _fake_handler()
    seen = {}
    real = image_gen_mod.select_panel_candidate

    def stub(outputs, chapter, slide, fname):
        seen.update(chapter=chapter, slide=slide, fname=fname)
        return "slide_01_final.jpg"
    image_gen_mod.select_panel_candidate = stub
    try:
        h = Harness("POST", "/api/select",
                    {"mythology": "mythologies/ramayana_dutt",
                     "chapter": "Book_1_Bala_Kanda_Chapter_1",
                     "kind": "panel", "slide": 1,
                     "file": "slide_01_candidate_2.jpg"})
        h.do_POST()
        assert h._code == 200, h.wfile.getvalue()[:200]
        body = json.loads(h.wfile.getvalue().decode())
        assert body.get("final") == "slide_01_final.jpg", body
        assert (seen.get("chapter")
                == "Book_1_Bala_Kanda_Chapter_1"), seen
        assert seen.get("slide") == 1, seen
        assert seen.get("fname") == "slide_01_candidate_2.jpg", seen
    finally:
        image_gen_mod.select_panel_candidate = real
    print("ok panel select endpoint routes to panel finalize")



def test_ch1_hand_corrections_hold():
    """Hand-fixed Ch1 data must survive: hermitage slide 1, no person-Dharma
    slide 4. A pipeline re-run silently clobbers these files, so this test
    fails loudly if that happens. Skips when chapter outputs are absent."""
    root = Path(__file__).resolve().parent.parent
    out = root / "mythologies/ramayana_dutt/outputs/Book_1_Bala_Kanda_Chapter_1"
    if not out.is_dir():
        print("skip hand corrections (no chapter outputs)")
        return
    board = json.loads(
        (out / "comic_storyboard_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    prompts = json.loads(
        (out / "comic_muse_prompts_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    plan = json.loads(
        (out / "comic_render_plan_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    by_title = {x["title"]: x for x in board}
    prom_by_title = {}
    for x in prompts:
        t = next((s["title"] for s in board if s["slide"] == x.get("slide")),
                 None)
        if t is not None:
            prom_by_title[t] = x["muse_prompt"]
    plan_by_title = {}
    for x in plan["slides"]:
        t = next((s["title"] for s in board if s["slide"] == x.get("slide")),
                 None)
        if t is not None:
            plan_by_title[t] = x
    p1 = prom_by_title["The Seeker's Question"]
    assert "Ayodhya" not in p1 and "palace" not in p1, p1[:200]
    assert by_title["The Seeker's Question"]["location"] == \
        "Valmiki's Forest Hermitage"
    p4 = prom_by_title["Body Certifies Soul"]
    assert "god of righteousness" not in p4, p4[:300]
    assert "dharma-wheel" in p4, "emblem must remain"
    subs4 = plan_by_title["Body Certifies Soul"]["subjects"]
    assert all((x.get("name") if isinstance(x, dict) else x) != "Dharma"
               for x in subs4), subs4
    p7 = prom_by_title["Ganga to Chitrakuta"]
    assert "Rohini" not in p7 and "Janaka" not in p7, p7[-400:]
    subs7 = plan_by_title["Ganga to Chitrakuta"]["subjects"]
    assert all((x.get("name") if isinstance(x, dict) else x)
               not in ("Rohini", "Janaka") for x in subs7), subs7
    print("ok ch1 hand corrections hold")


def test_ch1_staging_rubric_holds():
    """STAGE-DRAW restage must survive: capped necessary-only casts with
    board/hindi/plan agreement, plan scene == board location, prompt
    parity across both prompt copies, and no materialized similes,
    crowds, or ghosts in the prose. Skips when outputs are absent."""
    import re
    root = Path(__file__).resolve().parent.parent
    out = root / "mythologies/ramayana_dutt/outputs/Book_1_Bala_Kanda_Chapter_1"
    if not out.is_dir():
        print("skip staging rubric (no chapter outputs)")
        return
    board = json.loads(
        (out / "comic_storyboard_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    hindi = json.loads(
        (out / "comic_storyboard_hindi_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    prompts = json.loads(
        (out / "comic_muse_prompts_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    plan = json.loads(
        (out / "comic_render_plan_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    prom = {x["slide"]: x["muse_prompt"] for x in prompts}
    rsl = {x["slide"]: x for x in plan["slides"]}
    by_title = {x["title"]: x for x in board}
    num_to_title = {x["slide"]: x["title"] for x in board}
    prom_by_title = {num_to_title[n]: prom[n] for n in prom
                     if n in num_to_title}
    # Keyed by title so a story-first renumber never moves the pins.
    expect = {
        "The Seeker's Question": ["Valmiki", "Narada"],
        "Measure Before Hero": ["Kavya"],
        "Rama Named": ["Narada", "Rama"],
        "Body Certifies Soul": ["Rama"],
        "Flesh Shows Virtue": ["Kavya"],
        "Two Boons Exile": ["Dasharatha", "Rama", "Kaikeyi"],
        "Ganga to Chitrakuta": ["Rama", "Sita", "Lakshmana", "Guha",
                                "Charioteer"],
        "Sandals of Trust": ["Bharata", "Rama"],
        "Power as Trust": ["Kavya"],
        "Vow Against Rakshasas": ["Rama", "Agastya"],
        "Fourteen Thousand Fall": ["Rama", "Shurpanakha", "Khara"],
        "The Luring": ["Sita"],
        "Abduction Grief": ["Ravana", "Sita", "Jatayu"],
        "Grief": ["Rama"],
        "Rites": ["Rama", "Lakshmana"],
        "Shabari to Friendship": ["Rama", "Lakshmana", "Hanuman", "Sugriva"],
        "Proof": ["Rama", "Sugriva"],
        "Fall of Vali": ["Rama", "Sugriva", "Vali"],
        "Periphery Saves Center": ["Kavya"],
        "Leap to Ashoka": ["Hanuman", "Sita"],
        "Burning": ["Hanuman"],
        "Lanka Burns Ocean Rises": ["Rama", "Hanuman", "Ocean"],
        "Bridge": ["Rama", "Hanuman"],
        "Bridge Battle Fire": ["Rama", "Sita", "Agni"],
        "Return and Golden Rule": ["Rama", "Sita", "Bharata", "Hanuman"],
        "Coronation": ["Rama", "Sita", "Bharata", "Hanuman"],
        "Love Tested Order Promised": ["Kavya"],
    }
    assert set(by_title) == set(expect), (
        set(by_title) ^ set(expect))
    banned = {"Ikshvaku", "Kausalya", "Prajapati", "Vishnu", "Kubera",
              "Dharma", "Rohini", "Janaka", "Citizens of Ayodhya",
              "Brahmanas", "Sages of Dandaka", "Rakshasas", "Monkeys",
              "Gods", "Indra", "Maricha", "Sharabhanga", "Sutikshna",
              "Agastya's Brother", "Viradha", "Trishira", "Dushana",
              "Tara", "Dundubhi", "Shabari", "Kabandha", "Sampati",
              "Indrajit", "Aksha", "Nala", "Vibhishana", "Vashishtha",
              "Bharadwaja"}
    # Story-first: every scene slide precedes every insight slide.
    types = [s["type"] for s in board]
    assert types == sorted(types, key=lambda t: t != "scene"), types
    for slide in board:
        n = slide["slide"]
        t = slide["title"]
        assert slide["characters"] == expect[t], (n, slide["characters"])
        h = next(x for x in hindi if x["slide"] == n)
        assert h["characters"] == expect[t], (n, "hindi drift")
        subs = rsl[n]["subjects"]
        chars = [s["name"] for s in subs if s["kind"] != "scene"]
        assert chars == expect[t], (n, chars)
        scenes = [s["name"] for s in subs if s["kind"] == "scene"]
        if slide["type"] == "insight":
            assert expect[t] == ["Kavya"] and slide["location"] is None, n
            assert scenes == [], (n, scenes)
        else:
            assert len(chars) <= 5, (n, chars)
            assert scenes == [slide["location"]], (
                n, scenes, slide["location"])
        assert not (set(chars) & banned), (n, chars)
        assert rsl[n]["muse_prompt"] == prom[n], f"prompt drift slide {n}"
    roster_names = {r.get("name") for r in plan["roster"]}
    for slide in board:
        n = slide["slide"]
        staged = list(slide["characters"])
        if slide["location"] is not None:
            staged.append(slide["location"])
        missing = [c for c in staged if c not in roster_names]
        assert not missing, (n, missing)
    for twin in ("Vali", "Sugriva"):
        rp = next(r for r in plan["roster"] if r.get("name") == twin)
        assert "powerfully athletic medium-tall twin build" in rp["image_prompt"], twin
    assert "twin build" in prom_by_title["Fall of Vali"], \
        prom_by_title["Fall of Vali"][:200]
    rav = next(r for r in plan["roster"] if r.get("name") == "Ravana")
    assert "ten fierce heads" not in rav["image_prompt"], rav["image_prompt"][:200]
    assert "twenty powerful arms" not in rav["image_prompt"], rav["image_prompt"][:200]
    prose_ban = {
        "Rama Named": ["Kausalya", "forebear"],
        "Body Certifies Soul": ["Prajapati", "Vishnu", "Kubera"],
        "Two Boons Exile": ["Bharata"],
        "Ganga to Chitrakuta": ["Dasharatha", "Citizens"],
        "Sandals of Trust": ["Vashishtha", "Bharadwaja", "gazes down",
                             "cloud"],
        # "pointed at" excluded: slide 10 uses it only inside a no-weapon
        # negation ("no weapon is ... pointed at anyone").
        "Vow Against Rakshasas": ["Indra", "Viradha", "Sharabhanga",
                                  "Sutikshna", "vajra", "toward Rama",
                                  "aimed at"],
        "Fourteen Thousand Fall": ["Trishira", "Dushana"],
        "The Luring": ["Maricha", "ten fierce heads",
                       "twenty powerful arms"],
        "Grief": ["Tara", "Dundubhi"],
        "Shabari to Friendship": ["Shabari", "Kabandha", "pyre", "Sampati",
                                  "Ravana", "Indrajit"],
        "Fall of Vali": ["Nala", "Vibhishana", "Devas"],
        "Leap to Ashoka": ["Bharadwaja", "Sugriva", "Brahmanas"],
    }
    for t, words in prose_ban.items():
        for w in words:
            assert re.search(r"(?i)\b" + re.escape(w) + r"s?\b",
                             prom_by_title[t]) is None, (t, w)
    print("ok ch1 staging rubric holds")


def test_ch3_exile_crown_fix_holds():
    """Exile Rama stays uncrowned: Ch3 exile slides (Amla/Exile/Dandaka/
    Deer/Bridge) name forest exile but previously showed or captioned a
    crowned prince. Both prompt
    copies must carry the bare-headed jatabhara wording with no crown
    token left on Rama, and the plan must tag the RamaExile sheet (words
    alone never beat the attached crowned sheet). Pinned non-Rama
    crown-family words (Guha's feathered turban, Bharadwaja's jatamukuta,
    Vibhishana's crown) must survive: no blanket deletion. A pipeline
    re-run silently clobbers these files, so this test fails loudly if
    that happens. Skips when chapter outputs are absent."""
    root = Path(__file__).resolve().parent.parent
    out = root / "mythologies/ramayana_dutt/outputs/Book_1_Bala_Kanda_Chapter_3"
    if not out.is_dir():
        print("skip exile crown (no chapter outputs)")
        return
    prompts = json.loads(
        (out / "comic_muse_prompts_Book_1_Bala_Kanda_Chapter_3.json").read_text(
            encoding="utf-8"))
    plan = json.loads(
        (out / "comic_render_plan_Book_1_Bala_Kanda_Chapter_3.json").read_text(
            encoding="utf-8"))
    board = json.loads(
        (out / "comic_storyboard_Book_1_Bala_Kanda_Chapter_3.json").read_text(
            encoding="utf-8"))
    num_to_title = {x["slide"]: x["title"] for x in board
                    if isinstance(x, dict)}
    prom = {num_to_title[x["slide"]]: x["muse_prompt"] for x in prompts
            if x.get("slide") in num_to_title}
    rsl = {num_to_title[x["slide"]]: x for x in plan["slides"]
           if x.get("slide") in num_to_title}
    # Keyed by title so a story-first renumber never moves the pins.
    titles = ("Amla on the Palm", "Exile and Sandals", "Dandaka Trials",
              "Golden Deer Loss", "Bridge to Dharma")
    keep = {"Exile and Sandals": ["turban crowned with a peacock feather",
                                  "jatamukuta"],
            "Bridge to Dharma": ["golden crown"]}
    for t in titles:
        assert prom[t] == rsl[t]["muse_prompt"], (t, "copies diverged")
        for copy, text in (("prompts", prom[t]),
                           ("plan", rsl[t]["muse_prompt"])):
            assert "jatabhara" in text, (t, copy)
            assert "hair alone on his head" in text, (t, copy)
            scrubbed = text
            for phrase in ["bare-headed with no crown", "no crown",
                           "no circlet"] + keep.get(t, []):
                scrubbed = scrubbed.replace(phrase, "")
            low = scrubbed.casefold()
            hits = [w for w in ("kiritamukuta", "crown", "mukut",
                                "circlet", "karanda") if w in low]
            assert not hits, (t, copy, hits)
        subs = rsl[t]["subjects"]
        rama = next(x for x in subs
                    if (x.get("name") if isinstance(x, dict) else x) == "Rama")
        assert isinstance(rama, dict) and rama.get("sheet") == "RamaExile", \
            (t, rama)
    print("ok ch3 exile crown fix holds")


def test_panel_cast_scene_first():
    """Panel attach leads with the place: scene subjects come before
    characters in the cast (first anchor/file priority), and scene sheets
    resolve landscape while character sheets stay portrait."""
    import server as server_mod
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        _write_ch9_plan(
            out, "Ch9",
            [{"name": "Rama", "flow_ref": "Rama", "kind": "character",
              "image_prompt": "tall archer"},
             {"name": "Ayodhya", "flow_ref": "Ayodhya", "kind": "scene",
              "image_prompt": "palace Dawson"}],
            [{"name": "Rama", "kind": "character"},
             {"name": "Ayodhya", "kind": "scene"}])
        h = server_mod.Handler.__new__(server_mod.Handler)
        resolved = h._resolve_target(out, "Ch9", {"kind": "panel", "slide": 1})
        assert [c["name"] for c in resolved["cast"]] == [
            "Ayodhya", "Rama"], resolved["cast"]
        assert resolved["ref_names"] == [], resolved["ref_names"]
        sheet = h._resolve_target(out, "Ch9", {"kind": "sheet",
                                              "ref": "Ayodhya"})
        assert sheet["aspect"] == "16:9", sheet
        assert sheet["style_which"] == "comics", sheet
        charsheet = h._resolve_target(out, "Ch9", {"kind": "sheet",
                                                  "ref": "Rama"})
        assert charsheet["aspect"] == "2:3", charsheet
        assert charsheet["style_which"] == "characters", charsheet
        imgs = out / "Ch9" / "studio_images"
        imgs.mkdir(exist_ok=True)
        (imgs / "sheet_Ayodhya_final.jpg").write_bytes(b"x")
        (imgs / "sheet_Rama_final.jpg").write_bytes(b"x")
        resolved2 = h._resolve_target(out, "Ch9", {"kind": "panel", "slide": 1})
        assert resolved2["ref_names"] == ["Ayodhya", "Rama"], resolved2
    print("ok panel cast leads with the place; scene sheets go landscape")


def test_panel_aspect_always_169():
    """Comic slides always resolve 16:9 landscape, whatever the plan's
    legacy size fields say. Skips when chapter outputs are absent."""
    import server as server_mod
    root = Path(__file__).resolve().parent.parent
    chapter = "Book_1_Bala_Kanda_Chapter_1"
    cdir = root / "mythologies/ramayana_dutt/outputs" / chapter
    if not cdir.is_dir():
        print("skip panel aspect (no chapter outputs)")
        return
    out = root / "mythologies/ramayana_dutt/outputs"
    plan = json.loads(
        (cdir / "comic_render_plan_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    board = json.loads(
        (cdir / "comic_storyboard_Book_1_Bala_Kanda_Chapter_1.json").read_text(
            encoding="utf-8"))
    assert len(plan["slides"]) == len(board), (
        len(plan["slides"]), len(board))
    assert {s.get("size") for s in plan["slides"]} == {"1536x1024"},         {s.get("slide"): s.get("size") for s in plan["slides"]}
    h = server_mod.Handler.__new__(server_mod.Handler)
    for s in plan["slides"]:
        resolved = h._resolve_target(
            out, chapter, {"kind": "panel", "slide": s["slide"]})
        assert resolved["aspect"] == "16:9", (s["slide"], resolved["aspect"])
    print("ok comic slides always resolve 16:9")


def test_partition_refs_attaches_all():
    """No ref is ever cut: the first anchorable final chains, EVERY other
    finalized ref file-attaches, whatever the cast size."""
    picked = [
        {"name": "Place", "file": "p.jpg", "anchor_id": "r1"},
        {"name": "Rama", "file": "rama.jpg", "anchor_id": ""},
        {"name": "Sita", "file": "sita.jpg", "anchor_id": "r2"},
        {"name": "Lakshmana", "file": "lak.jpg", "anchor_id": ""},
        {"name": "Guha", "file": "guha.jpg", "anchor_id": ""},
        {"name": "Charioteer", "file": "ch.jpg", "anchor_id": ""},
    ]
    prev_id, prev_ref, files = image_gen_mod.partition_refs(picked)
    assert (prev_id, prev_ref) == ("r1", "Place"), (prev_id, prev_ref)
    assert [n for n, _ in files] == [
        "Rama", "Sita", "Lakshmana", "Guha", "Charioteer"], files
    assert len(files) + 1 == len(picked), "every final is used"
    prev_id2, prev_ref2, files2 = image_gen_mod.partition_refs([])
    assert (prev_id2, prev_ref2, files2) == (None, "", []),         (prev_id2, prev_ref2, files2)
    print("ok every finalized ref attaches, none cut")


def test_single_candidate_round():
    """Loop mode spends one image: candidates=1 writes one file, chains
    the head to it, and never makes the second turn."""
    import os
    real_post = image_gen_mod._post_json
    prev_key = os.getenv("MUSEIMAGES_DIR")
    with tempfile.TemporaryDirectory() as td:
        try:
            (Path(td, ".env")).write_text("MIDJOURNEY_API_KEY=k\n")
            (Path(td, "settings.json")).write_text(json.dumps({}))
            os.environ["MUSEIMAGES_DIR"] = td
            imgs = Path(td, "outs")
            imgs.mkdir()
            calls = []
            def ok(url, payload, key):
                calls.append(payload)
                return _responses_canned(f"resp_{len(calls)}")
            image_gen_mod._post_json = ok
            res = image_gen_mod.generate_sync(
                prompt="a sage", aspect="2:3",
                file_prefix="sheet_Test_candidate", dest_dir=imgs,
                kind="sheet", sheet_ref="Test", candidates=1)
            assert len(res["candidates"]) == 1, res["candidates"]
            assert len(calls) == 1, len(calls)
            assert image_gen_mod.read_chain(imgs)["head"] == "resp_1"
        finally:
            image_gen_mod._post_json = real_post
            if prev_key is None:
                os.environ.pop("MUSEIMAGES_DIR", None)
            else:
                os.environ["MUSEIMAGES_DIR"] = prev_key
    print("ok single-candidate rounds spend one image")







def test_production_filenames_resurface():
    import server as server_mod
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        d = out / "Ch9"
        (d / "studio_images").mkdir(parents=True)
        # exact names generate_sync writes for prefix sheet_Rama_candidate
        (d / "studio_images" / "sheet_Rama_candidate_1.jpg").write_bytes(b"j")
        st = image_gen_mod.sheet_status(d / "studio_images", "Rama")
        assert st["state"] == "review"
        assert st["candidates"] == ["sheet_Rama_candidate_1.jpg"]
        # legacy names from before the _candidate infix still resurface
        (d / "studio_images" / "sheet_Sita_1.jpg").write_bytes(b"j")
        st2 = image_gen_mod.sheet_status(d / "studio_images", "Sita")
        assert st2["state"] == "review"
        assert st2["candidates"] == ["sheet_Sita_1.jpg"]
        # full loop: resolve prefix -> written file -> lookup finds it
        (d / "comic_storyboard_Ch9.json").write_text(json.dumps([]))
        (d / "comic_muse_prompts_Ch9.json").write_text(json.dumps([]))
        (d / "comic_storyboard_hindi_Ch9.json").write_text(json.dumps([]))
        (d / "comic_eval_Ch9.json").write_text(json.dumps({}))
        (d / "comic_progress_Ch9.json").write_text(json.dumps({}))
        (d / "comic_render_plan_Ch9.json").write_text(json.dumps(
            {"roster": [{"name": "Rama", "flow_ref": "Rama",
                         "kind": "character", "image_prompt": "archer"}],
             "slides": []}))
        h = server_mod.Handler.__new__(server_mod.Handler)
        resolved = h._resolve_target(out, "Ch9", {"kind": "sheet",
                                                 "ref": "Rama"})
        (d / "studio_images" / f"{resolved['prefix']}_1.jpg").write_bytes(b"j")
        (d / "studio_images" / f"{resolved['prefix']}_2.jpg").write_bytes(b"j")
        st3 = image_gen_mod.sheet_status(d / "studio_images", "Rama")
        assert st3["state"] == "review", st3
        final = image_gen_mod.select_candidate(
            out, "Ch9", "Rama", f"{resolved['prefix']}_1.jpg")
        assert final == "sheet_Rama_final.jpg"
        assert image_gen_mod.sheet_status(
            d / "studio_images", "Rama")["state"] == "ready"
    print("ok production + legacy filenames resurface")


def test_select_validation():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        imgs = out / "Ch9" / "studio_images"
        imgs.mkdir(parents=True)
        (imgs / "sheet_Rama_candidate_1.jpg").write_bytes(b"j")
        for bad in ["", "../evil.jpg", "sheet_Sita_candidate_1.jpg",
                    "sheet_Rama_candidate_1.png", "sheet_Rama_final.jpg"]:
            try:
                image_gen_mod.select_candidate(out, "Ch9", "Rama", bad)
                raise AssertionError(f"accepted {bad!r}")
            except ValueError:
                pass
        try:
            image_gen_mod.select_candidate(out, "Ch9", "Rama",
                                           "sheet_Rama_candidate_9.jpg")
            raise AssertionError("accepted missing file")
        except ValueError:
            pass
        got = image_gen_mod.select_candidate(
            out, "Ch9", "Rama", "sheet_Rama_candidate_1.jpg")
        assert got == "sheet_Rama_final.jpg"
        assert (imgs / "sheet_Rama_final.jpg").read_bytes() == b"j"
    print("ok select validation (traversal + wrong-ref rejected)")


def test_mock_deterministic():
    a = bundle_mod.mock_svg("Rama", "2:3")
    assert bundle_mod.mock_svg("Rama", "2:3") == a
    assert "2:3 mock" in a and "16:9 mock" in bundle_mod.mock_svg("S", "16:9")
    print("ok mock deterministic")


def test_key_loading():
    import os
    with tempfile.TemporaryDirectory() as t:
        prev = os.getenv("MUSEIMAGES_DIR")
        prev_prov = os.getenv("IMAGE_PROVIDER")
        try:
            os.environ["MUSEIMAGES_DIR"] = t
            os.environ["IMAGE_PROVIDER"] = "meta"
            assert image_gen_mod.key_status()["configured"] is False
            try:
                image_gen_mod.muse_credentials()
                raise AssertionError("missing key accepted")
            except image_gen_mod.KeyMissing:
                pass
            Path(t, ".env").write_text(
                "MIDJOURNEY_API_KEY=fake-key-for-test\n"
                "MIDJOURNEY_API_URL=https://api.meta.ai/v1/images/generations\n")
            st = image_gen_mod.key_status()
            assert st["configured"] is True
            assert st["endpoint_host"] == "api.meta.ai"
            assert "fake-key" not in json.dumps(st)
        finally:
            if prev is None:
                os.environ.pop("MUSEIMAGES_DIR", None)
            else:
                os.environ["MUSEIMAGES_DIR"] = prev
            if prev_prov is None:
                os.environ.pop("IMAGE_PROVIDER", None)
            else:
                os.environ["IMAGE_PROVIDER"] = prev_prov
    print("ok key loading (never exposes secret)")


def test_prompt_building():
    p = image_gen_mod.build_effective_prompt(
        "Rama at dawn --ar 16:9 --v 6.1", extra="warmer light")
    assert "--ar" not in p and "--v" not in p
    assert "Rama at dawn" in p and "warmer light" in p
    assert image_gen_mod.SIZE_BY_ASPECT["2:3"] != \
        image_gen_mod.SIZE_BY_ASPECT["16:9"]
    print("ok prompt building (flags stripped, aspect sizes differ)")


def test_refs_and_jobs():
    with tempfile.TemporaryDirectory() as t:
        imgs = Path(t)
        (imgs / "sheet_Rama_final.jpg").write_bytes(b"fakejpeg")
        refs = image_gen_mod.collect_refs(imgs, ["Rama", "Nobody"])
        assert len(refs) == 1 and refs[0].name == "sheet_Rama_final.jpg"
        many = image_gen_mod.collect_refs(
            imgs, ["Rama"] * 5)
        assert len(many) <= image_gen_mod.MAX_REFS
    jid = image_gen_mod.start_job("test", "unit", lambda: [{"i": 1}])
    import time as _t
    for _ in range(100):
        st = image_gen_mod.job_status(jid)
        if st["status"] == "done":
            break
        _t.sleep(0.05)
    assert image_gen_mod.job_status(jid)["status"] == "done"
    assert image_gen_mod.job_status("nope") is None
    print("ok refs capped + job lifecycle")


def _responses_canned(rid):
    import base64
    return {"id": rid, "status": "completed",
            "output": [{"type": "image_generation_call",
                        "result": base64.b64encode(b"fakeimg").decode()}]}


def test_panel_lineage():
    import os
    bodies = []
    real_post = image_gen_mod._post_json
    prev_key = os.getenv("MUSEIMAGES_DIR")
    with tempfile.TemporaryDirectory() as t:
        try:
            (Path(t, ".env")).write_text("MIDJOURNEY_API_KEY=k\n")
            (Path(t, "settings.json")).write_text(json.dumps({}))
            os.environ["MUSEIMAGES_DIR"] = t
            out = Path(t) / "outs"
            imgs = out / "Ch9" / "studio_images"
            imgs.mkdir(parents=True)

            def ok(url, payload, key):
                assert url == "https://api.meta.ai/v1/responses", url
                bodies.append(payload)
                n = len([b for b in bodies])
                return _responses_canned(f"resp_{n}")
            image_gen_mod._post_json = ok

            res = image_gen_mod.generate_sync(
                prompt="Rama at dawn", aspect="2:3",
                file_prefix="sheet_Rama_candidate", dest_dir=imgs,
                kind="sheet", sheet_ref="Rama")
            assert len(res["candidates"]) == 2
            assert res["lineage"]["transport"] == "responses"
            assert res["lineage"]["response_ids"] == {
                "sheet_Rama_candidate_1.jpg": "resp_1",
                "sheet_Rama_candidate_2.jpg": "resp_2"}
            assert "comic-book" in res["lineage"]["prompt"]
            assert "photorealism" in res["lineage"]["prompt"]
            assert bodies[0]["tools"] == [{"type": "image_generation",
                                           "size": "1024x1536"}]
            assert "previous_response_id" not in bodies[0]
            assert bodies[1].get("previous_response_id") is None
            chain = image_gen_mod.read_chain(imgs)
            assert chain["head"] == "resp_2"

            got = image_gen_mod.select_candidate(
                out, "Ch9", "Rama", "sheet_Rama_candidate_1.jpg")
            assert got == "sheet_Rama_final.jpg"
            chain = image_gen_mod.read_chain(imgs)
            assert chain["anchors"]["Rama"]["response_id"] == "resp_1"
            assert chain["head"] == "resp_1"

            bodies.clear()
            res2 = image_gen_mod.generate_sync(
                prompt="Rama walks", aspect="16:9",
                file_prefix="slide_01_candidate", dest_dir=imgs,
                kind="panel",
                cast=[{"name": "Rama", "ref": "Rama"}],
                log={"dir": str(imgs), "slide": 1})
            lin = res2["lineage"]
            assert lin["prev_anchor"] == {"ref": "Rama",
                                          "response_id": "resp_1"}, lin
            assert lin["fallback"] is False
            assert lin["refs"] == ["Rama"]
            assert bodies[0]["previous_response_id"] == "resp_1"
            assert "full-bleed edge-to-edge borderless illustration" in bodies[0]["input"]
            assert "single comic panel" not in bodies[0]["input"]
            logged = json.loads((imgs / "panel_log.json").read_text())
            assert logged[-1]["slide"] == 1
            assert logged[-1]["prev_anchor"]["ref"] == "Rama"
        finally:
            image_gen_mod._post_json = real_post
            if prev_key is None:
                os.environ.pop("MUSEIMAGES_DIR", None)
            else:
                os.environ["MUSEIMAGES_DIR"] = prev_key
    print("ok panel lineage (chaining, style, anchor pick, log)")


def test_panel_file_anchor_and_labeled_fallback():
    import os
    import urllib.error as _urlerror
    real_post = image_gen_mod._post_json
    prev_key = os.getenv("MUSEIMAGES_DIR")
    with tempfile.TemporaryDirectory() as t:
        try:
            (Path(t, ".env")).write_text("MIDJOURNEY_API_KEY=k\n")
            (Path(t, "settings.json")).write_text(json.dumps({}))
            os.environ["MUSEIMAGES_DIR"] = t
            out = Path(t) / "outs"
            imgs = out / "Ch9" / "studio_images"
            imgs.mkdir(parents=True)
            (imgs / "sheet_Sita_final.jpg").write_bytes(b"legacy-bytes")

            seen = []

            def reject_files(url, payload, key):
                seen.append(payload)
                inp = payload.get("input")
                has_image = isinstance(inp, list) and any(
                    part.get("type") == "input_image"
                    for msg in inp if isinstance(msg, dict)
                    for part in msg.get("content", []))
                if has_image:
                    raise _urlerror.HTTPError(url, 400, "bad", {}, None)
                return _responses_canned("resp_t")
            image_gen_mod._post_json = reject_files
            res = image_gen_mod.generate_sync(
                prompt="Sita waits", aspect="16:9",
                file_prefix="slide_03_candidate", dest_dir=imgs,
                kind="panel", cast=[{"name": "Sita", "ref": "Sita"}],
                log={"dir": str(imgs), "slide": 3})
            lin = res["lineage"]
            assert lin["file_attached"] == ["Sita"], lin
            assert lin["fallback"] is True
            assert "anchor rejected" in lin["fallback_reason"]
            first_input = seen[0]["input"]
            assert isinstance(first_input, list), first_input
            assert first_input[0]["role"] == "user"
            kinds = [p["type"] for p in first_input[0]["content"]]
            assert kinds == ["input_text", "input_image"]
        finally:
            image_gen_mod._post_json = real_post
            if prev_key is None:
                os.environ.pop("MUSEIMAGES_DIR", None)
            else:
                os.environ["MUSEIMAGES_DIR"] = prev_key
    print("ok file-attach for legacy finals, labeled fallback on 400")




def _sent_text(payload):
    inp = payload.get("input")
    if isinstance(inp, str):
        return inp
    for msg in inp if isinstance(inp, list) else []:
        if isinstance(msg, dict):
            for part in msg.get("content", []):
                if part.get("type") == "input_text":
                    return part.get("text", "")
    return ""


def test_panel_stale_description_override():
    """Picked finals must beat stale design-time words.

    Regression test for the Ch1 panel miss: the slide prompt still calls
    Narada a 'sage of sixty ... white beard' while the finalized imchat
    shows him young. The attached final plus an explicit override must go
    out on the turn; the text-only fallback retry must not reference
    attachments that are no longer attached.
    """
    import os
    import urllib.error as _urlerror
    real_post = image_gen_mod._post_json
    prev_key = os.getenv("MUSEIMAGES_DIR")
    STALE = ("slender sage of sixty with a shaven head "
             "and short trimmed white beard")
    with tempfile.TemporaryDirectory() as t:
        try:
            (Path(t, ".env")).write_text("MIDJOURNEY_API_KEY=k\n")
            (Path(t, "settings.json")).write_text(json.dumps({}))
            os.environ["MUSEIMAGES_DIR"] = t
            out = Path(t) / "outs"
            imgs = out / "Ch1" / "studio_images"
            imgs.mkdir(parents=True)
            (imgs / "sheet_Narada_final.jpg").write_bytes(b"legacy-bytes")
            seen = []

            def accept(url, payload, key):
                seen.append(payload)
                return _responses_canned(f"resp_{len(seen)}")
            image_gen_mod._post_json = accept
            res = image_gen_mod.generate_sync(
                prompt=f"Valmiki questions Narada, {STALE}", aspect="16:9",
                file_prefix="slide_01_candidate", dest_dir=imgs,
                kind="panel", cast=[{"name": "Narada", "ref": "Narada"}],
                log={"dir": str(imgs), "slide": 1})
            lin = res["lineage"]
            assert lin["file_attached"] == ["Narada"], lin
            assert lin["fallback"] is False
            text = _sent_text(seen[0])
            assert STALE in text
            assert "CHARACTER REFERENCE OVERRIDES" in text, text[-500:]
            tail = text.split("CHARACTER REFERENCE OVERRIDES", 1)[1]
            assert "Narada" in tail and "older draft" in tail, tail[:400]
            assert "Narada" in lin.get("file_override", ""), lin
            assert "CHARACTER REFERENCE OVERRIDES" in (
                lin.get("prompt") or ""), lin

            seen.clear()

            def reject_files(url, payload, key):
                seen.append(payload)
                inp = payload.get("input")
                has_image = isinstance(inp, list) and any(
                    part.get("type") == "input_image"
                    for msg in inp if isinstance(msg, dict)
                    for part in msg.get("content", []))
                if has_image:
                    raise _urlerror.HTTPError(url, 400, "bad", {}, None)
                return _responses_canned("resp_t")
            image_gen_mod._post_json = reject_files
            res2 = image_gen_mod.generate_sync(
                prompt=f"Valmiki questions Narada, {STALE}", aspect="16:9",
                file_prefix="slide_02_candidate", dest_dir=imgs,
                kind="panel", cast=[{"name": "Narada", "ref": "Narada"}],
                log={"dir": str(imgs), "slide": 2})
            assert res2["lineage"]["fallback"] is True
            retry_text = _sent_text(seen[-1])
            assert "CHARACTER REFERENCE OVERRIDES" not in retry_text
        finally:
            image_gen_mod._post_json = real_post
            if prev_key is None:
                os.environ.pop("MUSEIMAGES_DIR", None)
            else:
                os.environ["MUSEIMAGES_DIR"] = prev_key
    print("ok stale descriptions overridden by picked finals")


def _fake_handler():
    import io
    import server as server_mod

    class Harness(server_mod.Handler):
        def __init__(self, method, path, body, headers=None):
            self.command = method
            self.path = path
            self.request_version = "HTTP/1.1"
            self.requestline = f"{method} {path} HTTP/1.1"
            raw = json.dumps(body).encode() if body is not None else b""
            self.headers = {"Content-Length": str(len(raw))}
            if headers:
                self.headers.update(headers)
            self.rfile = io.BytesIO(raw)
            self.wfile = io.BytesIO()
            self.sent_headers = {}
            self._code = None

        def send_response(self, code, message=None):
            self._code = code

        def send_header(self, key, value):
            self.sent_headers[key] = value

        def end_headers(self):
            pass

    return Harness


def test_generate_endpoint_no_500():
    import server as server_mod
    Harness = _fake_handler()
    seen = {}
    real_gen = image_gen_mod.generate_sync

    def stub_gen(**kwargs):
        seen.update(kwargs)
        return {"candidates": [{"candidate_index": 1}],
                "lineage": {"transport": "responses"}}
    image_gen_mod.generate_sync = stub_gen
    try:
        h = Harness("POST", "/api/generate",
                    {"mythology": "mythologies/ramayana_dutt",
                     "chapter": "Book_1_Bala_Kanda_Chapter_1",
                     "target": {"kind": "sheet", "ref": "Valmiki"}})
        h.do_POST()
        assert h._code == 200, h.wfile.getvalue()[:200]
        body = json.loads(h.wfile.getvalue().decode())
        assert body.get("job_id"), body
        assert seen.get("kind") == "sheet"
        assert seen.get("sheet_ref") == "Valmiki"

        h2 = Harness("POST", "/api/generate",
                     {"mythology": "mythologies/ramayana_dutt",
                      "chapter": "Book_1_Bala_Kanda_Chapter_1",
                      "target": {"kind": "panel", "slide": 1}})
        h2.do_POST()
        assert h2._code == 200, h2.wfile.getvalue()[:200]
        body2 = json.loads(h2.wfile.getvalue().decode())
        assert body2.get("job_id"), body2
        assert seen.get("kind") == "panel"
        assert isinstance(seen.get("cast"), list) and seen["cast"], seen
    finally:
        image_gen_mod.generate_sync = real_gen
    print("ok generate endpoint 200s with job ids (no 500)")


def test_studio_image_content_type():
    import server as server_mod
    Harness = _fake_handler()
    h = Harness("GET", "/api/studio-image?mythology=mythologies/ramayana_dutt"
                "&chapter=Book_1_Bala_Kanda_Chapter_1&file=sheet_Valmiki_final.jpg",
                None)
    h.do_GET()
    assert h._code == 200, h._code
    assert h.sent_headers.get("Content-Type") == "image/webp", h.sent_headers
    print("ok studio images served with sniffed content type")



def test_data_url_sniffs_real_bytes():
    with tempfile.TemporaryDirectory() as t:
        webp = Path(t, "a.jpg")
        webp.write_bytes(b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 10)
        assert image_gen_mod._data_url(webp).startswith("data:image/webp;base64,")
        jpeg = Path(t, "b.jpg")
        jpeg.write_bytes(bytes([255, 216, 255, 0]))
        assert image_gen_mod._data_url(jpeg).startswith("data:image/jpeg;base64,")
    print("ok data URLs declare sniffed mediatype, not extension")


def test_fallback_reason_carries_api_body():
    import io
    import os
    import urllib.error as _urlerror
    real_post = image_gen_mod._post_json
    prev_key = os.getenv("MUSEIMAGES_DIR")
    with tempfile.TemporaryDirectory() as t:
        if True:
            (Path(t, ".env")).write_text("MIDJOURNEY_API_KEY=k\n")
            (Path(t, "settings.json")).write_text(json.dumps({}))
            os.environ["MUSEIMAGES_DIR"] = t
            out = Path(t) / "outs"
            imgs = out / "Ch9" / "studio_images"
            imgs.mkdir(parents=True)
            (imgs / "sheet_Sita_final.jpg").write_bytes(b"j")

            def reject(url, payload, key):
                raise _urlerror.HTTPError(
                    url, 400, "Bad Request", {},
                    io.BytesIO(b"{\"error\": \"unsupported image part\"}"))
            image_gen_mod._post_json = reject
            try:
                image_gen_mod.generate_sync(
                    prompt="Sita", aspect="16:9", file_prefix="slide_01",
                    dest_dir=imgs, kind="panel",
                    cast=[{"name": "Sita", "ref": "Sita"}],
                    log={"dir": str(imgs), "slide": 1})
                raise AssertionError("expected failure after fallback also fails")
            except Exception as e:
                assert "unsupported image part" in str(e), str(e)[:200]
        image_gen_mod._post_json = real_post
        if prev_key is None:
            os.environ.pop("MUSEIMAGES_DIR", None)
        else:
            os.environ["MUSEIMAGES_DIR"] = prev_key
    print("ok fallback path surfaces API body on total failure")



def test_turn_body_gate_rejects_before_spend():
    good_str = {"model": "muse-image-1.0", "input": "a sage at dawn",
                "tools": [{"type": "image_generation", "size": "1536x1024"}]}
    good_list = {"model": "muse-image-1.0",
                 "input": [{"role": "user", "content": [
                     {"type": "input_text", "text": "x"},
                     {"type": "input_image", "image_url": "data:,"}]}],
                 "tools": [{"type": "image_generation", "size": "1024x1536"}]}
    image_gen_mod._validate_turn_body(good_str)
    image_gen_mod._validate_turn_body(good_list)
    bad_bodies = [
        dict(good_str, input={"role": "user", "content": []}),
        dict(good_str, input=42),
        dict(good_str, tools=[{"type": "image_generation", "size": "999x999"}]),
        dict(good_str, tools=[]),
        dict(good_str, model=""),
    ]
    for bad in bad_bodies:
        try:
            image_gen_mod._validate_turn_body(bad)
            raise AssertionError(f"gate passed {bad!r}")
        except ValueError:
            pass

    real_post = image_gen_mod._post_json
    import base64
    canned = {"id": "resp_gate", "status": "completed",
              "output": [{"type": "image_generation_call",
                          "result": base64.b64encode(b"img").decode()}]}
    calls = []

    def ok_stub(url, payload, key):
        calls.append(payload)
        return canned
    image_gen_mod._post_json = ok_stub
    try:
        # legitimate traffic the gate must NOT block
        rid, _ = image_gen_mod._turn("k", "https://x", "a sage", "1536x1024",
                                     "resp_prev", [])
        assert rid == "resp_gate"
        assert calls[-1]["previous_response_id"] == "resp_prev"
        assert isinstance(calls[-1]["input"], str)
        with tempfile.TemporaryDirectory() as td:
            f = Path(td, "ref.jpg")
            f.write_bytes(bytes([255, 216, 255, 0]))
            rid2, _ = image_gen_mod._turn("k", "https://x", "a sage",
                                          "1024x1536", None,
                                          [("Sita", str(f))])
            assert rid2 == "resp_gate"
            assert isinstance(calls[-1]["input"], list)
    finally:
        image_gen_mod._post_json = real_post
    print("ok turn gate fails closed before any paid call")


def test_ch3_slides_13_17_prop_support_fix_holds():
    """Ch3 slides 13/17 prop-support fixes must survive: Sugriva muzzle +
    gripped shafts and no arrow contradiction (13), gada laid flat with
    empty folded hands (17), both prompt copies in sync, plus the
    heavy-headed-weapons hardening in the critique skill. A pipeline
    re-run silently clobbers these files, so this test fails loudly if
    that happens. Skips chapter asserts when outputs are absent."""
    root = Path(__file__).resolve().parent.parent
    skill = (root / ".agents/skills/comic-art-critique/SKILL.md").read_text(
        encoding="utf-8")
    assert "Heavy-headed weapons (gada, mace, axe) can never" in skill, \
        "skill hardening missing"
    assert '"planted upright" is not a support for them' in skill, \
        "skill hardening missing"
    assert "blended with human-prince features" in skill, \
        "vanara disambiguation hardening missing"
    assert "reads as the fight being" in skill, \
        "pleader placement hardening missing"
    out = root / "mythologies/ramayana_dutt/outputs/Book_1_Bala_Kanda_Chapter_3"
    if not out.is_dir():
        print("skip ch3 slides 13/17 prop support (no chapter outputs)")
        return
    prompts = json.loads(
        (out / "comic_muse_prompts_Book_1_Bala_Kanda_Chapter_3.json").read_text(
            encoding="utf-8"))
    plan = json.loads(
        (out / "comic_render_plan_Book_1_Bala_Kanda_Chapter_3.json").read_text(
            encoding="utf-8"))
    board = json.loads(
        (out / "comic_storyboard_Book_1_Bala_Kanda_Chapter_3.json").read_text(
            encoding="utf-8"))
    num_to_title = {x["slide"]: x["title"] for x in board
                    if isinstance(x, dict)}
    prom = {num_to_title[x["slide"]]: x["muse_prompt"] for x in prompts
            if x.get("slide") in num_to_title}
    rsl = {num_to_title[x["slide"]]: x for x in plan["slides"]
           if x.get("slide") in num_to_title}
    for t in ("Friendship and Fall", "Bridge to Dharma"):
        assert prom[t] == rsl[t]["muse_prompt"], (t, "copies diverged")
    p13 = prom["Friendship and Fall"]
    assert "furred monkey-face and muzzle" in p13, p13[400:700]
    assert "fully simian" in p13 and "distinct from any human prince" in p13
    assert "frame edge well clear of the fighters" in p13
    assert "recoiling away from the duel" in p13
    assert "both hands raised in pleading" in p13
    assert "mace shaft in his raised right fist" in p13
    assert "long shaft gripped in his raised right fist" in p13, p13[700:1000]
    assert "draws his arrow" not in p13, "arrow contradiction returned"
    assert "bow lowered" in p13 and "no arrow nocked" in p13
    assert "recoiling" in p13 and "guard faltering" in p13, p13[-400:]
    assert "planted upright" not in p13, "vague standee returned"
    p17 = prom["Bridge to Dharma"]
    assert "laid flat on the causeway stones beside him" in p17, p17[-600:]
    assert "both hands folded" in p17 and "holds nothing" in p17
    assert "planted upright" not in p17, "freestanding gada returned"
    assert "no second tail" not in p17, "negated quantity returned"
    assert "exactly one tail" in p17
    print("ok ch3 slides 13/17 prop support fix holds")


def test_gemini_image_provider_sync_and_keys():
    import base64
    import os
    with tempfile.TemporaryDirectory() as t:
        env_p = Path(t) / ".env"
        env_p.write_text("# empty\n", encoding="utf-8")
        old_env = {k: os.environ.get(k) for k in (
            "MYTHOLOGYMUSE_ENV", "GEMINI_API_KEY", "GEMINI_IMAGE_API_KEY",
            "IMAGE_PROVIDER", "GEMINI_IMAGE_MODEL", "GEMINI_IMAGE_SIZE")}
        real_post = image_gen_mod._post_gemini_json
        try:
            os.environ["MYTHOLOGYMUSE_ENV"] = str(env_p)
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_IMAGE_API_KEY", None)
            os.environ["IMAGE_PROVIDER"] = "gemini"
            st0 = image_gen_mod.key_status()
            assert st0["configured"] is False and st0["provider"] == "gemini", st0

            env_p.write_text(
                "GEMINI_TTS_API_KEY=audio-only-key\n"
                "GEMINI_IMAGE_API_KEY=your_gemini_image_api_key_here\n",
                encoding="utf-8",
            )
            st_iso = image_gen_mod.key_status()
            assert st_iso["configured"] is False and st_iso["provider"] == "gemini", st_iso

            env_p.write_text(
                "GEMINI_TTS_API_KEY=audio-only-key\n"
                "GEMINI_IMAGE_API_KEY=fake-gemini-secret-xyz\n"
                "GEMINI_IMAGE_MODEL=gemini-3.1-flash-image\n"
                "GEMINI_IMAGE_SIZE=1K\n",
                encoding="utf-8",
            )
            st1 = image_gen_mod.key_status()
            assert st1["configured"] is True and st1["provider"] == "gemini", st1
            assert st1["endpoint_host"] == "generativelanguage.googleapis.com", st1
            assert "fake-gemini-secret" not in json.dumps(st1)

            imgs = Path(t) / "studio_images"
            imgs.mkdir()
            ref_bytes = b"\xff\xd8\xff\xe0dummyjpeg"
            (imgs / "sheet_Rama_final.jpg").write_bytes(ref_bytes)

            seen_calls = []

            def fake_post(url, payload, api_key, timeout=300):
                seen_calls.append((url, payload))
                out_b64 = base64.b64encode(b"\xff\xd8\xff\xe0outjpeg").decode("ascii")
                return {
                    "candidates": [{
                        "content": {
                            "parts": [{"inlineData": {"mimeType": "image/jpeg", "data": out_b64}}]
                        }
                    }]
                }

            image_gen_mod._post_gemini_json = fake_post
            res = image_gen_mod.generate_sync(
                prompt="Rama draws his bow at dawn",
                aspect="16:9",
                file_prefix="slide_01_candidate",
                dest_dir=imgs,
                kind="panel",
                cast=[{"name": "Rama", "ref": "Rama"}],
                candidates=1,
                log={"slide": 1},
                provider="gemini",
            )
            assert len(res["candidates"]) == 1
            assert Path(res["candidates"][0]["image_path"]).is_file()
            assert seen_calls[0][0].endswith("/models/gemini-3.1-flash-image:generateContent")
            parts = seen_calls[0][1]["contents"][0]["parts"]
            assert any("inlineData" in p for p in parts), parts
            gcfg = seen_calls[0][1]["generationConfig"]
            assert gcfg["responseModalities"] == ["IMAGE"]
            assert gcfg["imageConfig"] == {"aspectRatio": "16:9", "imageSize": "1K"}
            assert res["lineage"]["provider"] == "gemini"
            assert res["lineage"]["refs"] == ["Rama"]
            log_rows = json.loads((imgs / "panel_log.json").read_text())
            assert log_rows[-1]["provider"] == "gemini" and log_rows[-1]["slide"] == 1
            # Second sync generation allocates candidate_2 without overwriting candidate_1
            res2 = image_gen_mod.generate_sync(
                prompt="Rama draws his bow at dusk",
                aspect="16:9",
                file_prefix="slide_01_candidate",
                dest_dir=imgs,
                kind="panel",
                cast=[{"name": "Rama", "ref": "Rama"}],
                candidates=1,
                log={"slide": 1},
                provider="gemini",
            )
            assert res2["candidates"][0]["candidate_index"] == 2
            assert Path(res2["candidates"][0]["image_path"]).name == "slide_01_candidate_2.jpg"
            assert (imgs / "slide_01_candidate_1.jpg").is_file()
            assert (imgs / "slide_01_candidate_2.jpg").is_file()
        finally:
            image_gen_mod._post_gemini_json = real_post
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    print("ok gemini image provider keys, ref inlineData, generateContent, and panel log")


def test_narration_bundle_split_and_audio():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        d = out / "Ch9"
        d.mkdir()
        nar = [{
            "character": "Kavya",
            "voice": "Hindi (Female)",
            "text": "राम की कथा। <narrative>",
            "text_en": "Rama's story begins here. <narrative>",
        }]
        disc = [{
            "character": "Kavya",
            "voice": "Hindi (Female)",
            "text": "प्रश्न क्यों? <formal>",
            "text_en": "Why this question? <formal>",
        }]
        (d / "narration_Ch9.json").write_text(json.dumps(nar), encoding="utf-8")
        (d / "discussion_Ch9.json").write_text(json.dumps(disc), encoding="utf-8")
        (d / "script_Ch9.json").write_text(json.dumps(nar + disc), encoding="utf-8")
        (d / "audio_manifest_Ch9.json").write_text(json.dumps({
            "chunks": [{"index": 1, "en": {"duration_s": 12.5}, "hi": {"duration_s": 13.0}}]
        }), encoding="utf-8")
        (d / "av_mapping_Ch9.json").write_text(json.dumps({
            "chunks": [
                {"chunk": 1, "kind": "narration", "slides": [1, 2]},
                {"chunk": 2, "kind": "discussion", "slides": [3], "audio": {"en": {"duration_s": 9.2}}},
            ]
        }), encoding="utf-8")
        (d / "narration_qa_Ch9.md").write_text("- Good.\nAPPROVED\n", encoding="utf-8")
        (d / "discussion_qa_Ch9.md").write_text("- Fix.\nREJECTED\n", encoding="utf-8")
        (d / "audio_en").mkdir()
        (d / "audio_hi").mkdir()
        (d / "audio_en" / "chunk_001.wav").write_bytes(b"RIFF1234WAVE")
        (d / "audio_hi" / "chunk_001.wav").write_bytes(b"RIFF5678WAVE")
        (d / "audio_track_Ch9_en.wav").write_bytes(b"RIFFFULLWAVE")

        b = bundle_mod.chapter_bundle(out, "Ch9")
        assert b["counts"] == {"board": 0, "prompts": 0, "hindi": 0, "roster": 0}, b["counts"]
        nb = b["narration"]
        assert nb["total"] == 2, nb
        assert nb["narration_count"] == 1 and nb["discussion_count"] == 1, nb
        assert nb["qa_narration"] == "APPROVED"
        assert nb["qa_discussion"] == "REJECTED"
        assert nb["track_en"] == "audio_track_Ch9_en.wav"
        assert nb["track_hi"] == ""
        assert nb["audio_en_count"] == 1 and nb["audio_hi_count"] == 1

        s0, s1 = nb["segments"]
        assert s0["section"] == "narration" and s0["emotion"] == "narrative"
        assert s0["english"] == "Rama's story begins here."
        assert s0["hindi"] == "राम की कथा।"
        assert s0["slides"] == [1, 2]
        assert s0["audio_en"] == "audio_en/chunk_001.wav"
        assert s0["audio_hi"] == "audio_hi/chunk_001.wav"
        assert s0["duration_en_s"] == 12.5 and s0["duration_hi_s"] == 13.0

        assert s1["section"] == "discussion" and s1["emotion"] == "formal"
        assert s1["slides"] == [3]
        assert s1["duration_en_s"] == 9.2 and s1["duration_hi_s"] is None
        assert s1["audio_en"] == "" and s1["audio_hi"] == ""
    print("ok narration bundle splits story/reflection, strips tags, resolves audio + QA")


def test_narration_bundle_txt_fallback():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        d = out / "Ch9"
        d.mkdir()
        (d / "english_narration_Ch9.txt").write_text("First line.\n\nSecond line.\n", encoding="utf-8")
        (d / "hindi_narration_Ch9.txt").write_text("पहली पंक्ति।\nदूसरी पंक्ति।\n", encoding="utf-8")
        b = bundle_mod.chapter_bundle(out, "Ch9")
        nb = b["narration"]
        assert nb["total"] == 2, nb
        assert nb["narration_count"] == 2 and nb["discussion_count"] == 0
        assert nb["segments"][0]["english"] == "First line."
        assert nb["segments"][0]["hindi"] == "पहली पंक्ति।"
        assert nb["segments"][1]["english"] == "Second line."
        assert nb["segments"][1]["audio_en"] == "" and nb["segments"][1]["audio_hi"] == ""
    print("ok narration bundle falls back to flat EN/HI txt lines")


def test_studio_audio_endpoint_and_security():
    import server as server_mod
    Harness = _fake_handler()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        ch = root / "mythologies" / "test_myth" / "outputs" / "Ch9"
        (ch / "audio_en").mkdir(parents=True)
        wav_bytes = b"RIFF0000WAVE"
        (ch / "audio_en" / "chunk_001.wav").write_bytes(wav_bytes)
        (ch / "audio_track_Ch9_en.wav").write_bytes(b"RIFFTRACK")
        (ch / "script_Ch9.json").write_text("[]", encoding="utf-8")
        (ch.parent / "secret.txt").write_text("nope", encoding="utf-8")

        orig_root = server_mod.PROJECT_ROOT
        server_mod.PROJECT_ROOT = root
        try:
            q = "mythology=mythologies/test_myth&chapter=Ch9"
            h_ok = Harness("GET", f"/api/studio-audio?{q}&file=audio_en/chunk_001.wav", None)
            h_ok.do_GET()
            assert h_ok._code == 200, h_ok._code
            assert h_ok.sent_headers.get("Content-Type") == "audio/wav"
            assert h_ok.sent_headers.get("Accept-Ranges") == "bytes"
            assert h_ok.wfile.getvalue() == wav_bytes

            h_trk = Harness("GET", f"/api/studio-audio?{q}&file=audio_track_Ch9_en.wav", None)
            h_trk.do_GET()
            assert h_trk._code == 200 and h_trk.wfile.getvalue() == b"RIFFTRACK"

            h_rng = Harness(
                "GET", f"/api/studio-audio?{q}&file=audio_en/chunk_001.wav", None,
                headers={"Range": "bytes=0-3"},
            )
            h_rng.do_GET()
            assert h_rng._code == 206, h_rng._code
            assert h_rng.sent_headers.get("Content-Range") == f"bytes 0-3/{len(wav_bytes)}"
            assert h_rng.wfile.getvalue() == b"RIFF"

            h_bad_rng = Harness(
                "GET", f"/api/studio-audio?{q}&file=audio_en/chunk_001.wav", None,
                headers={"Range": "bytes=999999-"},
            )
            h_bad_rng.do_GET()
            assert h_bad_rng._code == 416, h_bad_rng._code
            assert h_bad_rng.sent_headers.get("Content-Range") == f"bytes */{len(wav_bytes)}"

            for bad in (
                f"/api/studio-audio?{q}&file=../secret.txt",
                f"/api/studio-audio?{q}&file=script_Ch9.json",
                "/api/studio-audio?mythology=mythologies/test_myth&chapter=UnknownCh&file=audio_en/chunk_001.wav",
            ):
                hb = Harness("GET", bad, None)
                hb.do_GET()
                assert hb._code == 404, (bad, hb._code)
        finally:
            server_mod.PROJECT_ROOT = orig_root
    print("ok studio audio endpoint serves WAV + Range and rejects non-allowlisted paths")


def test_narration_real_chapter_bundle():
    root = Path(__file__).resolve().parent.parent
    out = root / "mythologies/ramayana_dutt/outputs"
    chapter = "Book_1_Bala_Kanda_Chapter_1"
    if not (out / chapter).is_dir():
        print("skip narration real chapter bundle (no chapter outputs)")
        return
    b = bundle_mod.chapter_bundle(out, chapter)
    nb = b["narration"]
    assert nb["total"] == 25, nb["total"]
    assert nb["narration_count"] == 20 and nb["discussion_count"] == 5, nb
    s0 = nb["segments"][0]
    assert s0["emotion"] == "narrative", s0
    assert "<narrative>" not in s0["english"] and "<narrative>" not in s0["hindi"]
    assert s0["audio_en"] == "audio_en/chunk_001.wav"
    assert s0["audio_hi"] == "audio_hi/chunk_001.wav"
    print("ok narration real Ch1 bundle loads 20+5 segments with audio")


def test_scene_ref_background_plate_lock_and_gemini_labels():
    import server as server_mod
    import sys as _sys
    tools_dir = str(Path(__file__).resolve().parent.parent / "tools")
    if tools_dir not in _sys.path:
        _sys.path.insert(0, tools_dir)
    import gemini_image_batch as gib

    with tempfile.TemporaryDirectory() as t:
        out = Path(t)
        ch = out / "ChTest"
        imgs = ch / "studio_images"
        imgs.mkdir(parents=True)
        # Minimal valid JPEG/PNG bytes for sniff_mime
        fake_jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 16
        (imgs / "sheet_Ashram_final.jpg").write_bytes(fake_jpg)
        (imgs / "sheet_Valmiki_final.jpg").write_bytes(fake_jpg)
        roster = [
            {"name": "Ashram", "kind": "scene", "flow_ref": "Ashram", "image_prompt": "Ashram establishing"},
            {"name": "Valmiki", "kind": "character", "flow_ref": "Valmiki", "image_prompt": "Valmiki sheet"},
        ]
        subjects = [
            {"name": "Valmiki", "kind": "character"},
            {"name": "Ashram", "kind": "scene"},
        ]
        _write_ch9_plan(out, "ChTest", roster, subjects, prompt="Valmiki sits in the ashram courtyard.")

        h = server_mod.Handler.__new__(server_mod.Handler)
        resolved = h._resolve_target(out, "ChTest", {"kind": "panel", "slide": 1})
        assert resolved["cast"][0] == {"name": "Ashram", "ref": "Ashram", "kind": "scene"}, resolved["cast"]
        assert resolved["cast"][1] == {"name": "Valmiki", "ref": "Valmiki", "kind": "character"}, resolved["cast"]

        sent_text, refs, override = image_gen_mod.compose_prompt_and_refs(
            prompt=resolved["prompt"],
            kind="panel",
            style_which="comics",
            extra="",
            images=imgs,
            cast=resolved["cast"],
        )
        assert "BACKGROUND / SCENE REFERENCE LOCK" in override, override
        assert "FIXED BACKGROUND PLATE" in override, override
        assert "CHARACTER REFERENCE OVERRIDES" in override, override
        char_block = override.split("CHARACTER REFERENCE OVERRIDES", 1)[1]
        assert "Valmiki" in char_block and "Ashram" not in char_block, char_block
        assert "Pose and handheld props follow the panel prompt" in char_block, char_block
        scene_block = override.split("CHARACTER REFERENCE OVERRIDES", 1)[0]
        assert "Ashram" in scene_block and "Valmiki" not in scene_block, scene_block

        rk = image_gen_mod.ref_kinds_from_cast(resolved["cast"])
        req_inline = image_gen_mod.build_gemini_request(
            text=sent_text, aspect="16:9", model="gemini-3.1-flash-image",
            inline_refs=refs, ref_kinds=rk,
        )
        part_texts = [p["text"] for p in req_inline["contents"][0]["parts"] if "text" in p]
        assert any("Reference scene / background plate for Ashram" in pt for pt in part_texts), part_texts
        assert any("Reference sheet for Valmiki" in pt for pt in part_texts), part_texts

        items, fatals, unique_refs = gib.build_batch_plan(
            out, "ChTest", [{"kind": "panel", "slide": 1}],
            count=1, model="gemini-3.1-flash-image", image_size="1K",
        )
        assert not fatals and len(items) == 1, (fatals, items)
        assert items[0]["ref_kinds"]["Ashram"] == "scene"
        assert items[0]["ref_kinds"]["Valmiki"] == "character"
        uploaded = {k: (f"https://files/{i}", "image/jpeg") for i, k in enumerate(sorted(unique_refs))}
        jsonl = gib.build_jsonl_lines(items, uploaded)
        row = json.loads(jsonl.splitlines()[0])
        b_texts = [p["text"] for p in row["request"]["contents"][0]["parts"] if "text" in p]
        assert any("Reference scene / background plate for Ashram" in pt for pt in b_texts), b_texts
        assert any("Reference sheet for Valmiki" in pt for pt in b_texts), b_texts
    print("ok scene ref gets background-plate lock + scene label across sync and batch")


def test_critique_packet_includes_place_and_prev_same_location():
    import subprocess
    root = Path(__file__).resolve().parent.parent
    bench = root / "mythologies/ramayana_dutt_agy_bench/outputs/Book_1_Bala_Kanda_Chapter_2"
    if not bench.is_dir():
        print("skip critique packet continuity check (no bench Ch2)")
        return
    with tempfile.TemporaryDirectory() as td:
        out_pkt = Path(td) / "pkt.json"
        rc = subprocess.run(
            [
                "python3", str(root / "tools/critique_packet.py"),
                "--mythology", "mythologies/ramayana_dutt_agy_bench",
                "--chapter", "Book_1_Bala_Kanda_Chapter_2",
                "--slide", "11",
                "--thumb-dir", td,
                "--out", str(out_pkt),
            ],
            capture_output=True, text=True, check=False,
        )
        assert rc.returncode == 0, rc.stdout + rc.stderr
        pkt = json.loads(out_pkt.read_text(encoding="utf-8"))
        assert pkt.get("place_sheet_final", "").endswith("sheet_ValmikiSHermitage_final.jpg"), pkt
        assert pkt.get("prev_same_location_slide") == 10, pkt
        assert pkt.get("prev_same_location_image", "").endswith("slide_10_final.jpg"), pkt
    print("ok critique packet surfaces place_sheet_final + prev_same_location_image")


def test_default_mythology_and_chapter_refresh():
    import server as server_mod
    Harness = _fake_handler()
    assert server_mod.DEFAULT_MYTHOLOGY == "mythologies/ramayana_dutt_agy_bench"
    h = Harness("GET", "/api/chapters", None)
    h.do_GET()
    assert h._code == 200, h._code
    body = json.loads(h.wfile.getvalue().decode())
    assert body["mythology"] == "mythologies/ramayana_dutt_agy_bench", body
    html_src = (STUDIO / "static" / "index.html").read_text(encoding="utf-8")
    assert 'value="mythologies/ramayana_dutt_agy_bench"' in html_src
    js_src = (STUDIO / "static" / "app.js").read_text(encoding="utf-8")
    assert '$("myth").onchange = syncAndLoad;' in js_src
    assert '$("load").onclick = syncAndLoad;' in js_src
    print("ok default mythology is agy_bench and UI refreshes chapters on change/load")


def test_compact_file_override_and_edit_base_request():
    import image_gen as image_gen_mod
    override = image_gen_mod._file_override([
        ("ValmikiSHermitage", "scene"),
        ("Valmiki", "character"),
        ("Kusha", "character"),
        ("Lava", "character"),
        ("Rama", "character"),
    ])
    assert len(override) < 950, f"override too long ({len(override)} chars): {override}"
    assert "BACKGROUND / SCENE REFERENCE LOCK" in override, override
    assert "FIXED BACKGROUND PLATE" in override, override
    assert "CHARACTER REFERENCE OVERRIDES" in override, override
    scene_block, char_block = override.split("CHARACTER REFERENCE OVERRIDES", 1)
    assert "ValmikiSHermitage" in scene_block and "Valmiki," not in scene_block, scene_block
    for nm in ("Valmiki", "Kusha", "Lava", "Rama"):
        assert nm in char_block, char_block
    assert "ValmikiSHermitage" not in char_block, char_block
    assert "Pose and handheld props follow the panel prompt" in char_block, char_block

    with tempfile.TemporaryDirectory() as td:
        base_img = Path(td) / "slide_06_candidate_5.jpg"
        ref_img = Path(td) / "sheet_Kusha_final.jpg"
        base_img.write_bytes(b"\xff\xd8\xff\xe0base")
        ref_img.write_bytes(b"\xff\xd8\xff\xe0ref")
        req_in = image_gen_mod.build_gemini_request(
            text="Surgical fix",
            aspect="16:9",
            model="gemini-3.1-flash-image",
            inline_refs=[("Kusha", ref_img)],
            ref_kinds={"Kusha": "character"},
            edit_base_inline=("slide_06_candidate_5.jpg", base_img),
        )
        p_in = req_in["contents"][0]["parts"]
        assert "Base candidate image to edit (slide_06_candidate_5.jpg)" in p_in[1]["text"], p_in
        assert "inlineData" in p_in[2], p_in[2]
        assert "Reference sheet for Kusha" in p_in[3]["text"], p_in

        req_uri = image_gen_mod.build_gemini_request(
            text="Surgical fix",
            aspect="16:9",
            model="gemini-3.1-flash-image",
            file_uri_refs=[("Kusha", "https://files/kusha", "image/jpeg")],
            ref_kinds={"Kusha": "character"},
            edit_base_file_uri=("slide_06_candidate_5.jpg", "https://files/base", "image/jpeg"),
        )
        p_uri = req_uri["contents"][0]["parts"]
        assert "Base candidate image to edit (slide_06_candidate_5.jpg)" in p_uri[1]["text"], p_uri
        assert p_uri[2]["fileData"]["fileUri"] == "https://files/base", p_uri[2]
        assert "Reference sheet for Kusha" in p_uri[3]["text"], p_uri
    print("ok compact _file_override (<950 chars for 4 chars+scene) + edit_base request ordering")


def test_critique_packet_surfaces_sheet_facts_and_char_thumbs():
    import contextlib
    import io
    from PIL import Image
    root = Path(__file__).resolve().parent.parent
    tools_dir = str(root / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import critique_packet as cp_mod

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        myth = tdir / "myth"
        out = myth / "outputs"
        ch = "ChFactsTest"
        cdir = out / ch
        imgs = cdir / "studio_images"
        imgs.mkdir(parents=True)

        def _mk_jpg(p: Path, color: tuple[int, int, int]) -> None:
            Image.new("RGB", (64, 64), color).save(p, "JPEG")

        _mk_jpg(imgs / "sheet_Ashram_final.jpg", (40, 120, 40))
        _mk_jpg(imgs / "sheet_ValmikiSeated_final.jpg", (180, 120, 60))
        _mk_jpg(imgs / "slide_01_candidate_1.jpg", (100, 100, 180))

        (out / "sheet_verdicts.json").write_text(json.dumps({
            "entities": {
                "Ashram": {
                    "verdict": "PASS",
                    "facts": {"camera": "eye-level courtyard", "landmarks": "huts left, fire center, banyan right"},
                },
                "ValmikiSeated": {
                    "verdict": "PASS",
                    "facts": {"pose": "seated", "held_props": "none"},
                },
            }
        }), encoding="utf-8")
        (cdir / f"comic_storyboard_{ch}.json").write_text(json.dumps([{
            "slide": 1, "slide_label": "Slide01 - Seated",
            "characters": ["Valmiki"], "location": "Ashram",
            "on_slide_text": "Valmiki meditates.",
        }]), encoding="utf-8")
        (cdir / f"comic_storyboard_hindi_{ch}.json").write_text(json.dumps([{
            "slide": 1, "on_slide_text": "वाल्मीकि ध्यान करते हैं।",
        }]), encoding="utf-8")
        (cdir / f"comic_muse_prompts_{ch}.json").write_text(json.dumps([{
            "slide": 1, "muse_prompt": "Valmiki sits peacefully in the courtyard.",
        }]), encoding="utf-8")
        (cdir / f"comic_render_plan_{ch}.json").write_text(json.dumps({
            "roster": [
                {"name": "Ashram", "kind": "scene", "flow_ref": "Ashram", "image_prompt": "Ashram sheet"},
                {"name": "Valmiki", "kind": "character", "flow_ref": "Valmiki", "image_prompt": "Valmiki standing"},
                {"name": "Valmiki (Seated)", "kind": "character", "flow_ref": "ValmikiSeated", "image_prompt": "Valmiki seated"},
            ],
            "slides": [{
                "slide": 1,
                "muse_prompt": "Valmiki sits peacefully in the courtyard.",
                "subjects": [
                    {"name": "Ashram", "kind": "scene", "ref": "Ashram"},
                    {"name": "Valmiki", "kind": "character", "ref": "Valmiki", "sheet": "ValmikiSeated"},
                ],
            }],
        }), encoding="utf-8")

        orig_resolve = cp_mod.resolve_mythology
        try:
            cp_mod.resolve_mythology = lambda m: (myth, out)
            out_pkt = tdir / "slide1.json"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cp_mod.main([
                    "--mythology", "myth",
                    "--chapter", ch, "--slide", "1",
                    "--thumb-dir", str(tdir / "thumbs"),
                    "--out", str(out_pkt),
                ])
            assert rc == 0, rc
            pkt = json.loads(out_pkt.read_text(encoding="utf-8"))
            assert pkt.get("staged_sheet_facts", {}).get("ValmikiSeated") == {"pose": "seated", "held_props": "none"}, pkt
            assert pkt.get("staged_sheet_facts", {}).get("Ashram", {}).get("camera") == "eye-level courtyard", pkt
            vthumb = pkt.get("staged_character_thumbnails", {}).get("ValmikiSeated")
            assert vthumb and Path(vthumb).is_file(), pkt

            sheet_pkt = tdir / "sheet.json"
            with contextlib.redirect_stdout(io.StringIO()):
                rc2 = cp_mod.main([
                    "--mythology", "myth",
                    "--chapter", ch, "--sheet", "ValmikiSeated",
                    "--candidate", str(imgs / "sheet_ValmikiSeated_final.jpg"),
                    "--thumb-dir", str(tdir / "thumbs"),
                    "--out", str(sheet_pkt),
                ])
            assert rc2 == 0, rc2
            spkt = json.loads(sheet_pkt.read_text(encoding="utf-8"))
            assert spkt.get("sheet_facts") == {"pose": "seated", "held_props": "none"}, spkt
        finally:
            cp_mod.resolve_mythology = orig_resolve
    print("ok critique_packet surfaces staged_sheet_facts + staged_character_thumbnails + sheet_facts")


if __name__ == "__main__":
    import os as _os
    _os.environ["IMAGE_PROVIDER"] = "meta"
    test_review_roundtrip()
    test_bundle_assembly()
    test_mock_deterministic()
    test_key_loading()
    test_prompt_building()
    test_refs_and_jobs()
    test_subject_ref_resolution()
    test_shared_sheet_final_visible_across_chapters()
    test_subject_sheet_override_selects_variant()
    test_junk_subject_not_generatable()
    test_panel_candidates_resurface()
    test_sheet_resolve_errors()
    test_panel_select_validation()
    test_panel_final_resurfaces()
    test_panel_select_endpoint_routes()
    test_ch1_hand_corrections_hold()
    test_ch1_staging_rubric_holds()
    test_ch3_exile_crown_fix_holds()
    test_panel_cast_scene_first()
    test_panel_aspect_always_169()
    test_partition_refs_attaches_all()
    test_single_candidate_round()
    test_production_filenames_resurface()
    test_select_validation()
    test_panel_lineage()
    test_panel_file_anchor_and_labeled_fallback()
    test_panel_stale_description_override()
    test_generate_endpoint_no_500()
    test_studio_image_content_type()
    test_data_url_sniffs_real_bytes()
    test_fallback_reason_carries_api_body()
    test_turn_body_gate_rejects_before_spend()
    test_ch3_slides_13_17_prop_support_fix_holds()
    test_gemini_image_provider_sync_and_keys()
    test_narration_bundle_split_and_audio()
    test_narration_bundle_txt_fallback()
    test_studio_audio_endpoint_and_security()
    test_narration_real_chapter_bundle()
    test_scene_ref_background_plate_lock_and_gemini_labels()
    test_critique_packet_includes_place_and_prev_same_location()
    test_default_mythology_and_chapter_refresh()
    test_compact_file_override_and_edit_base_request()
    test_critique_packet_surfaces_sheet_facts_and_char_thumbs()
    print("studio tests: 43/43 PASS")
