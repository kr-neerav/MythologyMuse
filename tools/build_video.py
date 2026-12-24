#!/usr/bin/env python3
"""MythologyMuse — video build stage (explicit trigger; outside run_chapter).

Reads a chapter's ``av_mapping_<chapter>.json`` (script segment -> slide
images) plus the per-language TTS WAVs from ``generate_audio_gemini.py``
(``audio_<lang>/chunk_*.wav``) and assembles one MP4 per language with the
system ffmpeg binary (stdlib subprocess only — no new dependencies).

Timing rule: each audio chunk sets the hold duration, and a chunk carrying
several images splits its time by the mapping's panel shares (even split
in v1), so every mapped slide stays on screen (the av-map guarantee that
each slide is used exactly once is kept on screen, never cut). Every
segment carries its cue on the timeline (``start_s``/``end_s`` seconds)
plus the image prompt behind the still (``muse_prompt``), so the manifest
reads as a cue sheet: which slide is up when, and what is in it. Motion comes from ``--motion`` and the join from ``--transition`` (see
--help; default is a calm Ken Burns drift — cosine-eased pull-outs and low
pans with headroom-safe framing, tapered sway, holds over 10s renewed into
fresh shots, discussion shots held still — joined by locally-compensated
cross-dissolves so audio and picture stay locked across the whole chapter).

Reads (under <mythology>/outputs/<chapter>/):
    av_mapping_<chapter>.json
    audio_<lang>/chunk_*.wav (+ audio_manifest_<chapter>.json when present)
    studio_images/slide_*_final.jpg
Writes:
    video_<chapter>_<lang>.mp4
    video_manifest_<chapter>.json  (per-lang segments, motion, durations, cmd)

Usage:
    python3 tools/build_video.py --chapter Book_1_Bala_Kanda_Chapter_1 --dry-run
    python3 tools/build_video.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang hi
    python3 tools/build_video.py --chapter Book_1_Bala_Kanda_Chapter_1 --lang both --motion static --transition cut

Exit codes (match the stage contract):
    0  success (every requested language has an MP4)
    1  ffmpeg failed (best-effort output kept, error on stderr)
    2  bad invocation / missing inputs
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_client import assert_inside, resolve_mythology_root  # noqa: E402

FPS_DEFAULT = 30
SIZE_DEFAULT = (1920, 1080)
SHORTS_SIZE_DEFAULT = (1080, 1920)
SHORTS_LAYOUTS = ("card", "crop")
SHORTS_LAYOUT_DEFAULT = "card"
XFADE_DEFAULT_S = 0.5
# zoompan drifts smoothly only from an oversized plate (downsampled to --size).
PLATE_W, PLATE_H = 3840, 2160
# Upper-biased vertical crop anchor (0.22 instead of 0.50 center) so 3:2 art
# cropped to 16:9 keeps character headroom instead of slicing off crowns/hair.
HEADROOM_CROP_Y = 0.22
# Music bed loudness reference (matches meditation_impromptu_01 at -23.3 LUFS
# so --music-db -14 yields ~-37.5 LUFS under -15 LUFS speech across all beds).
MUSIC_REF_LUFS = -23.5
# Equal-power overlap when seamlessly looping short beds (e.g. ~30s Lyria clips).
MUSIC_LOOP_FADE_S = 3.0
# Default reflection mood + crossfade window when transitioning from Narration -> Discussion.
MUSIC_REFLECTION_MOOD = "reflection_calm"
MUSIC_MOOD_XFADE_S = 4.0
# Sidechain ducking defaults: ~5.0 dB gain reduction while Kavya speaks (-15 LUFS),
# holding steady over micro-gaps and swelling gently during 0.6s+ pauses.
DUCK_THRESHOLD = 0.03
DUCK_RATIO = 2.0
DUCK_ATTACK_MS = 80.0
DUCK_RELEASE_MS = 650.0
DUCK_KNEE = 2.8
# Only split a hold when it clears MAX_SHOT_S * SPLIT_HYSTERESIS (~10s), so an
# 8.5s establishing beat does not fracture into two short 4s cuts.
MAX_SHOT_S = 8.0
SPLIT_HYSTERESIS = 1.25
GRAIN_DEFAULT = 0

MOTIONS = ("kenburns", "static", "cinematic")
TRANSITIONS = ("xfade", "cut")
CLIP_LOOPS = ("xfade", "pingpong", "raw")
CLIP_LOOP_DEFAULT = "xfade"
CLIP_LOOP_FADE_DEFAULT_S = 0.75
MIN_VARIATION_SHOT_S = 2.5
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm")


def _unique_tmp(path: Path) -> Path:
    """Return a unique sibling temp path keeping the target's extension (e.g. .mp4/.wav/.json)."""
    return path.with_name(f".{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp{path.suffix}")


def parse_size(text: str) -> tuple[int, int]:
    try:
        w, h = text.lower().split("x")
        w_i, h_i = int(w), int(h)
    except ValueError:
        raise SystemExit(f"bad --size {text!r} (expected WxH, e.g. 1920x1080)")
    if w_i < 160 or h_i < 160 or w_i > 7680 or h_i > 4320:
        raise SystemExit(f"bad --size {text!r} (sane range 160..7680)")
    return w_i, h_i


def wav_duration_s(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate() or 24000
        return w.getnframes() / float(rate)


def frames_for(duration_s: float, fps: int) -> int:
    return max(2, round(duration_s * fps))


def allocate_frames(durs: list[float], fps: int) -> list[int]:
    """Convert durations to integer frame counts with zero cumulative drift."""
    counts: list[int] = []
    acc_s = 0.0
    acc_f = 0
    for d in durs:
        acc_s += d
        target_f = max(acc_f + 2, round(acc_s * fps))
        counts.append(target_f - acc_f)
        acc_f = target_f
    return counts


def quantize_fade(fade_s: float, fps: int) -> float:
    """Snap dissolve length to an exact integer frame count."""
    if fade_s <= 0.0:
        return 0.0
    return round(round(fade_s * fps) / float(fps), 6)


def split_durations(chunk_s: float, n_images: int) -> list[float]:
    """Even split of one audio chunk over its images (order preserved)."""
    if n_images <= 0:
        return []
    each = chunk_s / n_images
    return [each] * n_images


def clamp_xfade(want_s: float, seg_durs: list[float]) -> float:
    """Keep a dissolve shorter than the segments it overlaps."""
    if len(seg_durs) < 2 or not seg_durs:
        return 0.0
    return max(0.0, min(want_s, 0.4 * min(seg_durs)))


def xfade_offsets(seg_durs: list[float], fade_s: float) -> list[float]:
    """Cumulative xfade offsets: o_1 = d_0 - t, o_k = o_{k-1} + d_k - t."""
    offsets: list[float] = []
    acc = seg_durs[0] if seg_durs else 0.0
    for d in seg_durs[1:]:
        offsets.append(acc - fade_s)
        acc = acc - fade_s + d
    return offsets


def _scale_crop(width: int, height: int) -> str:
    """Scale to cover WxH in BT.709 TV range and crop with headroom bias."""
    return (
        f"scale={width}:{height}:flags=lanczos:force_original_aspect_ratio=increase:"
        f"out_color_matrix=bt709:out_range=tv,"
        f"crop={width}:{height}:(iw-ow)/2:(ih-oh)*{HEADROOM_CROP_Y}"
    )


def _bookend_fades(vdur: float) -> str:
    """Gentle fade-in from black and fade-out to black on clips >= 3s."""
    if vdur < 3.0:
        return ""
    fin = min(0.8, round(vdur * 0.12, 3))
    fout = min(1.0, round(vdur * 0.15, 3))
    fout_st = round(max(fin, vdur - fout), 3)
    return f",fade=t=in:st=0:d={fin:.3f},fade=t=out:st={fout_st:.3f}:d={fout:.3f}"


def _bt709_vui() -> str:
    """Tag output frames explicitly as BT.709 TV-range for HD players/YouTube."""
    return (
        "format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )


def kenburns_exprs(i: int, frames: int) -> tuple[str, str, str]:
    """Calm eased drift per shot: pull-out, pan left, pan right, plus tapered sway.

    No push-ins: tightening the frame crops characters out, while a pull-out
    only ever reveals. Cosine easing avoids abrupt starts/stops, a sin(PI*on/f)
    envelope tapers sway to zero at shot endpoints so motion never stalls on
    frame bounds, and an upper-biased Y anchor (0.25) preserves headroom.
    """
    f = max(frames, 2)
    p = f"(0.5*(1-cos(PI*on/{f})))"
    env = f"sin(PI*on/{f})"
    sway_x = f"(10*{env}*sin(2*PI*on/200))"
    sway_y = f"(6*{env}*cos(2*PI*on/260))"
    cx = "iw/2-(iw/zoom/2)"
    cy = "(ih-ih/zoom)*0.25"
    if i % 3 == 0:  # pull out 1.15 -> 1.0, centered (reveals, never crops)
        return (f"max(1.15-0.15*{p},1.0)",
                f"{cx}+{sway_x}", f"{cy}+{sway_y}")
    if i % 3 == 1:  # pan left -> right at a low zoom
        return ("1.12", f"((iw-iw/zoom)*{p})+{sway_x}", f"{cy}+{sway_y}")
    # pan right -> left at a low zoom
    return ("1.12",
            f"((iw-iw/zoom)*(1-{p}))+{sway_x}", f"{cy}+{sway_y}")


def video_segment_chain(width: int, height: int, fps: int,
                        n_frames: int,
                        grain: int = GRAIN_DEFAULT) -> str:
    """ffmpeg -vf body trimming a looped slide video clip to exact n_frames."""
    grain_part = f",noise=alls={grain}:allf=t" if grain > 0 else ""
    return (
        f"{_scale_crop(width, height)},"
        f"fps={fps},setsar=1,settb=1/{fps},format=yuv420p,"
        f"trim=start_frame=0:end_frame={n_frames},setpts=PTS-STARTPTS"
        f"{grain_part}"
    )


def _plate_size(width: int, height: int) -> tuple[int, int]:
    """Return an oversized 2x zoompan plate matching exact target aspect ratio."""
    if width == 1920 and height == 1080:
        return PLATE_W, PLATE_H
    return max(320, (width * 2) & ~1), max(320, (height * 2) & ~1)


def segment_chain(i: int, motion: str, duration_s: float,
                  width: int, height: int, fps: int,
                  n_frames: int | None = None,
                  grain: int = GRAIN_DEFAULT) -> str:
    """ffmpeg -vf body turning input [i:v] (still or looping video) into an exact-frame clip."""
    nf = n_frames if n_frames is not None else frames_for(duration_s, fps)
    if motion == "video":
        return video_segment_chain(width, height, fps, nf, grain=grain)
    if motion == "static":
        return (
            f"{_scale_crop(width, height)},"
            f"setsar=1,fps={fps},settb=1/{fps},format=yuv420p,"
            # stop_mode=clone: the default (add) pads with BLACK frames.
            f"tpad=stop={max(0, nf - 1)}:stop_mode=clone"
        )
    z, x, y = kenburns_exprs(i, nf)
    grain_part = f",noise=alls={grain}:allf=t" if grain > 0 else ""
    pw, ph = _plate_size(width, height)
    # NOTE: do NOT append a duplicate `,fps={fps}` after zoompan — in ffmpeg 8
    # that drops 1 frame per shot and starves downstream xfade joins.
    return (
        f"{_scale_crop(pw, ph)},"
        f"zoompan=z='{z}':x='{x}':y='{y}':"
        f"d={nf}:fps={fps}:s={width}x{height},"
        f"setsar=1,settb=1/{fps},format=yuv420p{grain_part}"
    )


def expand_shots(segments: list[dict],
                 max_shot_s: float = MAX_SHOT_S,
                 motion: str = "kenburns") -> list[dict]:
    """Split over-long motion segments into ~max_shot_s shots.

    Static holds, establishing B-roll shots, and looping video clips are never
    split (splitting a looping video resets it to frame 0 mid-narration).
    Consecutive segments backed by the same looping video clip are coalesced
    into one continuous shot so multi-chunk holds never reset or dissolve onto
    themselves. Hysteresis keeps holds up to 1.25 * max_shot_s intact, and the
    last sub-shot takes any rounding remainder so no milliseconds leak.
    """
    shots: list[dict] = []
    threshold = max_shot_s * SPLIT_HYSTERESIS
    for s in segments:
        dur = float(s["duration_s"])
        if s.get("video"):
            if shots and shots[-1].get("video") == s["video"]:
                prev = shots[-1]
                prev["duration_s"] = round(prev["duration_s"] + dur, 3)
                if "end_s" in s:
                    prev["end_s"] = s["end_s"]
                if s.get("chunk") is not None:
                    prev_chunks = prev.get("chunks") or (
                        [prev["chunk"]] if prev.get("chunk") is not None else []
                    )
                    if s["chunk"] not in prev_chunks:
                        prev_chunks = [*prev_chunks, s["chunk"]]
                    prev["chunks"] = prev_chunks
                continue
            shots.append({**s, "duration_s": round(dur, 3),
                          "shot": 1, "shots": 1})
            continue
        if (s.get("type") == "establishing"
                or shot_motion(s, motion) == "static"
                or dur <= threshold):
            shots.append({**s, "duration_s": round(dur, 3),
                          "shot": 1, "shots": 1})
            continue
        n = max(1, math.ceil(dur / max_shot_s))
        each = round(dur / n, 3)
        for k in range(n):
            d_k = round(dur - each * (n - 1), 3) if k == n - 1 else each
            shots.append({**s, "duration_s": d_k,
                          "shot": k + 1, "shots": n})
    return shots


def build_video_chain(seg_durs: list[float], motions: list[str],
                      transition: str, fade_s: float,
                      width: int, height: int, fps: int,
                      grain: int = GRAIN_DEFAULT
                      ) -> tuple[str, float]:
    """Picture half of the graph: N stills joined into [vout].

    Allocates exact integer frame counts cumulatively across all shots so
    xfade offsets land on exact frame boundaries with zero drift or starvation.
    """
    n = len(seg_durs)
    frame_counts = allocate_frames(seg_durs, fps)
    parts = [
        f"[{i}:v]{segment_chain(i, motions[i], seg_durs[i], width, height, fps, n_frames=frame_counts[i], grain=grain)}[v{i}]"
        for i in range(n)
    ]
    total_frames = sum(frame_counts)
    vdur = total_frames / float(fps)
    if transition == "xfade" and n > 1:
        actual_durs = [fc / float(fps) for fc in frame_counts]
        fade = clamp_xfade(fade_s, actual_durs)
        fade_f = round(fade * fps)
        if fade_f <= 0:  # degenerate sub-frame segments: hard cut instead
            transition = "cut"
        else:
            fade_actual = fade_f / float(fps)
            acc_f = frame_counts[0]
            off_f = acc_f - fade_f
            parts.append(
                f"[v0][v1]xfade=transition=fade:duration={fade_actual:.6f}:"
                f"offset={off_f / float(fps):.6f}[x1]"
            )
            acc_f = off_f + frame_counts[1]
            for k in range(2, n):
                off_f = acc_f - fade_f
                parts.append(
                    f"[x{k - 1}][v{k}]"
                    f"xfade=transition=fade:duration={fade_actual:.6f}:"
                    f"offset={off_f / float(fps):.6f}[x{k}]"
                )
                acc_f = off_f + frame_counts[k]
            total_frames = acc_f
            vdur = total_frames / float(fps)
            vcat = f"[x{n - 1}]"
    if transition == "cut" or n == 1:
        vcat = "".join(f"[v{i}]" for i in range(n))
        if n > 1:
            parts.append(f"{vcat}concat=n={n}:v=1:a=0,settb=1/{fps}[vcat]")
            vcat = "[vcat]"
    fades = _bookend_fades(vdur)
    parts.append(
        f"{vcat}trim=0:{vdur:.6f},setpts=PTS-STARTPTS"
        f"{fades},{_bt709_vui()}[vout]"
    )
    return ";".join(parts), round(vdur, 3)


def probe_music_bed(music_path: Path) -> tuple[float, float | None]:
    """Return (duration_s, integrated_lufs) for a music bed, best-effort."""
    dur = 0.0
    if shutil.which("ffprobe") is not None:
        try:
            proc = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(music_path)],
                capture_output=True, text=True, timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                val = float(proc.stdout.strip())
                if math.isfinite(val) and val > 0:
                    dur = val
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    lufs: float | None = None
    if shutil.which("ffmpeg") is not None:
        try:
            proc = subprocess.run(
                ["ffmpeg", "-v", "info", "-vn", "-i", str(music_path),
                 "-af", "loudnorm=I=-24:TP=-2:LRA=11:print_format=summary",
                 "-f", "null", "-"],
                capture_output=True, text=True, timeout=30,
            )
            m = re.search(r"Input Integrated:\s*(-?\d+(?:\.\d+)?)\s*LUFS",
                          proc.stderr or "")
            if m:
                val = float(m.group(1))
                if math.isfinite(val) and -60.0 < val < 0.0:
                    lufs = val
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return dur, lufs


def _music_bed_params(music_path: Path, vdur: float, music_db: float,
                      dry_run: bool) -> dict:
    """Compute seamless-loop and loudness-match settings for a music bed."""
    if dry_run:
        return {
            "clip_dur": 0.0,
            "loop_fade_s": 0.0,
            "gain_offset_db": 0.0,
            "input_lufs": None,
            "seamless": False,
            "effective_db": music_db,
        }
    clip_dur, input_lufs = probe_music_bed(music_path)
    gain_offset_db = (
        round(MUSIC_REF_LUFS - input_lufs, 2)
        if input_lufs is not None
        else 0.0
    )
    seamless = (
        clip_dur > 0.0
        and vdur > clip_dur
        and clip_dur >= 2.0 * MUSIC_LOOP_FADE_S + 2.0
    )
    return {
        "clip_dur": round(clip_dur, 3),
        "loop_fade_s": MUSIC_LOOP_FADE_S if seamless else 0.0,
        "gain_offset_db": gain_offset_db,
        "input_lufs": round(input_lufs, 2) if input_lufs is not None else None,
        "seamless": seamless,
        "effective_db": round(music_db + gain_offset_db, 2),
    }


def music_bed_chain(music_idx: int, vdur: float, db: float,
                    label: str, *, clip_dur: float = 0.0,
                    loop_fade_s: float = MUSIC_LOOP_FADE_S,
                    gain_offset_db: float = 0.0,
                    fade_in_s: float | None = None,
                    fade_out_s: float | None = None,
                    input_spec: str | None = None) -> str:
    """Loop-ready 48 kHz stereo bed: trimmed to picture, quiet, faded at ends.

    When ``clip_dur`` is provided and shorter than ``vdur`` (e.g. ~30s Lyria
    clips), builds a sample-exact equal-power crossfaded tile and loops it via
    ``aloop`` so loop boundaries have zero clicks or volume dips.
    """
    eff_db = db + gain_offset_db
    vol = 10.0 ** (eff_db / 20.0)
    fade_in = min(2.0, vdur / 2.0) if fade_in_s is None else max(0.0, min(float(fade_in_s), vdur / 2.0))
    fade_d = min(4.0, vdur / 2.0) if fade_out_s is None else max(0.0, min(float(fade_out_s), vdur / 2.0))
    fade_st = max(0.0, vdur - fade_d)
    fades_part = ""
    if fade_in > 0.0:
        fades_part += f",afade=t=in:st=0:d={fade_in:.3f}"
    if fade_d > 0.0:
        fades_part += f",afade=t=out:st={fade_st:.3f}:d={fade_d:.3f}"
    src_spec = input_spec if input_spec is not None else f"[{music_idx}:a]"
    use_seamless = (
        clip_dur > 0.0
        and vdur > clip_dur
        and loop_fade_s > 0.0
        and clip_dur >= 2.0 * loop_fade_s + 2.0
    )
    if use_seamless:
        usable = round(clip_dur - 0.05, 3)
        xf = min(loop_fade_s, round(usable / 4.0, 3))
        body_end = round(usable - xf, 3)
        tile_samples = int(round((usable - xf) * 48000))
        p = label
        return (
            f"{src_spec}aresample=48000,"
            f"aformat=sample_rates=48000:channel_layouts=stereo,"
            f"asplit=3[{p}_h][{p}_b][{p}_t];"
            f"[{p}_h]atrim=start=0:end={xf:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={xf:.3f}:curve=hsin[{p}_hf];"
            f"[{p}_b]atrim=start={xf:.3f}:end={body_end:.3f},"
            f"asetpts=PTS-STARTPTS[{p}_bf];"
            f"[{p}_t]atrim=start={body_end:.3f}:end={usable:.3f},"
            f"asetpts=PTS-STARTPTS,"
            f"afade=t=out:st=0:d={xf:.3f}:curve=hsin[{p}_tf];"
            f"[{p}_tf][{p}_hf]amix=inputs=2:duration=shortest:normalize=0[{p}_s];"
            f"[{p}_bf][{p}_s]concat=n=2:v=0:a=1,"
            f"aloop=loop=-1:size={tile_samples},"
            f"atrim=0:{vdur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={vol:.4f}{fades_part}"
            f"[{label}]"
        )
    return (
        f"{src_spec}atrim=0:{vdur:.3f},"
        f"aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo,"
        f"volume={vol:.4f}{fades_part}"
        f"[{label}]"
    )


def find_discussion_start_s(segments: list[dict]) -> float | None:
    """Return the exact start second where Discussion begins after Narration, or None."""
    if not segments:
        return None
    saw_narration = False
    total_end = max(float(s.get("end_s") or 0.0) for s in segments)
    for s in segments:
        kind = str(s.get("kind") or "narration").strip().lower()
        if kind == "narration":
            saw_narration = True
        elif kind == "discussion" and saw_narration:
            st = round(float(s.get("start_s") or 0.0), 3)
            if st >= 2.0 and (total_end - st) >= 2.0:
                return st
            return None
    return None


def dual_mood_music_chain(
    narr_idx: int,
    refl_idx: int,
    vdur: float,
    split_s: float,
    db: float,
    label: str,
    *,
    narr_params: dict,
    refl_params: dict,
    xfade_s: float = MUSIC_MOOD_XFADE_S,
    narr_input_spec: str | None = None,
    refl_input_spec: str | None = None,
) -> tuple[str, float]:
    """Crossfade a chapter's narrative mood bed into reflection_calm when Discussion starts."""
    xf = round(max(0.5, min(float(xfade_s), split_s * 0.45, (vdur - split_s) * 0.45)), 3)
    half_xf = xf / 2.0
    d1 = round(split_s + half_xf, 3)
    d2 = round((vdur - split_s) + half_xf, 3)
    l_narr = f"{label}_narr"
    l_refl = f"{label}_refl"
    c1 = music_bed_chain(
        narr_idx, d1, db, l_narr,
        clip_dur=narr_params["clip_dur"],
        loop_fade_s=narr_params["loop_fade_s"],
        gain_offset_db=narr_params["gain_offset_db"],
        fade_in_s=None,
        fade_out_s=0.0,
        input_spec=narr_input_spec,
    )
    c2 = music_bed_chain(
        refl_idx, d2, db, l_refl,
        clip_dur=refl_params["clip_dur"],
        loop_fade_s=refl_params["loop_fade_s"],
        gain_offset_db=refl_params["gain_offset_db"],
        fade_in_s=0.0,
        fade_out_s=None,
        input_spec=refl_input_spec,
    )
    join = (
        f"[{l_narr}][{l_refl}]acrossfade=d={xf:.3f}:c1=qsin:c2=qsin,"
        f"atrim=0:{vdur:.3f},asetpts=PTS-STARTPTS[{label}]"
    )
    return ";".join([c1, c2, join]), xf


def mix_chain(
    narr_label: str,
    bed_label: str,
    out_label: str,
    *,
    duck: bool = True,
    duck_threshold: float = DUCK_THRESHOLD,
    duck_ratio: float = DUCK_RATIO,
    duck_attack_ms: float = DUCK_ATTACK_MS,
    duck_release_ms: float = DUCK_RELEASE_MS,
    duck_knee: float = DUCK_KNEE,
) -> str:
    """Narration at full level with sidechain-ducked bed underneath and peak limiter."""
    if duck:
        return (
            f"[{narr_label}]asplit=2[{narr_label}_mix][{narr_label}_sc];"
            f"[{bed_label}][{narr_label}_sc]sidechaincompress="
            f"threshold={duck_threshold:.4f}:ratio={duck_ratio:.2f}:"
            f"attack={duck_attack_ms:.1f}:release={duck_release_ms:.1f}:"
            f"knee={duck_knee:.2f}:detection=rms:makeup=1:level_sc=1[{bed_label}_duck];"
            f"[{narr_label}_mix][{bed_label}_duck]amix=inputs=2:duration=first:"
            f"dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95:attack=5:release=50[{out_label}]"
        )
    return (
        f"[{narr_label}][{bed_label}]amix=inputs=2:duration=first:"
        f"dropout_transition=0:normalize=0,"
        f"alimiter=limit=0.95:attack=5:release=50[{out_label}]"
    )


def build_audio_chain(first_input: int, count: int, vdur: float,
                      label: str, normalize: bool = True) -> str:
    """Join `count` wav inputs into 48 kHz stereo [label], loudness-leveled."""
    achain = "".join(f"[{first_input + k}:a]" for k in range(count))
    # NOTE: the generic concat filter (not aconcat — missing from some
    # ffmpeg builds, incl. this env's 8.1.1) joins the audio-only inputs.
    norm_part = "loudnorm=I=-15:TP=-1.5:LRA=11," if normalize else ""
    return (
        f"{achain}concat=n={count}:v=0:a=1,{norm_part}"
        f"aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo,"
        f"apad,atrim=0:{vdur:.3f},asetpts=PTS-STARTPTS[{label}]"
    )


def build_filter(seg_durs: list[float], motion: str, transition: str,
                 fade_s: float, width: int, height: int, fps: int,
                 n_audio: int, grain: int = GRAIN_DEFAULT,
                 normalize_audio: bool = True) -> tuple[str, float]:
    """One -filter_complex joining N stills + M wavs. Returns (graph, vdur).

    Image inputs are 0..N-1 (single stills); audio inputs follow them.
    """
    vpart, vdur = build_video_chain(seg_durs, [motion] * len(seg_durs),
                                    transition, fade_s, width, height, fps,
                                    grain=grain)
    return ";".join([vpart, build_audio_chain(len(seg_durs), n_audio,
                                              vdur, "aout",
                                              normalize=normalize_audio)]), vdur


def shot_motion(shot: dict, motion: str) -> str:
    """Per-shot move: video-backed slides loop directly, discussion shots hold
    still under kenburns (except narration flashbacks), narration scenes use --motion."""
    if shot.get("video"):
        return "video"
    if motion == "kenburns" and shot.get("kind") == "discussion" and not shot.get("is_flashback"):
        return "static"
    return motion


# --- Cinematic Pipeline (headroom-safe multi-camera + B-roll + dust) ----------

def cinematic_exprs(shot_num: int, total_shots: int, i: int,
                    frames: int, kind: str = "narration",
                    shot_type: str = "",
                    camera_move: str = "") -> tuple[str, str, str]:
    """Headroom-safe cosine-eased multi-camera framing across sub-shots.

    Keeps zoom modest (<= 1.18) and vertical anchors upper-biased (0.14-0.18)
    so character heads never clip off the top edge, while each sub-shot frames
    a distinct eased move:
      Establishing: Wide calm push-in (1.00 -> 1.08), centered.
      Explicit camera_move (from variation_plan): honors push_in / pull_out /
        pan_left / pan_right / hold with headroom-safe bounds.
      Default cycle: Wide establishing push-in, left/right medium focus,
        pull-out reveal, and panoramic sweep.
    Discussion slides stay centered-ish (0.38..0.62) so solo hosts never slide
    off the frame edge.
    """
    f = max(frames, 2)
    p = f"(0.5*(1-cos(PI*on/{f})))"
    cx = "iw/2-(iw/zoom/2)"

    if shot_type == "establishing":
        return (f"1.00+0.08*{p}",
                cx,
                f"(ih-ih/zoom)*(0.24+0.06*{p})")

    mv = (camera_move or "").strip().lower()
    if mv in ("push_in", "pull_out", "pan_left", "pan_right", "hold"):
        is_disc = kind == "discussion"
        if mv == "push_in":
            delta = 0.08 if is_disc else 0.10
            return (f"1.00+{delta:.2f}*{p}",
                    cx,
                    f"(ih-ih/zoom)*(0.17+0.05*{p})")
        if mv == "pull_out":
            z0 = 1.12 if is_disc else 1.15
            dz = z0 - 1.0
            return (f"max({z0:.2f}-{dz:.2f}*{p},1.00)",
                    cx,
                    f"(ih-ih/zoom)*(0.18+0.04*{p})")
        if mv == "pan_right":
            if is_disc:
                return ("1.10", f"(iw-iw/zoom)*(0.38+0.24*{p})", "(ih-ih/zoom)*0.18")
            return ("1.12", f"(iw-iw/zoom)*(0.22+0.56*{p})", "(ih-ih/zoom)*0.16")
        if mv == "pan_left":
            if is_disc:
                return ("1.10", f"(iw-iw/zoom)*(0.62-0.24*{p})", "(ih-ih/zoom)*0.18")
            return ("1.12", f"(iw-iw/zoom)*(0.78-0.56*{p})", "(ih-ih/zoom)*0.16")
        # hold: subtle breathing drift so frame feels alive without jarring motion
        return (f"1.00+0.04*{p}",
                cx,
                f"(ih-ih/zoom)*(0.18+0.02*{p})")

    if kind == "discussion":
        slot = (shot_num - 1) % 4
        if slot == 0:
            return (f"1.00+0.08*{p}",
                    cx,
                    f"(ih-ih/zoom)*(0.18+0.04*{p})")
        if slot == 1:
            return (f"1.10+0.04*{p}",
                    f"(iw-iw/zoom)*(0.38+0.12*{p})",
                    "(ih-ih/zoom)*0.18")
        if slot == 2:
            return (f"1.14-0.04*{p}",
                    f"(iw-iw/zoom)*(0.62-0.12*{p})",
                    "(ih-ih/zoom)*0.18")
        return (f"max(1.12-0.12*{p},1.00)",
                cx,
                f"(ih-ih/zoom)*(0.22-0.04*{p})")

    if total_shots <= 1 or shot_num == 1:
        # Wide establishing dolly push-in (1.00 -> 1.10)
        return (f"1.00+0.10*{p}",
                cx,
                f"(ih-ih/zoom)*(0.16+0.06*{p})")
    slot = (shot_num - 1) % 4
    if slot == 1:
        # Left-weighted medium focus with safe headroom
        return (f"1.14+0.04*{p}",
                f"(iw-iw/zoom)*(0.12+0.16*{p})",
                "(ih-ih/zoom)*0.14")
    if slot == 2:
        # Right-weighted medium focus with safe headroom
        return (f"1.18-0.04*{p}",
                f"(iw-iw/zoom)*(0.88-0.16*{p})",
                "(ih-ih/zoom)*0.14")
    if slot == 3:
        # Hero center pull-out reveal (1.16 -> 1.00)
        return (f"max(1.16-0.16*{p},1.00)",
                cx,
                f"(ih-ih/zoom)*(0.16+0.06*{p})")
    # Panoramic sweep for 5th+ sub-shot
    direction = 1 if (i % 2 == 0) else -1
    if direction > 0:
        return ("1.12",
                f"(iw-iw/zoom)*(0.18+0.64*{p})",
                "(ih-ih/zoom)*0.18")
    return ("1.12",
            f"(iw-iw/zoom)*(0.82-0.64*{p})",
            "(ih-ih/zoom)*0.18")


def cinematic_segment_chain(i: int, shot: dict, width: int,
                            height: int, fps: int,
                            n_frames: int | None = None) -> str:
    """Per-shot filter string for --motion cinematic (looping video or zoompan)."""
    nf = n_frames if n_frames is not None else frames_for(shot["duration_s"], fps)
    if shot.get("video"):
        return video_segment_chain(width, height, fps, nf, grain=0)
    eff_kind = "narration" if shot.get("is_flashback") else shot.get("kind", "narration")
    z, x, y = cinematic_exprs(
        shot.get("shot", 1),
        shot.get("shots", 1),
        i,
        nf,
        eff_kind,
        shot.get("type") or "",
        shot.get("camera_move") or "",
    )
    pw, ph = _plate_size(width, height)
    # No duplicate `,fps={fps}` after zoompan (avoids 1-frame drop per shot).
    return (
        f"{_scale_crop(pw, ph)},"
        f"zoompan=z='{z}':x='{x}':y='{y}':"
        f"d={nf}:fps={fps}:s={width}x{height},"
        f"setsar=1,settb=1/{fps},format=yuv420p"
    )


def group_shots_by_image(shots: list[dict]) -> list[list[int]]:
    """Group contiguous shot indices that share the same image path.

    Same-image sub-shots are joined by hard cuts (concat) so angle switches
    never ghost-dissolve an image onto itself; distinct-image groups are
    joined by cross-dissolves (xfade).
    """
    if not shots:
        return []
    groups: list[list[int]] = [[0]]
    for idx in range(1, len(shots)):
        if shots[idx].get("image") == shots[idx - 1].get("image"):
            groups[-1].append(idx)
        else:
            groups.append([idx])
    return groups


def plan_shots_cinematic(segments: list[dict], transition: str,
                         fade_s: float,
                         fps: int = FPS_DEFAULT) -> tuple[list[dict], float]:
    """Expand segments to shots with local per-transition dissolve stretch.

    Adds +fade ONLY to the outgoing last shot of each image group that
    dissolves into the next group. Every group and chunk starts at its exact
    audio timestamp (0.000s drift across the full chapter).
    """
    shots = expand_shots(segments, motion="cinematic")
    groups = group_shots_by_image(shots)
    fade = 0.0
    if transition == "xfade" and len(groups) > 1:
        group_durs = [sum(shots[i]["duration_s"] for i in g) for g in groups]
        fade = quantize_fade(clamp_xfade(fade_s, group_durs), fps)
        if fade > 0:
            shots = [dict(s) for s in shots]
            for g in groups[:-1]:
                last_idx = g[-1]
                shots[last_idx]["duration_s"] = round(
                    shots[last_idx]["duration_s"] + fade, 3
                )
    return shots, fade


def shot_timeline_cinematic(shots: list[dict], transition: str,
                            fade: float) -> list[dict]:
    """Stamp start_s/end_s where same-image cuts are contiguous and image changes overlap by fade."""
    cursor = 0.0
    for idx, shot in enumerate(shots):
        if (idx > 0 and transition == "xfade" and fade > 0
                and shot.get("image") != shots[idx - 1].get("image")):
            cursor = round(cursor - fade, 3)
        shot["start_s"] = round(cursor, 3)
        shot["end_s"] = round(cursor + shot["duration_s"], 3)
        cursor = shot["end_s"]
    return shots


def build_cinematic_video_chain(
    shots: list[dict],
    transition: str,
    fade_s: float,
    width: int,
    height: int,
    fps: int,
    dust_plate: Path | None = None,
    grain: int = GRAIN_DEFAULT,
) -> tuple[str, float]:
    """Build the cinematic filtergraph:
    1. Headroom-safe cosine-eased multi-camera framing (`cinematic_segment_chain`)
    2. Hard cuts inside the same image + exact-frame `xfade` across images
    3. Fast animated-crop golden dust-mote overlay + subtle warmth + vignette
    4. Fade-in/fade-out bookends + explicit BT.709 TV-range color tags
    """
    n = len(shots)
    shot_frames = allocate_frames([s["duration_s"] for s in shots], fps)
    parts = [
        f"[{i}:v]{cinematic_segment_chain(i, shots[i], width, height, fps, n_frames=shot_frames[i])}[v{i}]"
        for i in range(n)
    ]
    groups = group_shots_by_image(shots)
    group_labels: list[str] = []
    group_frames: list[int] = []
    for g_idx, g in enumerate(groups):
        g_nf = sum(shot_frames[i] for i in g)
        group_frames.append(g_nf)
        if len(g) == 1:
            group_labels.append(f"[v{g[0]}]")
        else:
            gcat_in = "".join(f"[v{i}]" for i in g)
            glabel = f"[g{g_idx}]"
            parts.append(f"{gcat_in}concat=n={len(g)}:v=1:a=0,settb=1/{fps}{glabel}")
            group_labels.append(glabel)

    total_frames = sum(group_frames)
    vdur = total_frames / float(fps)
    m = len(groups)
    if transition == "xfade" and m > 1:
        actual_gdurs = [gf / float(fps) for gf in group_frames]
        fade = clamp_xfade(fade_s, actual_gdurs)
        fade_f = round(fade * fps)
        if fade_f <= 0:
            transition = "cut"
        else:
            fade_actual = fade_f / float(fps)
            acc_f = group_frames[0]
            off_f = acc_f - fade_f
            parts.append(
                f"{group_labels[0]}{group_labels[1]}"
                f"xfade=transition=fade:duration={fade_actual:.6f}:"
                f"offset={off_f / float(fps):.6f}[x1]"
            )
            acc_f = off_f + group_frames[1]
            for k in range(2, m):
                off_f = acc_f - fade_f
                parts.append(
                    f"[x{k - 1}]{group_labels[k]}"
                    f"xfade=transition=fade:duration={fade_actual:.6f}:"
                    f"offset={off_f / float(fps):.6f}[x{k}]"
                )
                acc_f = off_f + group_frames[k]
            total_frames = acc_f
            vdur = total_frames / float(fps)
            vcat = f"[x{m - 1}]"
    if transition == "cut" or m == 1:
        if m == 1:
            vcat = group_labels[0]
        else:
            vcat_in = "".join(group_labels)
            parts.append(f"{vcat_in}concat=n={m}:v=1:a=0[vcat]")
            vcat = "[vcat]"

    fades = _bookend_fades(vdur)
    grain_part = f",noise=alls={grain}:allf=t" if grain > 0 else ""
    finish = (
        "eq=brightness='0.008*sin(2*PI*t/4.5)':saturation=1.04:eval=frame,"
        f"vignette=PI/7{fades}{grain_part},{_bt709_vui()}[vout]"
    )

    if dust_plate is not None and dust_plate.is_file():
        escaped_dust = str(dust_plate.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        scale_dust = (
            ""
            if (width == 1920 and height == 1080)
            else f"scale={int(width * 4 // 3)}:{int(height * 4 // 3)}:force_original_aspect_ratio=increase,"
        )
        parts.append(
            f"{vcat}trim=0:{vdur:.6f},setpts=PTS-STARTPTS,settb=1/{fps},format=yuv420p[vbase]"
        )
        # Fast animated crop over looped RGBA dust plate (avoids 32k-frame zoompan).
        parts.append(
            f"movie=filename='{escaped_dust}':loop=0,"
            f"setpts=N/({fps}*TB),settb=1/{fps},format=yuva420p,{scale_dust}"
            f"crop={width}:{height}:"
            f"(iw-{width})*(0.5+0.42*sin(2*PI*t/14)):"
            f"(ih-{height})*(0.5+0.42*cos(2*PI*t/11))[vdust]"
        )
        parts.append(f"[vbase][vdust]overlay=shortest=1:format=auto,{finish}")
    else:
        parts.append(
            f"{vcat}trim=0:{vdur:.6f},setpts=PTS-STARTPTS,{finish}"
        )
    return ";".join(parts), round(vdur, 3)


def _is_wide_image(path: Path) -> bool:
    """Return True if image is wider than tall (or Pillow is unavailable)."""
    try:
        from PIL import Image
    except ImportError:
        return True
    try:
        with Image.open(path) as im:
            return im.size[0] > im.size[1]
    except OSError:
        return False


def inject_location_broll(chunks: list[dict], chapter_dir: Path,
                          chapter: str,
                          tracks: list[dict] | None = None,
                          skip_chunks: set[int] | None = None) -> list[dict]:
    """Interleave unused wide location sheets (`sheet_*_final.jpg`) from
    `comic_render_plan_<chapter>.json` as short (~4.5s) establishing shots on
    single-slide narration segments when entering a new location.
    """
    rp_path = chapter_dir / f"comic_render_plan_{chapter}.json"
    if not rp_path.is_file():
        return chunks
    try:
        rp = json.loads(rp_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return chunks
    roster_by_name = {
        r.get("name"): r for r in (rp.get("roster") or []) if isinstance(r, dict)
    }
    slide_to_sheet: dict[int, tuple[str, str, str]] = {}
    for s in rp.get("slides") or []:
        if not isinstance(s, dict):
            continue
        s_num = s.get("slide")
        if not isinstance(s_num, int):
            continue
        for subj in s.get("subjects") or []:
            if not isinstance(subj, dict) or subj.get("kind") != "scene":
                continue
            r_entry = roster_by_name.get(subj.get("name")) or {}
            fref = r_entry.get("flow_ref")
            if not fref:
                continue
            rel = f"studio_images/sheet_{fref}_final.jpg"
            sp = chapter_dir / rel
            if sp.is_file() and _is_wide_image(sp):
                slide_to_sheet[s_num] = (
                    rel,
                    f"{subj.get('name')} (Establishing)",
                    r_entry.get("image_prompt") or "",
                )
                break

    if not slide_to_sheet:
        return chunks

    dur_by_script = (
        {t["script_index"]: float(t["duration_s"]) for t in tracks}
        if tracks is not None else {}
    )
    skip_set = set(skip_chunks or ())
    enriched: list[dict] = []
    last_sheet: str | None = None
    for c in chunks:
        c_copy = dict(c)
        slides = list(c_copy.get("slides") or [])
        images = list(c_copy.get("images") or [])
        panels = [dict(p) for p in (c_copy.get("panels") or []) if isinstance(p, dict)]
        chunk_dur = dur_by_script.get(c_copy.get("script_index"))
        long_enough = chunk_dur is None or chunk_dur >= 18.0
        if (c_copy.get("chunk") not in skip_set
                and c_copy.get("kind") == "narration"
                and long_enough
                and len(slides) == 1
                and len(images) == 1
                and slides[0] in slide_to_sheet):
            sheet_rel, sheet_title, sheet_prompt = slide_to_sheet[slides[0]]
            if sheet_rel != last_sheet:
                last_sheet = sheet_rel
                if chunk_dur is not None and chunk_dur > 0:
                    est_share = round(min(0.22, max(0.10, 4.5 / chunk_dur)), 3)
                else:
                    est_share = 0.22
                base_share = round(1.0 - est_share, 3)
                c_copy["images"] = [sheet_rel, images[0]]
                base_panel = panels[0] if panels else {
                    "slide": slides[0], "image": images[0],
                    "title": f"Slide {slides[0]}", "muse_prompt": None,
                }
                base_panel = {**base_panel, "share": base_share}
                est_panel = {
                    "slide": slides[0],
                    "image": sheet_rel,
                    "title": sheet_title,
                    "muse_prompt": sheet_prompt,
                    "type": "establishing",
                    "share": est_share,
                }
                c_copy["panels"] = [est_panel, base_panel]
        else:
            for s_num in slides:
                if s_num in slide_to_sheet:
                    last_sheet = slide_to_sheet[s_num][0]
        enriched.append(c_copy)
    return enriched


def ensure_golden_dust_plate(chapter_dir: Path) -> Path | None:
    """Synthesize a transparent RGBA warm golden dust-mote canvas via Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except ImportError:
        return None
    cache_dir = chapter_dir / "studio_images" / "_depth"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_path = cache_dir / "golden_dust_plate_rgba.png"
    if out_path.is_file():
        return out_path
    w, h = 2560, 1440
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    rng = random.Random(108)
    for _ in range(160):
        x = rng.randint(40, w - 40)
        y = rng.randint(40, h - 40)
        r = rng.choice([1, 2, 2, 3, 4])
        alpha = rng.randint(18, 46)
        col = (255, 244, 214, alpha)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=col)
    im = im.filter(ImageFilter.GaussianBlur(radius=1.8))
    im.save(out_path)
    return out_path


def plan_shots(segments: list[dict], transition: str,
               fade_s: float, motion: str = "kenburns",
               fps: int = FPS_DEFAULT) -> tuple[list[dict], float]:
    """Expand segments to shots with local per-transition dissolve stretch.

    Adds +fade ONLY to each outgoing shot (0..N-2) so shot k begins fading in
    at its exact audio timestamp (0.000s drift across the chapter) and the
    total video length matches the narration.
    """
    shots = expand_shots(segments, motion=motion)
    fade = 0.0
    if transition == "xfade" and len(shots) > 1:
        fade = quantize_fade(
            clamp_xfade(fade_s, [s["duration_s"] for s in shots]), fps
        )
        if fade > 0:
            shots = [
                {**s, "duration_s": round(s["duration_s"] + fade, 3)}
                if idx < len(shots) - 1 else dict(s)
                for idx, s in enumerate(shots)
            ]
    return shots, fade


def shot_timeline(shots: list[dict], transition: str, fade: float
                ) -> list[dict]:
    """Stamp video-timeline start_s/end_s on each shot (in place).

    With xfade the joins overlap by fade_s (shared dissolves); with cut
    (or a single shot) segments run contiguously. Mirrors
    build_video_chain so the manifest cue sheet matches the picture.
    """
    if transition == "xfade" and len(shots) > 1 and fade > 0:
        starts = [0.0] + [round(o, 3) for o in
                          xfade_offsets([s["duration_s"] for s in shots], fade)]
    else:
        starts = []
        acc = 0.0
        for s in shots:
            starts.append(round(acc, 3))
            acc = round(acc + s["duration_s"], 3)
    for shot, st in zip(shots, starts):
        shot["start_s"] = round(st, 3)
        shot["end_s"] = round(st + shot["duration_s"], 3)
    return shots


def load_mapping(chapter_dir: Path, chapter: str) -> tuple[list | None, str]:
    path = chapter_dir / f"av_mapping_{chapter}.json"
    if not path.is_file():
        return None, (f"no av_mapping file: {path} "
                      f"(run av_map_stage.py first)")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        return None, f"av_mapping unreadable: {e}"
    chunks = body.get("chunks") if isinstance(body, dict) else None
    if not chunks:
        return None, "av_mapping has no chunks"
    return chunks, ""


def resolve_audio(chapter_dir: Path, chapter: str, lang: str,
                  n_seg: int) -> tuple[list[dict] | None, list[str]]:
    """Map each script segment to its WAV + actual probed duration."""
    width = max(3, len(str(n_seg)))
    tracks: list[dict] = []
    errs: list[str] = []
    for s in range(n_seg):
        idx = s + 1
        rel = f"audio_{lang}/chunk_{idx:0{width}d}.wav"
        wav = chapter_dir / rel
        if not wav.is_file():
            errs.append(f"missing audio: {rel} "
                        f"(run generate_audio_gemini.py --lang {lang} first)")
            continue
        try:
            probed = round(wav_duration_s(wav), 3)
        except (wave.Error, EOFError, OSError) as e:
            errs.append(f"unreadable audio {rel}: {e}")
            continue
        if probed <= 0:
            errs.append(f"zero-duration audio: {rel}")
            continue
        tracks.append({"script_index": s, "file": rel,
                       "duration_s": probed})
    if errs:
        return None, errs
    return tracks, []


def find_slide_video(chapter_dir: Path, image_rel: str,
                     slide: int | None) -> str | None:
    """Locate a matching looping slide video under ``studio_videos/`` if present."""
    vdir = chapter_dir / "studio_videos"
    if not vdir.is_dir():
        return None
    candidates: list[str] = []
    if isinstance(slide, int) and slide > 0:
        for ext in VIDEO_EXTS:
            candidates.append(f"slide_{slide:02d}{ext}")
            candidates.append(f"slide_{slide}{ext}")
    m_sheet = re.search(r"sheet_(.+)_final\.[a-zA-Z0-9]+$", image_rel or "")
    if m_sheet:
        for ext in VIDEO_EXTS:
            candidates.append(f"sheet_{m_sheet.group(1)}{ext}")
    for name in candidates:
        cand = vdir / name
        if cand.is_file() and cand.stat().st_size > 0:
            return f"studio_videos/{name}"
    return None


def _flagged_variations(chapter_dir: Path, slide: int) -> set[str]:
    """Read flagged near-duplicate filenames for `slide` from `variations_audit.json` if present."""
    audit_path = chapter_dir / "studio_images" / "variations_audit.json"
    if not audit_path.is_file():
        return set()
    try:
        raw = json.loads(audit_path.read_text(encoding="utf-8"))
        slides_map = raw.get("slides") if isinstance(raw, dict) else None
        srec = slides_map.get(str(int(slide))) if isinstance(slides_map, dict) else None
        flagged = srec.get("flagged") if isinstance(srec, dict) else None
        return {str(fn) for fn in (flagged or []) if fn}
    except (json.JSONDecodeError, OSError, ValueError):
        return set()


def interleave_variations(indexed: list[tuple[int, str]]) -> list[str]:
    """Interleave Pack A (tight/character: 1..4) and Pack B (spatial/cutaway: 5..8).

    Paired with the establishing hero at index 0, this alternates shot scales on
    every cut: Hero(WS) -> var_01(CU) -> var_05(Low) -> var_02(OTS) ->
    var_06(High) -> var_03(Counter-CU) -> var_07(Foreground) -> var_04(ECU) ->
    var_08(Cutaway).
    """
    pack_a = [rel for idx, rel in indexed if ((idx - 1) // 4) % 2 == 0]
    pack_b = [rel for idx, rel in indexed if ((idx - 1) // 4) % 2 == 1]
    out: list[str] = []
    for i in range(max(len(pack_a), len(pack_b))):
        if i < len(pack_a):
            out.append(pack_a[i])
        if i < len(pack_b):
            out.append(pack_b[i])
    return out


def find_slide_variations(
    chapter_dir: Path,
    slide: int | None,
    *,
    skip_flagged: bool = True,
    interleave: bool = True,
) -> list[str]:
    """Locate sliced multi-angle variation images (`studio_images/slide_NN_var_XX.jpg`).

    Skips near-duplicates flagged in `variations_audit.json` by default and
    interleaves Pack A (tight) with Pack B (spatial/cutaway) so consecutive
    video cuts alternate shot scale and camera position.
    """
    if not isinstance(slide, int) or slide <= 0:
        return []
    idir = chapter_dir / "studio_images"
    if not idir.is_dir():
        return []
    flagged = _flagged_variations(chapter_dir, slide) if skip_flagged else set()
    pat = re.compile(rf"^slide_{slide:02d}_var_(\d+)\.(?:jpg|jpeg|png)$", re.I)
    found: list[tuple[int, str]] = []
    for p in idir.iterdir():
        if not p.is_file() or p.stat().st_size <= 0:
            continue
        if p.name in flagged:
            continue
        m = pat.match(p.name)
        if m:
            found.append((int(m.group(1)), f"studio_images/{p.name}"))
    found.sort(key=lambda t: t[0])
    if interleave:
        return interleave_variations(found)
    return [rel for _, rel in found]


def probe_video_info(path: Path) -> tuple[float, int]:
    """Return (duration_s, approx_fps) via ffprobe, falling back to (8.0, 24)."""
    if shutil.which("ffprobe") is None:
        return 8.0, 24
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=duration,r_frame_rate",
            "-of", "csv=p=0", str(path),
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return 8.0, 24
    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    fps = 24
    dur = 8.0
    for token in parts:
        if "/" in token:
            try:
                num, den = token.split("/", 1)
                val = float(num) / float(den)
                if 1.0 <= val <= 120.0:
                    fps = round(val)
            except (ValueError, ZeroDivisionError):
                pass
        else:
            try:
                val = float(token)
                if val > 0:
                    dur = val
            except ValueError:
                pass
    return dur, fps


def build_loop_filter(total_frames: int, width: int, height: int, fps: int,
                      clip_loop: str = CLIP_LOOP_DEFAULT,
                      loop_fade_s: float = CLIP_LOOP_FADE_DEFAULT_S) -> str:
    """Build an ffmpeg -filter_complex turning one clip into a seamless loop."""
    norm = (
        f"{_scale_crop(width, height)},"
        f"fps={fps},setsar=1,settb=1/{fps},format=yuv420p"
    )
    if clip_loop == "xfade" and loop_fade_s > 0.0:
        fade_f = round(loop_fade_s * fps)
        max_fade_f = total_frames // 4
        fade_f = min(fade_f, max_fade_f)
        if fade_f >= 2 and total_frames > 2 * fade_f:
            fade_actual = fade_f / float(fps)
            offset_actual = (total_frames - 2 * fade_f) / float(fps)
            return (
                f"[0:v]{norm},split=2[a][b];"
                f"[a]trim=start_frame={fade_f}:end_frame={total_frames},"
                f"setpts=PTS-STARTPTS[main];"
                f"[b]trim=start_frame=0:end_frame={fade_f},"
                f"setpts=PTS-STARTPTS[head];"
                f"[main][head]xfade=transition=fade:"
                f"duration={fade_actual:.6f}:offset={offset_actual:.6f},"
                f"settb=1/{fps},setpts=PTS-STARTPTS,{_bt709_vui()}[vout]"
            )
    if clip_loop == "pingpong" and total_frames >= 4:
        return (
            f"[0:v]{norm},split=2[fwd][revin];"
            f"[revin]trim=start_frame=1:end_frame={total_frames - 1},"
            f"setpts=PTS-STARTPTS,reverse,setpts=PTS-STARTPTS[rev];"
            f"[fwd][rev]concat=n=2:v=1:a=0,settb=1/{fps},"
            f"setpts=PTS-STARTPTS,{_bt709_vui()}[vout]"
        )
    return f"[0:v]{norm},setpts=PTS-STARTPTS,{_bt709_vui()}[vout]"


def prepare_video_loop(chapter_dir: Path, video_rel: str,
                       width: int, height: int, fps: int,
                       clip_loop: str = CLIP_LOOP_DEFAULT,
                       loop_fade_s: float = CLIP_LOOP_FADE_DEFAULT_S
                       ) -> tuple[Path | None, str]:
    """Normalize and wrap one slide video into a cached seamless loop MP4."""
    src = chapter_dir / video_rel
    if not src.is_file():
        return None, f"missing slide video: {video_rel}"
    st = src.stat()
    fade_f = round(max(0.0, loop_fade_s) * fps) if clip_loop == "xfade" else 0
    cache_dir = chapter_dir / "studio_videos" / "_loops"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_name = (
        f"{src.stem}_{clip_loop}_{fade_f}f_{width}x{height}_{fps}fps_"
        f"{st.st_size}_{st.st_mtime_ns}.mp4"
    )
    out_path = cache_dir / cache_name
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path, ""

    dur_s, _ = probe_video_info(src)
    total_f = max(4, round(dur_s * fps))
    fg = build_loop_filter(total_f, width, height, fps,
                           clip_loop=clip_loop, loop_fade_s=loop_fade_s)
    tmp_path = cache_dir / f".{cache_name}.tmp.mp4"
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-i", str(src),
        "-filter_complex", fg, "-map", "[vout]", "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16",
        "-r", str(fps), "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
        str(tmp_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not tmp_path.is_file():
        tmp_path.unlink(missing_ok=True)
        tail = (proc.stderr or "").strip().splitlines()[-10:]
        return None, f"loop prep failed for {video_rel}: {' | '.join(tail)}"
    tmp_path.replace(out_path)
    return out_path, ""


def prepare_shot_inputs(chapter_dir: Path, shots: list[dict],
                        width: int, height: int, fps: int,
                        clip_loop: str = CLIP_LOOP_DEFAULT,
                        loop_fade_s: float = CLIP_LOOP_FADE_DEFAULT_S
                        ) -> tuple[list[tuple[Path, bool, float]] | None, str]:
    """Resolve each shot to (input_path, is_video, duration_s), caching loops."""
    resolved_loops: dict[str, Path] = {}
    inputs: list[tuple[Path, bool, float]] = []
    for s in shots:
        vrel = s.get("video")
        if vrel:
            if vrel not in resolved_loops:
                loop_path, err = prepare_video_loop(
                    chapter_dir, vrel, width, height, fps,
                    clip_loop=clip_loop, loop_fade_s=loop_fade_s,
                )
                if loop_path is None:
                    return None, err
                resolved_loops[vrel] = loop_path
            inputs.append((resolved_loops[vrel], True, float(s["duration_s"])))
        else:
            inputs.append((chapter_dir / s["image"], False, float(s["duration_s"])))
    return inputs, ""


def load_variation_plan(chapter_dir: Path, chapter: str) -> dict | None:
    """Load optional `variation_plan_<chapter>.json` with timed per-chunk cues."""
    path = chapter_dir / f"variation_plan_{chapter}.json"
    if not path.is_file():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("chunks"), list):
        return None
    return body


def _planned_chunk_map(variation_plan: dict | None) -> dict[int, dict]:
    if not isinstance(variation_plan, dict):
        return {}
    out: dict[int, dict] = {}
    for pc in variation_plan.get("chunks") or []:
        if isinstance(pc, dict) and pc.get("chunk") is not None and pc.get("cues"):
            try:
                out[int(pc["chunk"])] = pc
            except (TypeError, ValueError):
                pass
    return out


def _resolve_planned_cue_image(
    chapter_dir: Path,
    slide: int,
    slot: int,
    *,
    skip_flagged: bool = True,
    prev_image: str = "",
) -> tuple[str | None, str | None, str]:
    """Resolve `(actual_image_rel, planned_image_rel_if_substituted, fallback_reason)`."""
    hero_rel = f"studio_images/slide_{slide:02d}_final.jpg"
    hero_ok = (chapter_dir / hero_rel).is_file()
    if slot <= 0:
        return (hero_rel if hero_ok else None), None, ""

    wanted_rel = f"studio_images/slide_{slide:02d}_var_{slot:02d}.jpg"
    wanted_name = Path(wanted_rel).name
    flagged = _flagged_variations(chapter_dir, slide) if skip_flagged else set()
    if (chapter_dir / wanted_rel).is_file() and wanted_name not in flagged:
        return wanted_rel, None, ""

    reason = "flagged" if wanted_name in flagged else "missing"
    avail = find_slide_variations(chapter_dir, slide, skip_flagged=skip_flagged, interleave=False)
    for cand in avail:
        if cand != prev_image:
            return cand, wanted_rel, reason
    if avail:
        return avail[0], wanted_rel, reason
    if hero_ok:
        return hero_rel, wanted_rel, reason
    return None, wanted_rel, reason


def plan_segments(chunks: list, tracks: list[dict], chapter_dir: Path,
                  skip_missing: bool = False,
                  use_video_clips: bool = True,
                  use_variations: bool = True,
                  min_variation_s: float = MIN_VARIATION_SHOT_S,
                  skip_flagged_variations: bool = True,
                  lang: str = "",
                  variation_plan: dict | None = None
                  ) -> tuple[list[dict] | None, list[str]]:
    """Expand mapping chunks into per-image screen segments. Returns (segs, errs).

    Each segment is a cue-sheet row: ``start_s``/``end_s`` on the audio
    timeline (contiguous, covering the track) plus ``muse_prompt``/``title``
    naming what is in the still. Per-image weights come from the mapping's
    panel ``share`` values (even split when a chunk carries no panels).
    When ``use_video_clips`` is True and a matching ``studio_videos/slide_XX.mp4``
    exists, ``video`` is attached so the builder loops the video instead of
    generating synthetic motion on the still.
    Otherwise, when ``use_variations`` is True:
      1. If ``variation_plan`` provides timed cues for the chunk, FFmpeg follows
         those exact audio-synced image + start/end cues (reconciled to the
         exact probed WAV duration with graceful fallback if a planned variation
         is missing or flagged).
      2. Else if sliced multi-angle stills (`slide_XX_var_01..08.jpg`) exist,
         the slide's hold duration splits evenly across hero + variations.
    """
    by_script = {t["script_index"]: t for t in tracks}
    planned_by_chunk = _planned_chunk_map(variation_plan) if use_variations else {}
    # Chapter-wide slide metadata lookup so discussion flashback cues resolve narration titles/prompts.
    chapter_panels_by_slide: dict[int, dict] = {}
    if isinstance(variation_plan, dict):
        for skey, srec in (variation_plan.get("slides") or {}).items():
            if isinstance(srec, dict):
                try:
                    chapter_panels_by_slide[int(skey)] = {
                        "slide": int(skey),
                        "title": srec.get("title"),
                        "type": srec.get("type"),
                        "muse_prompt": None,
                    }
                except (TypeError, ValueError):
                    pass
    for ch in chunks:
        for p in (ch.get("panels") or []):
            if isinstance(p, dict) and isinstance(p.get("slide"), int):
                sn_p = int(p["slide"])
                if sn_p not in chapter_panels_by_slide or not chapter_panels_by_slide[sn_p].get("muse_prompt"):
                    chapter_panels_by_slide[sn_p] = p
    segments: list[dict] = []
    errs: list[str] = []
    cursor = 0.0
    for chunk in chunks:
        s = chunk.get("script_index")
        track = by_script.get(s)
        if track is None:
            errs.append(f"chunk {chunk.get('chunk')}: no audio for script_index {s}")
            continue
        names = list(chunk.get("images") or [])
        if skip_missing:
            names = [n for n in names if (chapter_dir / n).is_file()]
        else:
            missing = [n for n in names if not (chapter_dir / n).is_file()]
            if missing:
                errs.append(f"chunk {chunk.get('chunk')}: missing images: "
                            + ", ".join(missing))
                continue
        if not names:
            errs.append(f"chunk {chunk.get('chunk')}: no images to show "
                        f"(slide {chunk.get('slides')})")
            continue
        panel_list = [p for p in (chunk.get("panels") or [])
                      if isinstance(p, dict)]
        by_image = {p.get("image"): p for p in panel_list}
        by_slide = {
            int(p["slide"]): p for p in panel_list
            if isinstance(p.get("slide"), int)
        }
        panels = [by_image.get(n) or
                  (panel_list[i] if i < len(panel_list)
                   and panel_list[i].get("image") == n else None)
                  for i, n in enumerate(names)]

        # Audio-contextual timed cues from variation_plan_<chapter>.json
        c_num = chunk.get("chunk")
        plan_chunk = planned_by_chunk.get(int(c_num)) if c_num is not None else None
        has_loop_clip = False
        if plan_chunk and use_video_clips:
            for name, p in zip(names, panels):
                p_slide = (p or {}).get("slide")
                if not isinstance(p_slide, int):
                    m = re.search(r"slide_(\d+)_final\.jpg$", name or "")
                    p_slide = int(m.group(1)) if m else None
                if (p or {}).get("type") != "establishing" and find_slide_video(chapter_dir, name, p_slide):
                    has_loop_clip = True
                    break

        if plan_chunk and not has_loop_clip:
            raw_cues = [c for c in (plan_chunk.get("cues") or []) if isinstance(c, dict)]
            resolved_cues: list[tuple[dict, str, str | None, str, float]] = []
            prev_img = segments[-1]["image"] if segments else ""
            for cue in raw_cues:
                try:
                    c_slide = int(cue.get("slide"))
                    c_slot = int(cue.get("slot", 0))
                except (TypeError, ValueError):
                    continue
                img_rel, planned_orig, fb_reason = _resolve_planned_cue_image(
                    chapter_dir,
                    c_slide,
                    c_slot,
                    skip_flagged=skip_flagged_variations,
                    prev_image=prev_img,
                )
                if not img_rel:
                    continue
                raw_w = 0.0
                lt = cue.get(lang) if lang in ("en", "hi") else None
                if isinstance(lt, dict) and isinstance(lt.get("duration_s"), (int, float)) and lt["duration_s"] > 0:
                    raw_w = float(lt["duration_s"])
                elif isinstance(cue.get("share"), (int, float)) and cue["share"] > 0:
                    raw_w = float(cue["share"]) * float(track["duration_s"])
                elif isinstance(cue.get("en"), dict) and isinstance(cue["en"].get("duration_s"), (int, float)) and cue["en"]["duration_s"] > 0:
                    raw_w = float(cue["en"]["duration_s"])
                else:
                    raw_w = 1.0
                resolved_cues.append((cue, img_rel, planned_orig, fb_reason, raw_w))
                prev_img = img_rel

            if resolved_cues:
                tot_w = sum(r[4] for r in resolved_cues) or float(len(resolved_cues))
                track_dur = float(track["duration_s"])
                durs_acc: list[float] = []
                sub_cursor = round(cursor, 3)
                for idx_c, (cue, img_rel, planned_orig, fb_reason, raw_w) in enumerate(resolved_cues):
                    if idx_c == len(resolved_cues) - 1:
                        c_dur = round(track_dur - sum(durs_acc), 3)
                    else:
                        c_dur = round(track_dur * raw_w / tot_w, 3)
                    c_dur = max(0.05, c_dur)
                    durs_acc.append(c_dur)
                    c_end = round(sub_cursor + c_dur, 3)
                    c_slide = int(cue["slide"])
                    c_slot = int(cue.get("slot", 0))
                    chunk_assigned = {int(x) for x in (chunk.get("slides") or [])}
                    is_fb = bool(cue.get("is_flashback")) or (
                        str(chunk.get("kind") or "").lower() == "discussion"
                        and bool(chunk_assigned)
                        and c_slide not in chunk_assigned
                    )
                    p_meta = by_slide.get(c_slide) or chapter_panels_by_slide.get(c_slide) or {}
                    seg_row = {
                        "image": img_rel,
                        "slide": c_slide,
                        "chunk": c_num,
                        "kind": chunk.get("kind"),
                        "script_index": s,
                        "audio_file": track["file"],
                        "duration_s": c_dur,
                        "start_s": round(sub_cursor, 3),
                        "end_s": c_end,
                        "title": p_meta.get("title"),
                        "muse_prompt": p_meta.get("muse_prompt"),
                        "variation": c_slot,
                        "variations_total": len(resolved_cues),
                        "cue_source": "variation_plan",
                    }
                    if is_fb:
                        seg_row["is_flashback"] = True
                    if p_meta.get("type"):
                        seg_row["type"] = p_meta.get("type")
                    if cue.get("beat_text_en"):
                        seg_row["beat_text_en"] = cue["beat_text_en"]
                    if cue.get("reason"):
                        seg_row["reason"] = cue["reason"]
                    if cue.get("camera_move"):
                        seg_row["camera_move"] = cue["camera_move"]
                    if planned_orig:
                        seg_row["planned_image"] = planned_orig
                        seg_row["fallback_reason"] = fb_reason
                    segments.append(seg_row)
                    sub_cursor = c_end
                cursor = round(cursor + track_dur, 3)
                continue

        weights = []
        for p in panels:
            w = (p or {}).get("share")
            weights.append(w if isinstance(w, (int, float)) and w > 0 else 1.0)
        total_w = sum(weights) or float(len(names))
        durs_so_far: list[float] = []
        for k, (name, p, w) in enumerate(zip(names, panels, weights)):
            if k == len(names) - 1:  # last image takes the remainder
                dur = round(track["duration_s"] - sum(durs_so_far), 3)
            else:
                dur = round(track["duration_s"] * w / total_w, 3)
            durs_so_far.append(dur)
            p = p or {}
            start = round(cursor, 3)
            slide = p.get("slide")
            if not isinstance(slide, int):
                m = re.search(r"slide_(\d+)_final\.jpg$", name or "")
                slide = int(m.group(1)) if m else None
            seg = {
                "image": name,
                "slide": slide,
                "chunk": chunk.get("chunk"),
                "kind": chunk.get("kind"),
                "script_index": s,
                "audio_file": track["file"],
                "duration_s": dur,
                "start_s": start,
                "end_s": round(start + dur, 3),
                "title": p.get("title"),
                "muse_prompt": p.get("muse_prompt"),
            }
            if p.get("type"):
                seg["type"] = p.get("type")
            if use_video_clips and seg.get("type") != "establishing":
                vrel = find_slide_video(chapter_dir, name, slide)
                if vrel:
                    seg["video"] = vrel
            if (use_variations and not seg.get("video")
                    and seg.get("type") != "establishing"):
                vars_rel = find_slide_variations(
                    chapter_dir, slide, skip_flagged=skip_flagged_variations
                )
                if vars_rel:
                    max_angles = max(1, int(dur // max(0.5, float(min_variation_s))))
                    picked_imgs = ([name] + vars_rel)[:max_angles]
                    if len(picked_imgs) > 1:
                        sub_each = round(dur / len(picked_imgs), 3)
                        sub_cursor = start
                        for v_idx, v_img in enumerate(picked_imgs):
                            v_dur = (
                                round(dur - sub_each * (len(picked_imgs) - 1), 3)
                                if v_idx == len(picked_imgs) - 1
                                else sub_each
                            )
                            v_end = round(sub_cursor + v_dur, 3)
                            segments.append({
                                **seg,
                                "image": v_img,
                                "duration_s": v_dur,
                                "start_s": round(sub_cursor, 3),
                                "end_s": v_end,
                                "variation": v_idx,
                                "variations_total": len(picked_imgs),
                            })
                            sub_cursor = v_end
                        cursor = round(cursor + dur, 3)
                        continue
            segments.append(seg)
            cursor = round(cursor + dur, 3)
    if errs:
        return None, errs
    return segments, []


def _append_visual_input(cmd: list[str], item: Path | tuple[Path, bool, float]) -> None:
    if isinstance(item, tuple):
        p, is_video, dur_s = item
        if is_video:
            cmd += ["-stream_loop", "-1", "-t", f"{dur_s + 2.0:.3f}", "-i", str(p)]
            return
        cmd += ["-i", str(p)]
        return
    cmd += ["-i", str(item)]


def _needs_music_stream_loop(params: dict | None, need_dur: float) -> bool:
    """Return True when ffmpeg input should carry `-stream_loop -1`."""
    if not params:
        return True
    if params.get("seamless"):
        return False
    clip_dur = float(params.get("clip_dur") or 0.0)
    if clip_dur > 0.0 and clip_dur >= need_dur:
        return False
    return True


def build_ffmpeg_cmd(image_paths: list[Path | tuple[Path, bool, float]],
                     audio_paths: list[Path],
                     filter_graph: str, out_path: Path, fps: int,
                     music_path: Path | None = None,
                     audio_label: str = "aout",
                     music_loop_input: bool = True,
                     reflection_music_path: Path | None = None,
                     reflection_music_loop_input: bool = True) -> list[str]:
    cmd = ["ffmpeg", "-y"]
    for item in image_paths:
        _append_visual_input(cmd, item)
    for p in audio_paths:
        cmd += ["-i", str(p)]
    if music_path is not None:
        if music_loop_input:
            cmd += ["-vn", "-stream_loop", "-1", "-i", str(music_path)]
        else:
            cmd += ["-vn", "-i", str(music_path)]
        if reflection_music_path is not None:
            if reflection_music_loop_input:
                cmd += ["-vn", "-stream_loop", "-1", "-i", str(reflection_music_path)]
            else:
                cmd += ["-vn", "-i", str(reflection_music_path)]
    return cmd + [
        "-filter_complex", filter_graph,
        "-map", "[vout]", "-map", f"[{audio_label}]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-r", str(fps), "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(out_path),
    ]


def resolve_reflection_music(
    primary_music_path: Path | None,
    primary_mood: str,
    *,
    music_mood_arg: str = "",
    reflection_music: str = "",
    reflection_mood: str = "",
    reflection_crossfade: bool = True,
    beds_dir: Path | None = None,
) -> tuple[Path | None, str, str]:
    """Locate the reflection bed for Narration -> Discussion crossfade.

    Explicit `--reflection-music` or `--reflection-mood` always applies when
    enabled. Otherwise, when `--music-mood` is active and the primary mood is
    not already `reflection_calm`, auto-picks `reflection_calm` from `beds_dir`.
    """
    if primary_music_path is None or not reflection_crossfade:
        return None, "", ""
    if reflection_music:
        p = Path(reflection_music)
        if not p.is_absolute():
            from muse_client import PROJECT_ROOT  # noqa: E402
            p = PROJECT_ROOT / p
        if not p.is_file():
            return None, "", f"reflection music file not found: {reflection_music}"
        if p.resolve() == primary_music_path.resolve():
            return None, "", ""
        return p, "", ""
    if reflection_mood:
        import generate_music_lyria as gml  # noqa: E402
        rp, rm, rerr = gml.resolve_mood_track(reflection_mood, beds_dir=beds_dir)
        if rerr:
            return None, rm, rerr
        if rp is not None and rp.resolve() == primary_music_path.resolve():
            return None, "", ""
        return rp, rm, ""
    if music_mood_arg and (primary_mood or "").split(" ", 1)[0].strip().lower() != MUSIC_REFLECTION_MOOD:
        import generate_music_lyria as gml  # noqa: E402
        rp = gml.find_existing_mood_file(MUSIC_REFLECTION_MOOD, beds_dir)
        if rp is not None and rp.resolve() != primary_music_path.resolve():
            return rp, MUSIC_REFLECTION_MOOD, ""
    return None, "", ""


def _post_build_artifacts(
    myth_root: Path,
    chapter_dir: Path,
    chapter: str,
    langs: tuple[str, ...],
    *,
    export_subtitles: bool = True,
    refresh_metadata: bool = True,
) -> None:
    """Emit pause-snapped `.srt` captions and refresh YouTube chapter copy ($0)."""
    if not (chapter_dir / f"script_{chapter}.json").is_file():
        return
    if export_subtitles:
        try:
            import variation_plan_stage as _vps  # noqa: E402
            srt_res = _vps.export_chapter_subtitles(chapter_dir, chapter, langs=langs)
            done = [
                f"{v['file']} ({v['cues']} cues)"
                for v in srt_res.values()
                if isinstance(v, dict) and v.get("file")
            ]
            if done:
                print(f"subtitles: wrote {', '.join(done)}", flush=True)
        except Exception as exc:
            print(f"! subtitles export skipped: {exc}", file=sys.stderr)
    if refresh_metadata:
        try:
            import metadata_stage as _ms  # noqa: E402
            _ms.write_metadata(myth_root, chapter)
        except (SystemExit, Exception) as exc:
            print(f"! metadata refresh skipped: {exc}", file=sys.stderr)


def resolve_music(
    music: str,
    *,
    music_mood: str = "",
    chapter_dir: Path | None = None,
    chapter: str = "",
    beds_dir: Path | None = None,
) -> tuple[Path | None, str, str]:
    """Locate the bed track. Returns (path, resolved_mood, err).

    Explicit `--music` takes precedence over `--music-mood`. When `--music` is
    empty and `--music-mood` is given ('auto' or a Lyria mood preset), resolves
    via `generate_music_lyria.resolve_mood_track`.
    """
    if music:
        p = Path(music)
        if not p.is_absolute():
            from muse_client import PROJECT_ROOT  # noqa: E402
            p = PROJECT_ROOT / p
        if not p.is_file():
            return None, "", f"music file not found: {music}"
        return p, "", ""
    if music_mood:
        import generate_music_lyria as gml  # noqa: E402
        return gml.resolve_mood_track(
            music_mood,
            chapter_dir=chapter_dir,
            chapter=chapter,
            beds_dir=beds_dir,
        )
    return None, "", ""


def filter_chunks_and_tracks(
    chunks: list[dict], tracks: list[dict], segments_spec: str
) -> tuple[list[dict], list[dict]]:
    """Filter chunks and audio tracks to a 1-based segment range/list (e.g. '1-2,21')."""
    if not segments_spec or not segments_spec.strip():
        return chunks, tracks
    picked: set[int] = set()
    total = len(chunks)
    for part in segments_spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            try:
                lo, hi = int(lo_s.strip()), int(hi_s.strip())
            except ValueError:
                raise ValueError(f"bad --segments range {part!r} (expected N-M)")
            if lo > hi:
                lo, hi = hi, lo
            for k in range(lo, hi + 1):
                if 1 <= k <= total:
                    picked.add(k)
        else:
            try:
                k = int(part)
            except ValueError:
                raise ValueError(f"bad --segments item {part!r} (expected integer)")
            if 1 <= k <= total:
                picked.add(k)
    sub_chunks = [c for c in chunks if c.get("chunk") in picked]
    sub_script_indices = {c.get("script_index") for c in sub_chunks}
    sub_tracks = [t for t in tracks if t.get("script_index") in sub_script_indices]
    return sub_chunks, sub_tracks


def build_one(myth_root: Path, chapter: str, lang: str, motion: str,
              transition: str, fade_s: float, width: int, height: int,
              fps: int, dry_run: bool, skip_missing: bool,
              music: str = "", music_db: float = -14.0,
              music_mood: str = "", music_beds_dir: Path | None = None,
              reflection_music: str = "", reflection_mood: str = "",
              reflection_crossfade: bool = True,
              music_xfade_s: float = MUSIC_MOOD_XFADE_S,
              duck_music: bool = True,
              segments_spec: str = "", grain: int = GRAIN_DEFAULT,
              normalize_audio: bool = True,
              use_video_clips: bool = True,
              clip_loop: str = CLIP_LOOP_DEFAULT,
              clip_loop_fade: float = CLIP_LOOP_FADE_DEFAULT_S,
              use_variations: bool = True,
              min_variation_s: float = MIN_VARIATION_SHOT_S,
              skip_flagged_variations: bool = True,
              use_variation_plan: bool = True,
              export_subtitles: bool = True,
              refresh_metadata: bool = True) -> int:
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    if not chapter_dir.is_dir():
        print(f"! video: no chapter dir {chapter_dir}", file=sys.stderr)
        return 2
    music_path, resolved_mood, music_err = resolve_music(
        music,
        music_mood=music_mood,
        chapter_dir=chapter_dir,
        chapter=chapter,
        beds_dir=music_beds_dir,
    )
    if music_err:
        print(f"! video [{lang}]: {music_err}", file=sys.stderr)
        return 2
    refl_music_path, refl_mood, refl_err = resolve_reflection_music(
        music_path,
        resolved_mood,
        music_mood_arg=music_mood,
        reflection_music=reflection_music,
        reflection_mood=reflection_mood,
        reflection_crossfade=reflection_crossfade,
        beds_dir=music_beds_dir,
    )
    if refl_err:
        print(f"! video [{lang}]: {refl_err}", file=sys.stderr)
        return 2
    chunks, err = load_mapping(chapter_dir, chapter)
    if chunks is None:
        print(f"! video: {err}", file=sys.stderr)
        return 2
    tracks, errs = resolve_audio(chapter_dir, chapter, lang, len(chunks))
    if tracks is None:
        for e in errs:
            print(f"! video [{lang}]: {e}", file=sys.stderr)
        return 2
    variation_plan = (
        load_variation_plan(chapter_dir, chapter)
        if (use_variations and use_variation_plan)
        else None
    )
    planned_chunk_ids = set(_planned_chunk_map(variation_plan).keys()) if variation_plan else set()
    if motion == "cinematic":
        chunks = inject_location_broll(
            chunks, chapter_dir, chapter, tracks=tracks, skip_chunks=planned_chunk_ids
        )
    if segments_spec:
        try:
            chunks, tracks = filter_chunks_and_tracks(chunks, tracks, segments_spec)
        except ValueError as e:
            print(f"! video [{lang}]: {e}", file=sys.stderr)
            return 2
        if not chunks:
            print(f"! video [{lang}]: --segments {segments_spec!r} matched no chunks",
                  file=sys.stderr)
            return 2
    segments, errs = plan_segments(chunks, tracks, chapter_dir,
                                   skip_missing=skip_missing,
                                   use_video_clips=use_video_clips,
                                   use_variations=use_variations,
                                   min_variation_s=min_variation_s,
                                   skip_flagged_variations=skip_flagged_variations,
                                   lang=lang,
                                   variation_plan=variation_plan)
    if segments is None:
        for e in errs:
            print(f"! video [{lang}]: {e}", file=sys.stderr)
        return 2
    if motion == "cinematic":
        shots, fade = plan_shots_cinematic(segments, transition, fade_s, fps=fps)
        shots = shot_timeline_cinematic(shots, transition, fade)
        dust_plate = ensure_golden_dust_plate(chapter_dir) if not dry_run else None
        vpart, vdur = build_cinematic_video_chain(
            shots, transition, fade, width, height, fps,
            dust_plate=dust_plate, grain=grain,
        )
    else:
        shots, fade = plan_shots(segments, transition, fade_s,
                                 motion=motion, fps=fps)
        shots = shot_timeline(shots, transition, fade)
        seg_durs = [s["duration_s"] for s in shots]
        motions = [shot_motion(s, motion) for s in shots]
        vpart, vdur = build_video_chain(seg_durs, motions, transition, fade,
                                        width, height, fps, grain=grain)
    audio_label = "aout"
    gparts = [vpart, build_audio_chain(len(shots), len(tracks), vdur, "aout",
                                       normalize=normalize_audio)]
    mparams: dict | None = None
    refl_params: dict | None = None
    active_refl_path: Path | None = None
    disc_split_s: float | None = None
    actual_music_xf_s = 0.0
    narr_need_dur = vdur
    refl_need_dur = 0.0
    if music_path is not None:
        midx = len(shots) + len(tracks)
        disc_split_s = find_discussion_start_s(segments) if refl_music_path is not None else None
        if refl_music_path is not None and disc_split_s is not None:
            active_refl_path = refl_music_path
            xf_est = round(max(0.5, min(float(music_xfade_s), disc_split_s * 0.45, (vdur - disc_split_s) * 0.45)), 3)
            narr_need_dur = round(disc_split_s + xf_est / 2.0, 3)
            refl_need_dur = round((vdur - disc_split_s) + xf_est / 2.0, 3)
            mparams = _music_bed_params(music_path, narr_need_dur, music_db, dry_run)
            refl_params = _music_bed_params(active_refl_path, refl_need_dur, music_db, dry_run)
            dual_bed, actual_music_xf_s = dual_mood_music_chain(
                midx, midx + 1, vdur, disc_split_s, music_db, "mbed",
                narr_params=mparams, refl_params=refl_params, xfade_s=music_xfade_s,
            )
            gparts += [dual_bed, mix_chain("aout", "mbed", "mix", duck=duck_music)]
        else:
            mparams = _music_bed_params(music_path, vdur, music_db, dry_run)
            gparts += [music_bed_chain(midx, vdur, music_db,
                                       "mbed",
                                       clip_dur=mparams["clip_dur"],
                                       loop_fade_s=mparams["loop_fade_s"],
                                       gain_offset_db=mparams["gain_offset_db"]),
                       mix_chain("aout", "mbed", "mix", duck=duck_music)]
        audio_label = "mix"
    graph = ";".join(gparts)
    suffix = "_preview" if segments_spec else ""
    out_path = chapter_dir / f"video_{chapter}_{lang}{suffix}.mp4"
    video_clips_used = sum(1 for s in shots if s.get("video"))
    variations_used = sum(1 for s in shots if int(s.get("variation") or 0) > 0)
    planned_cues_used = sum(1 for s in segments if s.get("cue_source") == "variation_plan")
    planned_cues_fallback = sum(1 for s in segments if s.get("cue_source") == "variation_plan" and s.get("planned_image"))
    flashback_cues_used = sum(1 for s in segments if s.get("is_flashback"))
    entry = {
        "lang": lang, "motion": motion, "transition": transition,
        "fade_s": fade,
        "fps": fps, "size": [width, height],
        "segments": shots, "segment_count": len(shots),
        "video_clips_used": video_clips_used,
        "variations_used": variations_used,
        "variation_plan_used": planned_cues_used > 0,
        "planned_cues_used": planned_cues_used,
        "planned_cues_fallback": planned_cues_fallback,
        "flashback_cues_used": flashback_cues_used,
        "audio_total_s": round(sum(s["duration_s"] for s in segments), 3),
        "video_total_s": round(vdur, 3),
        "video_file": out_path.name, "dry_run": dry_run,
    }
    if video_clips_used > 0:
        entry["clip_loop"] = clip_loop
        entry["clip_loop_fade_s"] = clip_loop_fade if clip_loop == "xfade" else 0.0
    if music_path is not None:
        m_info: dict = {"file": str(music_path), "db": music_db, "sidechain_duck": bool(duck_music)}
        if resolved_mood:
            m_info["mood"] = resolved_mood
        if mparams is not None:
            if mparams["input_lufs"] is not None:
                m_info["input_lufs"] = mparams["input_lufs"]
                m_info["effective_db"] = mparams["effective_db"]
            if mparams["seamless"]:
                m_info["seamless_loop_fade_s"] = mparams["loop_fade_s"]
        if active_refl_path is not None and disc_split_s is not None:
            r_info: dict = {
                "file": str(active_refl_path),
                "crossfade_at_s": disc_split_s,
                "crossfade_s": actual_music_xf_s,
            }
            if refl_mood:
                r_info["mood"] = refl_mood
            if refl_params is not None:
                if refl_params["input_lufs"] is not None:
                    r_info["input_lufs"] = refl_params["input_lufs"]
                    r_info["effective_db"] = refl_params["effective_db"]
                if refl_params["seamless"]:
                    r_info["seamless_loop_fade_s"] = refl_params["loop_fade_s"]
            m_info["reflection_bed"] = r_info
        entry["music"] = m_info
    if dry_run:
        clip_note = f" ({video_clips_used} looping video clips)" if video_clips_used else ""
        plan_note = (
            f", variation_plan={planned_cues_used} cues"
            + (f" ({flashback_cues_used} flashbacks)" if flashback_cues_used else "")
            + (f" ({planned_cues_fallback} fallback)" if planned_cues_fallback else "")
            if planned_cues_used > 0
            else ""
        )
        print(f"video [{lang}]: dry-run plan {len(shots)} shots{clip_note} "
              f"over {len(segments)} segments{plan_note}, {vdur:.1f}s, no ffmpeg call")
    else:
        if shutil.which("ffmpeg") is None:
            print("! video: ffmpeg not found on PATH", file=sys.stderr)
            return 1
        shot_inputs, prep_err = prepare_shot_inputs(
            chapter_dir, shots, width, height, fps,
            clip_loop=clip_loop, loop_fade_s=clip_loop_fade,
        )
        if shot_inputs is None:
            print(f"! video [{lang}]: {prep_err}", file=sys.stderr)
            return 1
        tmp_out = _unique_tmp(out_path)
        cmd = build_ffmpeg_cmd(
            shot_inputs,
            [chapter_dir / t["file"] for t in tracks],
            graph, tmp_out, fps, music_path=music_path,
            audio_label=audio_label,
            music_loop_input=_needs_music_stream_loop(mparams, narr_need_dur),
            reflection_music_path=active_refl_path,
            reflection_music_loop_input=_needs_music_stream_loop(refl_params, refl_need_dur))
        entry["ffmpeg_cmd"] = cmd[:-1] + [str(out_path)]
        clip_note = f", {video_clips_used} video clips/{clip_loop}" if video_clips_used else ""
        print(f"video [{lang}]: rendering {len(shots)} shots "
              f"({vdur:.1f}s, {motion}/{transition}{clip_note}) -> {out_path.name} ...",
              flush=True)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
        except BaseException:
            tmp_out.unlink(missing_ok=True)
            raise
        if proc.returncode != 0 or not tmp_out.is_file():
            tmp_out.unlink(missing_ok=True)
            tail = (proc.stderr or "").strip().splitlines()[-25:]
            for line in tail:
                print(f"! video ffmpeg: {line}", file=sys.stderr)
            return 1
        os.replace(tmp_out, out_path)
        print(f"video [{lang}]: {len(shots)} shots over "
              f"{len(segments)} segments, {vdur:.1f}s -> {out_path.name}")
    write_manifest_entry(chapter_dir, chapter, f"{lang}{suffix}", entry)
    if not dry_run and not segments_spec:
        _post_build_artifacts(
            myth_root, chapter_dir, chapter, (lang,),
            export_subtitles=export_subtitles,
            refresh_metadata=refresh_metadata,
        )
    return 0


def build(myth_root: Path, chapter: str, langs: list[str], **kwargs) -> int:
    seen = {build_one(myth_root, chapter, lang, **kwargs) for lang in langs}
    if 1 in seen:  # an ffmpeg failure outranks missing inputs
        return 1
    if 2 in seen:
        return 2
    return 0


def write_manifest_entry(chapter_dir: Path, chapter: str,
                         key: str, entry: dict) -> None:
    manifest_path = chapter_dir / f"video_manifest_{chapter}.json"
    prev: dict = {}
    if manifest_path.is_file():
        try:
            prev = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            prev = {}
    videos = prev.get("videos", {}) if isinstance(prev, dict) else {}
    videos[key] = entry
    body: dict = {"chapter": chapter, "videos": videos}
    if isinstance(prev, dict) and isinstance(prev.get("shorts"), dict):
        body["shorts"] = prev["shorts"]
    tmp = _unique_tmp(manifest_path)
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, manifest_path)


def write_shorts_manifest_entry(chapter_dir: Path, chapter: str,
                                lang: str, entries: list[dict]) -> None:
    """Persist per-language YouTube Shorts manifest entries alongside `videos`."""
    manifest_path = chapter_dir / f"video_manifest_{chapter}.json"
    prev: dict = {}
    if manifest_path.is_file():
        try:
            prev = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            prev = {}
    videos = prev.get("videos", {}) if isinstance(prev, dict) else {}
    shorts = dict(prev.get("shorts") or {}) if isinstance(prev, dict) else {}
    existing = {
        int(e.get("discussion_index") or 0): e
        for e in (shorts.get(lang) or [])
        if isinstance(e, dict) and e.get("discussion_index") is not None
    }
    for ent in entries:
        existing[int(ent["discussion_index"])] = ent
    shorts[lang] = [existing[k] for k in sorted(existing)]
    body = {"chapter": chapter, "videos": videos, "shorts": shorts}
    tmp = _unique_tmp(manifest_path)
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, manifest_path)


# --- YouTube Shorts (9:16 vertical videos from every Discussion chunk) --------

_SWIFT_OVERLAY_SCRIPT = r'''
import Foundation
import AppKit

let args = CommandLine.arguments
guard args.count >= 2 else { exit(2) }
let specData = try Data(contentsOf: URL(fileURLWithPath: args[1]))
let items = try JSONSerialization.jsonObject(with: specData) as! [[String: Any]]

for item in items {
    let outPath = item["path"] as! String
    let w = item["width"] as! Int
    let h = item["height"] as! Int
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
        isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
    )!
    rep.size = NSSize(width: w, height: h)
    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!
    NSGraphicsContext.current = ctx
    ctx.shouldAntialias = true
    NSColor.clear.setFill()
    NSRect(x: 0, y: 0, width: w, height: h).fill()

    if let rects = item["rects"] as? [[String: Any]] {
        for r in rects {
            let rx = r["x"] as? Double ?? 0.0
            let ry = r["y"] as? Double ?? 0.0
            let rw = r["w"] as? Double ?? 0.0
            let rh = r["h"] as? Double ?? 0.0
            let radius = r["radius"] as? Double ?? 0.0
            let flippedY = Double(h) - ry - rh
            let rect = NSRect(x: rx, y: flippedY, width: rw, height: rh)
            let path = radius > 0
                ? NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)
                : NSBezierPath(rect: rect)
            if let fill = r["fill"] as? [Double], fill.count == 4 {
                NSColor(calibratedRed: fill[0], green: fill[1], blue: fill[2], alpha: fill[3]).setFill()
                path.fill()
            }
            if let stroke = r["stroke"] as? [Double], stroke.count == 4 {
                NSColor(calibratedRed: stroke[0], green: stroke[1], blue: stroke[2], alpha: stroke[3]).setStroke()
                path.lineWidth = CGFloat(r["line_width"] as? Double ?? 2.0)
                path.stroke()
            }
        }
    }

    if let blocks = item["blocks"] as? [[String: Any]] {
        for blk in blocks {
            let text = blk["text"] as? String ?? ""
            if text.isEmpty { continue }
            let fontName = blk["font"] as? String ?? "HelveticaNeue-Bold"
            let fontSize = CGFloat(blk["size"] as? Double ?? 44.0)
            let font = NSFont(name: fontName, size: fontSize) ?? NSFont.boldSystemFont(ofSize: fontSize)
            let col = blk["color"] as? [Double] ?? [1.0, 1.0, 1.0, 1.0]
            let nsColor = NSColor(calibratedRed: col[0], green: col[1], blue: col[2], alpha: col[3])
            let pstyle = NSMutableParagraphStyle()
            pstyle.alignment = .center
            pstyle.lineSpacing = CGFloat(blk["line_spacing"] as? Double ?? 8.0)
            pstyle.lineBreakMode = .byWordWrapping
            let shadow = NSShadow()
            shadow.shadowColor = NSColor(calibratedRed: 0, green: 0, blue: 0, alpha: 0.82)
            shadow.shadowOffset = NSSize(width: 0, height: -2)
            shadow.shadowBlurRadius = 8
            let attrs: [NSAttributedString.Key: Any] = [
                .font: font,
                .foregroundColor: nsColor,
                .paragraphStyle: pstyle,
                .shadow: shadow
            ]
            let bx = CGFloat(blk["x"] as? Double ?? 0.0)
            let by = CGFloat(blk["y"] as? Double ?? 0.0)
            let bw = CGFloat(blk["w"] as? Double ?? Double(w))
            let bh = CGFloat(blk["h"] as? Double ?? Double(h))
            let astr = NSAttributedString(string: text, attributes: attrs)
            let measured = astr.boundingRect(
                with: NSSize(width: bw, height: bh),
                options: [.usesLineFragmentOrigin, .usesFontLeading]
            )
            let vcenter = blk["vcenter"] as? Bool ?? true
            let drawH = min(bh, ceil(measured.height) + 8.0)
            let topOffset = vcenter ? max(0.0, (bh - drawH) / 2.0) : 0.0
            let flippedY = CGFloat(h) - (by + topOffset) - drawH
            astr.draw(
                with: NSRect(x: bx, y: flippedY, width: bw, height: drawH),
                options: [.usesLineFragmentOrigin, .usesFontLeading]
            )
        }
    }
    NSGraphicsContext.restoreGraphicsState()
    let png = rep.representation(using: .png, properties: [:])!
    try png.write(to: URL(fileURLWithPath: outPath))
}
'''


def discover_discussion_chunks(chunks: list[dict]) -> list[tuple[int, dict]]:
    """Return `[(discussion_index_1based, chunk_dict), ...]` in chapter order."""
    discs = [
        c for c in chunks
        if isinstance(c, dict) and str(c.get("kind") or "").strip().lower() == "discussion"
    ]
    discs.sort(key=lambda c: int(c.get("script_index", int(c.get("chunk", 1)) - 1)))
    return list(enumerate(discs, 1))


def parse_discussion_filter(spec: str, total: int) -> set[int]:
    """Parse 1-based discussion index filter like '1' or '1-2,3'."""
    if not spec or not spec.strip():
        return set(range(1, total + 1))
    picked: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            try:
                lo, hi = int(lo_s.strip()), int(hi_s.strip())
            except ValueError:
                raise ValueError(f"bad --shorts-discussions range {part!r} (expected N-M)")
            if lo > hi:
                lo, hi = hi, lo
            for k in range(lo, hi + 1):
                if 1 <= k <= total:
                    picked.add(k)
        else:
            try:
                k = int(part)
            except ValueError:
                raise ValueError(f"bad --shorts-discussions item {part!r} (expected integer)")
            if 1 <= k <= total:
                picked.add(k)
    return picked


def _short_card_geometry(width: int, height: int) -> dict[str, int]:
    """Compute YouTube Shorts UI-safe vertical card layout coordinates."""
    art_w = width & ~1
    art_h = min(int(round(height * 0.44)), int(round(art_w * 2 / 3))) & ~1
    art_y = int(round(height * 0.252)) & ~1
    cap_y = (art_y + art_h + int(round(height * 0.02))) & ~1
    cap_h = int(round(height * 0.145)) & ~1
    return {
        "art_w": art_w,
        "art_h": art_h,
        "art_y": art_y,
        "cap_y": cap_y,
        "cap_h": cap_h,
    }


def _short_header_copy(
    chapter_dir: Path,
    chapter: str,
    lang: str,
    disc_index: int,
    chunk: dict,
) -> tuple[str, str, str]:
    """Return `(eyebrow, hook_title, footer_cta)` for a Short's overlay frame."""
    import metadata_stage as _ms  # noqa: E402

    season, episode, kind = _ms._chapter_numbers(chapter)
    slide_labels = _ms._load_slide_chapter_labels(chapter_dir, chapter)
    slides = [int(s) for s in (chunk.get("slides") or []) if isinstance(s, int)]
    sn = slides[0] if slides else None
    sl = slide_labels.get(sn) if sn is not None else None
    sc_path = chapter_dir / f"script_{chapter}.json"
    seg: dict = {}
    if sc_path.is_file():
        try:
            sc_list = json.loads(sc_path.read_text(encoding="utf-8"))
            si = int(chunk.get("script_index", int(chunk.get("chunk", 1)) - 1))
            if isinstance(sc_list, list) and 0 <= si < len(sc_list):
                seg = sc_list[si]
        except (json.JSONDecodeError, OSError, ValueError):
            seg = {}

    if lang == "en":
        ep_lbl = "INTRO" if kind == "intro" else f"BOOK {season} • CH {episode}"
        eyebrow = f"RAMAYANA • {ep_lbl} • REFLECTION {disc_index}"
        title = (sl or {}).get("title_en") or _ms._clean_caption_snippet(
            _ms._extract_first_question(seg.get("text_en", "")), max_chars=56, max_words=9
        )
        if not title:
            title = f"Reflection {disc_index}"
        footer = "Full episode on channel  •  Mythic Tales & Today's Truth"
        return eyebrow, title, footer

    ep_lbl_hi = "परिचय" if kind == "intro" else f"अध्याय {episode}"
    eyebrow_hi = f"रामायण • {ep_lbl_hi} • चिंतन {disc_index}"
    raw_q_hi = (sl or {}).get("question_hi") or _ms._extract_first_question(seg.get("text", ""))
    title_hi = _ms._clean_caption_snippet(raw_q_hi, max_chars=110, max_words=22)
    if not title_hi:
        title_hi = (sl or {}).get("title_en") or f"चिंतन {disc_index}"
    footer_hi = "पूरा अध्याय चैनल पर देखें  •  पौराणिक कथाएँ और आज का सच"
    return eyebrow_hi, title_hi, footer_hi


def _build_overlay_specs(
    work_dir: Path,
    width: int,
    height: int,
    lang: str,
    layout: str,
    eyebrow: str,
    title: str,
    footer: str,
    cues: list[dict],
    burn_captions: bool,
) -> tuple[list[dict], Path, list[tuple[Path, dict]], Path]:
    """Build JSON spec for header overlay PNG + per-cue caption PNGs."""
    geom = _short_card_geometry(width, height)
    sx = width / 1080.0
    sy = height / 1920.0
    is_hi = lang == "hi"
    font_bold = "KohinoorDevanagari-Bold" if is_hi else "HelveticaNeue-Bold"
    font_semi = "KohinoorDevanagari-Semibold" if is_hi else "HelveticaNeue-Medium"

    header_path = work_dir / "header_overlay.png"
    rects: list[dict] = []
    blocks: list[dict] = []

    if layout == "card":
        # Subtle warm-gold accent hairlines framing the 3:2 art window.
        art_y = geom["art_y"]
        art_h = geom["art_h"]
        rects.append({
            "x": 0.0, "y": float(art_y - 3), "w": float(width), "h": 3.0,
            "fill": [0.90, 0.72, 0.36, 0.90],
        })
        rects.append({
            "x": 0.0, "y": float(art_y + art_h), "w": float(width), "h": 3.0,
            "fill": [0.90, 0.72, 0.36, 0.90],
        })

    # Top eyebrow badge (kept below YouTube Shorts top ~165px UI safe zone).
    pill_w = min(width - 120.0 * sx, max(440.0 * sx, len(eyebrow) * 18.0 * sx + 72.0 * sx))
    pill_x = (width - pill_w) / 2.0
    pill_y = 172.0 * sy
    pill_h = 56.0 * sy
    rects.append({
        "x": pill_x, "y": pill_y, "w": pill_w, "h": pill_h, "radius": 28.0 * sy,
        "fill": [0.06, 0.05, 0.04, 0.76],
        "stroke": [0.90, 0.72, 0.36, 0.85], "line_width": 2.0,
    })
    blocks.append({
        "text": eyebrow,
        "font": font_semi,
        "size": (26.0 if is_hi else 23.0) * sx,
        "color": [0.96, 0.83, 0.50, 1.0],
        "x": pill_x + 16.0 * sx, "y": pill_y + 4.0 * sy,
        "w": pill_w - 32.0 * sx, "h": pill_h - 8.0 * sy,
        "line_spacing": 2.0, "vcenter": True,
    })

    # Bold hook title cleanly centered between eyebrow and art window.
    if is_hi:
        title_size = 44.0 if len(title) <= 44 else (38.0 if len(title) <= 72 else 34.0)
    else:
        title_size = 56.0 if len(title) <= 28 else (46.0 if len(title) <= 56 else 38.0)
    blocks.append({
        "text": title,
        "font": font_bold,
        "size": title_size * sx,
        "color": [1.0, 0.98, 0.93, 1.0],
        "x": 72.0 * sx, "y": 244.0 * sy,
        "w": width - 144.0 * sx, "h": 218.0 * sy,
        "line_spacing": 8.0 * sy, "vcenter": True,
    })

    # Bottom channel CTA above YouTube Shorts bottom ~330px UI chrome.
    blocks.append({
        "text": footer,
        "font": font_semi,
        "size": (24.0 if is_hi else 22.0) * sx,
        "color": [0.94, 0.84, 0.62, 0.92],
        "x": 64.0 * sx, "y": 1534.0 * sy,
        "w": width - 196.0 * sx, "h": 48.0 * sy,
        "line_spacing": 2.0, "vcenter": True,
    })

    specs: list[dict] = [{
        "path": str(header_path),
        "width": width,
        "height": height,
        "rects": rects,
        "blocks": blocks,
    }]

    blank_path = work_dir / "cap_blank.png"
    cue_items: list[tuple[Path, dict]] = []
    if burn_captions and cues:
        cap_h = geom["cap_h"]
        specs.append({
            "path": str(blank_path),
            "width": width,
            "height": cap_h,
            "rects": [],
            "blocks": [],
        })
        # Leave right-side ~148px safe margin for YouTube Shorts Like/Comment/Share buttons.
        box_x = 54.0 * sx
        box_w = width - 202.0 * sx
        cap_font_sz = (40.0 if is_hi else 42.0) * sx
        for idx, cue in enumerate(cues, 1):
            cpath = work_dir / f"cap_{idx:04d}.png"
            cue_items.append((cpath, cue))
            specs.append({
                "path": str(cpath),
                "width": width,
                "height": cap_h,
                "rects": [{
                    "x": box_x, "y": 18.0 * sy, "w": box_w, "h": cap_h - 36.0 * sy,
                    "radius": 26.0 * sy,
                    "fill": [0.05, 0.04, 0.03, 0.76],
                    "stroke": [0.90, 0.72, 0.36, 0.35], "line_width": 1.5,
                }],
                "blocks": [{
                    "text": cue["text"],
                    "font": font_bold,
                    "size": cap_font_sz,
                    "color": [1.0, 0.98, 0.94, 1.0],
                    "x": box_x + 28.0 * sx, "y": 26.0 * sy,
                    "w": box_w - 56.0 * sx, "h": cap_h - 52.0 * sy,
                    "line_spacing": 10.0 * sy, "vcenter": True,
                }],
            })

    return specs, header_path, cue_items, blank_path


def _render_overlays_pillow_fallback(specs: list[dict], lang: str) -> bool:
    """Fallback PNG renderer via Pillow (used only if Swift CoreText is absent)."""
    if lang == "hi":
        # Avoid broken Devanagari conjuncts when libraqm/CoreText are unavailable.
        return False
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    for item in specs:
        w, h = int(item["width"]), int(item["height"])
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        for r in item.get("rects") or []:
            x0, y0 = float(r.get("x", 0)), float(r.get("y", 0))
            x1, y1 = x0 + float(r.get("w", 0)), y0 + float(r.get("h", 0))
            rad = float(r.get("radius", 0))
            fill = tuple(int(round(c * 255)) for c in r["fill"]) if r.get("fill") else None
            outline = tuple(int(round(c * 255)) for c in r["stroke"]) if r.get("stroke") else None
            lw = int(round(float(r.get("line_width", 2))))
            if rad > 0:
                draw.rounded_rectangle((x0, y0, x1, y1), radius=rad, fill=fill, outline=outline, width=lw)
            else:
                draw.rectangle((x0, y0, x1, y1), fill=fill, outline=outline, width=lw)
        for blk in item.get("blocks") or []:
            txt = str(blk.get("text") or "").strip()
            if not txt:
                continue
            sz = max(14, int(round(float(blk.get("size", 36)))))
            font = ImageFont.load_default()
            for fp in (
                "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ):
                if Path(fp).is_file():
                    try:
                        font = ImageFont.truetype(fp, sz)
                        break
                    except OSError:
                        pass
            col = tuple(int(round(c * 255)) for c in blk.get("color", [1, 1, 1, 1]))
            bx, by = float(blk.get("x", 0)), float(blk.get("y", 0))
            bw, bh = float(blk.get("w", w)), float(blk.get("h", h))
            cx, cy = bx + bw / 2.0, by + bh / 2.0
            draw.multiline_text((cx, cy), txt, font=font, fill=col, anchor="mm", align="center")
        im.save(item["path"])
    return True


def _render_short_overlays(
    work_dir: Path,
    width: int,
    height: int,
    lang: str,
    layout: str,
    eyebrow: str,
    title: str,
    footer: str,
    cues: list[dict],
    vdur: float,
    burn_captions: bool,
) -> tuple[Path | None, Path | None]:
    """Render header PNG + optional timed `ffconcat` caption stream in `work_dir`."""
    specs, header_path, cue_items, blank_path = _build_overlay_specs(
        work_dir, width, height, lang, layout, eyebrow, title, footer, cues, burn_captions
    )
    rendered = False
    if shutil.which("swift") is not None:
        sw_path = work_dir / "render_overlays.swift"
        sp_path = work_dir / "overlay_specs.json"
        sw_path.write_text(_SWIFT_OVERLAY_SCRIPT, encoding="utf-8")
        sp_path.write_text(json.dumps(specs, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            ["swift", str(sw_path), str(sp_path)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode == 0 and header_path.is_file():
            rendered = True
    if not rendered:
        rendered = _render_overlays_pillow_fallback(specs, lang)
    if not rendered or not header_path.is_file():
        return None, None

    ffconcat_path: Path | None = None
    if burn_captions and cue_items and blank_path.is_file():
        entries: list[tuple[Path, float]] = []
        cursor = 0.0
        for cpath, cue in cue_items:
            if not cpath.is_file():
                continue
            st = max(cursor, float(cue["start_s"]))
            en = min(vdur, float(cue["end_s"]))
            if en <= st:
                continue
            if st - cursor >= 0.02:
                entries.append((blank_path, round(st - cursor, 3)))
            entries.append((cpath, round(en - st, 3)))
            cursor = en
        if vdur - cursor >= 0.02 or not entries:
            entries.append((blank_path, round(max(0.05, vdur - cursor), 3)))
        lines = ["ffconcat version 1.0"]
        for p, dur in entries:
            esc = str(p.resolve()).replace("'", "'\\''")
            lines.append(f"file '{esc}'")
            lines.append(f"duration {dur:.3f}")
        last_esc = str(entries[-1][0].resolve()).replace("'", "'\\''")
        lines.append(f"file '{last_esc}'")
        ffconcat_path = work_dir / "captions.ffconcat"
        ffconcat_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return header_path, ffconcat_path


def build_short_video_chain(
    shots: list[dict],
    motion: str,
    transition: str,
    fade_s: float,
    width: int,
    height: int,
    fps: int,
    *,
    layout: str = SHORTS_LAYOUT_DEFAULT,
    dust_plate: Path | None = None,
    grain: int = GRAIN_DEFAULT,
    header_input_idx: int | None = None,
    captions_input_idx: int | None = None,
) -> tuple[str, float]:
    """Build a vertical 9:16 YouTube Short filtergraph ending in `[vout]`."""
    geom = _short_card_geometry(width, height)
    art_w = geom["art_w"] if layout == "card" else width
    art_h = geom["art_h"] if layout == "card" else height

    if motion == "cinematic":
        art_graph, vdur = build_cinematic_video_chain(
            shots, transition, fade_s, art_w, art_h, fps,
            dust_plate=dust_plate, grain=grain,
        )
    else:
        seg_durs = [s["duration_s"] for s in shots]
        motions = [shot_motion(s, motion) for s in shots]
        art_graph, vdur = build_video_chain(
            seg_durs, motions, transition, fade_s, art_w, art_h, fps, grain=grain
        )

    if not art_graph.endswith("[vout]"):
        raise ValueError("unexpected inner video chain tail")
    art_graph = art_graph[:-6] + "[vart]"
    parts = [art_graph]

    if layout == "card":
        parts.append("[vart]split=2[vbg_src][vfg]")
        parts.append(
            f"[vbg_src]scale={width}:{height}:flags=lanczos:"
            f"force_original_aspect_ratio=increase,"
            f"crop={width}:{height}:(iw-ow)/2:(ih-oh)/2,"
            f"gblur=sigma=28,eq=brightness=-0.26:saturation=0.88[vbg]"
        )
        parts.append(f"[vbg][vfg]overlay=0:{geom['art_y']}:shortest=1[vstage]")
        cur = "[vstage]"
    else:
        cur = "[vart]"

    if header_input_idx is not None:
        parts.append(f"[{header_input_idx}:v]format=yuva420p[vhdr]")
        parts.append(f"{cur}[vhdr]overlay=0:0:shortest=1:format=auto[vwithhdr]")
        cur = "[vwithhdr]"

    if captions_input_idx is not None:
        parts.append(f"[{captions_input_idx}:v]fps={fps},format=yuva420p[vcap]")
        parts.append(
            f"{cur}[vcap]overlay=0:{geom['cap_y']}:shortest=1:format=auto[vwithcap]"
        )
        cur = "[vwithcap]"

    parts.append(f"{cur}trim=0:{vdur:.6f},setpts=PTS-STARTPTS,{_bt709_vui()}[vout]")
    return ";".join(parts), vdur


def _resolve_short_music(
    music: str,
    *,
    music_mood: str = "",
    reflection_music: str = "",
    reflection_mood: str = "",
    chapter_dir: Path | None = None,
    chapter: str = "",
    beds_dir: Path | None = None,
) -> tuple[Path | None, str, str]:
    """Resolve the calm reflection bed for discussion YouTube Shorts."""
    if reflection_music:
        return resolve_music(reflection_music)
    if reflection_mood:
        return resolve_music("", music_mood=reflection_mood, chapter_dir=chapter_dir,
                             chapter=chapter, beds_dir=beds_dir)
    if music:
        return resolve_music(music)
    if music_mood:
        import generate_music_lyria as gml  # noqa: E402
        rp = gml.find_existing_mood_file(MUSIC_REFLECTION_MOOD, beds_dir)
        if rp is not None:
            return rp, MUSIC_REFLECTION_MOOD, ""
        return resolve_music("", music_mood=music_mood, chapter_dir=chapter_dir,
                             chapter=chapter, beds_dir=beds_dir)
    return None, "", ""


def build_shorts_for_lang(
    myth_root: Path,
    chapter: str,
    lang: str,
    *,
    motion: str = "cinematic",
    transition: str = "xfade",
    fade_s: float = XFADE_DEFAULT_S,
    width: int = SHORTS_SIZE_DEFAULT[0],
    height: int = SHORTS_SIZE_DEFAULT[1],
    fps: int = FPS_DEFAULT,
    layout: str = SHORTS_LAYOUT_DEFAULT,
    burn_captions: bool = True,
    dry_run: bool = False,
    skip_missing: bool = False,
    music: str = "",
    music_db: float = -14.0,
    music_mood: str = "",
    music_beds_dir: Path | None = None,
    reflection_music: str = "",
    reflection_mood: str = "",
    duck_music: bool = True,
    discussions_spec: str = "",
    grain: int = GRAIN_DEFAULT,
    normalize_audio: bool = True,
    use_video_clips: bool = True,
    clip_loop: str = CLIP_LOOP_DEFAULT,
    clip_loop_fade: float = CLIP_LOOP_FADE_DEFAULT_S,
    use_variations: bool = True,
    min_variation_s: float = MIN_VARIATION_SHOT_S,
    skip_flagged_variations: bool = True,
    use_variation_plan: bool = True,
) -> int:
    """Render one vertical 9:16 YouTube Short per discussion chunk for `lang`."""
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    if not chapter_dir.is_dir():
        print(f"! shorts: no chapter dir {chapter_dir}", file=sys.stderr)
        return 2
    chunks, err = load_mapping(chapter_dir, chapter)
    if chunks is None:
        print(f"! shorts: {err}", file=sys.stderr)
        return 2
    disc_list = discover_discussion_chunks(chunks)
    if not disc_list:
        print(f"shorts [{lang}]: no discussion chunks in {chapter}; skipping")
        return 0
    try:
        wanted_discs = parse_discussion_filter(discussions_spec, len(disc_list))
    except ValueError as e:
        print(f"! shorts [{lang}]: {e}", file=sys.stderr)
        return 2
    disc_list = [(d_idx, ch) for d_idx, ch in disc_list if d_idx in wanted_discs]
    if not disc_list:
        print(f"! shorts [{lang}]: --shorts-discussions {discussions_spec!r} matched no discussions",
              file=sys.stderr)
        return 2

    tracks, errs = resolve_audio(chapter_dir, chapter, lang, len(chunks))
    if tracks is None:
        for e in errs:
            print(f"! shorts [{lang}]: {e}", file=sys.stderr)
        return 2
    track_by_si = {t["script_index"]: t for t in tracks}

    music_path, resolved_mood, music_err = _resolve_short_music(
        music,
        music_mood=music_mood,
        reflection_music=reflection_music,
        reflection_mood=reflection_mood,
        chapter_dir=chapter_dir,
        chapter=chapter,
        beds_dir=music_beds_dir,
    )
    if music_err:
        print(f"! shorts [{lang}]: {music_err}", file=sys.stderr)
        return 2

    variation_plan = (
        load_variation_plan(chapter_dir, chapter)
        if (use_variations and use_variation_plan)
        else None
    )
    shorts_dir = chapter_dir / "shorts"
    if not dry_run:
        shorts_dir.mkdir(parents=True, exist_ok=True)
        if shutil.which("ffmpeg") is None:
            print("! shorts: ffmpeg not found on PATH", file=sys.stderr)
            return 1

    import variation_plan_stage as _vps  # noqa: E402
    manifest_entries: list[dict] = []

    for d_idx, disc_chunk in disc_list:
        si = int(disc_chunk.get("script_index", int(disc_chunk.get("chunk", 1)) - 1))
        track = track_by_si.get(si)
        if track is None:
            print(f"! shorts [{lang}] disc {d_idx}: missing audio for script_index {si}",
                  file=sys.stderr)
            return 2

        segments, seg_errs = plan_segments(
            [disc_chunk], [track], chapter_dir,
            skip_missing=skip_missing,
            use_video_clips=use_video_clips,
            use_variations=use_variations,
            min_variation_s=min_variation_s,
            skip_flagged_variations=skip_flagged_variations,
            lang=lang,
            variation_plan=variation_plan,
        )
        if segments is None:
            for e in seg_errs:
                print(f"! shorts [{lang}] disc {d_idx}: {e}", file=sys.stderr)
            return 2

        if motion == "cinematic":
            shots, fade = plan_shots_cinematic(segments, transition, fade_s, fps=fps)
            shots = shot_timeline_cinematic(shots, transition, fade)
        else:
            shots, fade = plan_shots(segments, transition, fade_s, motion=motion, fps=fps)
            shots = shot_timeline(shots, transition, fade)

        out_name = f"short_{chapter}_disc_{d_idx:02d}_{lang}.mp4"
        srt_name = f"short_{chapter}_disc_{d_idx:02d}_{lang}.srt"
        out_path = shorts_dir / out_name
        slides = [int(s) for s in (disc_chunk.get("slides") or []) if isinstance(s, int)]
        primary_slide = slides[0] if slides else None
        eyebrow, hook_title, footer_cta = _short_header_copy(
            chapter_dir, chapter, lang, d_idx, disc_chunk
        )

        # Build / export pause-snapped per-Short SRT cues.
        cues: list[dict] = []
        srt_cues_count = 0
        if (chapter_dir / f"script_{chapter}.json").is_file():
            if dry_run:
                _, cues, _ = _vps.build_subtitles_for_chunk(
                    chapter_dir, chapter, lang, si, max_line_chars=30, max_lines=2
                )
                srt_cues_count = len(cues)
            else:
                _, cues, srt_stats = _vps.export_short_subtitle(
                    chapter_dir, chapter, lang, si, d_idx, max_line_chars=30, max_lines=2
                )
                srt_cues_count = int(srt_stats.get("cues") or len(cues))

        if dry_run:
            vpart, vdur = build_short_video_chain(
                shots, motion, transition, fade, width, height, fps,
                layout=layout, dust_plate=None, grain=grain,
            )
            mparams = _music_bed_params(music_path, vdur, music_db, True) if music_path else None
            print(
                f"shorts [{lang}] {d_idx}/{len(disc_list)}: dry-run {len(shots)} shots, "
                f"{vdur:.1f}s ({width}x{height} {layout}, cues={srt_cues_count}) -> shorts/{out_name}"
            )
            entry = {
                "discussion_index": d_idx,
                "chunk": disc_chunk.get("chunk"),
                "script_index": si,
                "slide": primary_slide,
                "title": hook_title,
                "lang": lang,
                "motion": motion,
                "transition": transition,
                "fade_s": fade,
                "fps": fps,
                "size": [width, height],
                "layout": layout,
                "burned_captions": bool(burn_captions and cues),
                "subtitle_cues": srt_cues_count,
                "segments": shots,
                "segment_count": len(shots),
                "audio_total_s": round(sum(s["duration_s"] for s in segments), 3),
                "video_total_s": round(vdur, 3),
                "video_file": f"shorts/{out_name}",
                "subtitles_file": f"shorts/{srt_name}",
                "dry_run": True,
            }
            if music_path is not None:
                m_info: dict = {"file": str(music_path), "db": music_db, "sidechain_duck": bool(duck_music)}
                if resolved_mood:
                    m_info["mood"] = resolved_mood
                entry["music"] = m_info
            manifest_entries.append(entry)
            continue

        # Live render
        geom = _short_card_geometry(width, height)
        prep_w = geom["art_w"] if layout == "card" else width
        prep_h = geom["art_h"] if layout == "card" else height
        shot_inputs, prep_err = prepare_shot_inputs(
            chapter_dir, shots, prep_w, prep_h, fps,
            clip_loop=clip_loop, loop_fade_s=clip_loop_fade,
        )
        if shot_inputs is None:
            print(f"! shorts [{lang}] disc {d_idx}: {prep_err}", file=sys.stderr)
            return 1

        dust_plate = ensure_golden_dust_plate(chapter_dir) if motion == "cinematic" else None
        est_vdur = round(sum(s["duration_s"] for s in segments), 3)

        with tempfile.TemporaryDirectory(prefix="mm_short_ov_") as ov_td:
            header_png, caps_ffconcat = _render_short_overlays(
                Path(ov_td), width, height, lang, layout,
                eyebrow, hook_title, footer_cta, cues, est_vdur,
                burn_captions=burn_captions,
            )
            # Input order:
            # 0..len(shots)-1 : visual shots
            # audio_idx       : single discussion WAV
            # music_idx (opt) : reflection music bed
            # hdr_idx (opt)   : static RGBA header/frame PNG
            # cap_idx (opt)   : ffconcat timed caption PNG stream
            next_idx = len(shots)
            audio_idx = next_idx
            next_idx += 1
            music_idx: int | None = None
            if music_path is not None:
                music_idx = next_idx
                next_idx += 1
            hdr_idx: int | None = None
            if header_png is not None:
                hdr_idx = next_idx
                next_idx += 1
            cap_idx: int | None = None
            if caps_ffconcat is not None:
                cap_idx = next_idx
                next_idx += 1

            vpart, vdur = build_short_video_chain(
                shots, motion, transition, fade, width, height, fps,
                layout=layout, dust_plate=dust_plate, grain=grain,
                header_input_idx=hdr_idx, captions_input_idx=cap_idx,
            )
            gparts = [
                vpart,
                build_audio_chain(audio_idx, 1, vdur, "aout", normalize=normalize_audio),
            ]
            audio_label = "aout"
            mparams: dict | None = None
            if music_path is not None and music_idx is not None:
                mparams = _music_bed_params(music_path, vdur, music_db, False)
                gparts += [
                    music_bed_chain(
                        music_idx, vdur, music_db, "mbed",
                        clip_dur=mparams["clip_dur"],
                        loop_fade_s=mparams["loop_fade_s"],
                        gain_offset_db=mparams["gain_offset_db"],
                    ),
                    mix_chain("aout", "mbed", "mix", duck=duck_music),
                ]
                audio_label = "mix"
            graph = ";".join(gparts)

            tmp_out = _unique_tmp(out_path)
            cmd = ["ffmpeg", "-y"]
            for item in shot_inputs:
                _append_visual_input(cmd, item)
            cmd += ["-i", str(chapter_dir / track["file"])]
            if music_path is not None:
                if _needs_music_stream_loop(mparams, vdur):
                    cmd += ["-vn", "-stream_loop", "-1", "-i", str(music_path)]
                else:
                    cmd += ["-vn", "-i", str(music_path)]
            if header_png is not None:
                cmd += ["-loop", "1", "-t", f"{vdur + 1.0:.3f}", "-i", str(header_png)]
            if caps_ffconcat is not None:
                cmd += ["-f", "concat", "-safe", "0", "-i", str(caps_ffconcat)]
            cmd += [
                "-filter_complex", graph,
                "-map", "[vout]", "-map", f"[{audio_label}]",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-r", str(fps), "-pix_fmt", "yuv420p",
                "-colorspace", "bt709", "-color_primaries", "bt709",
                "-color_trc", "bt709", "-color_range", "tv",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(tmp_out),
            ]
            print(
                f"shorts [{lang}] {d_idx}/{len(disc_list)}: rendering {len(shots)} shots "
                f"({vdur:.1f}s, {width}x{height} {layout}, captions={'on' if cap_idx is not None else 'off'}) "
                f"-> shorts/{out_name} ...",
                flush=True,
            )
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True)
            except BaseException:
                tmp_out.unlink(missing_ok=True)
                raise
            if proc.returncode != 0 or not tmp_out.is_file():
                tmp_out.unlink(missing_ok=True)
                tail = (proc.stderr or "").strip().splitlines()[-25:]
                for line in tail:
                    print(f"! shorts ffmpeg: {line}", file=sys.stderr)
                return 1
            os.replace(tmp_out, out_path)
            print(
                f"shorts [{lang}] {d_idx}/{len(disc_list)}: {vdur:.1f}s -> shorts/{out_name}"
            )

        entry = {
            "discussion_index": d_idx,
            "chunk": disc_chunk.get("chunk"),
            "script_index": si,
            "slide": primary_slide,
            "title": hook_title,
            "lang": lang,
            "motion": motion,
            "transition": transition,
            "fade_s": fade,
            "fps": fps,
            "size": [width, height],
            "layout": layout,
            "burned_captions": cap_idx is not None,
            "subtitle_cues": srt_cues_count,
            "segments": shots,
            "segment_count": len(shots),
            "audio_total_s": round(sum(s["duration_s"] for s in segments), 3),
            "video_total_s": round(vdur, 3),
            "video_file": f"shorts/{out_name}",
            "subtitles_file": f"shorts/{srt_name}",
            "dry_run": False,
        }
        if music_path is not None:
            m_info = {"file": str(music_path), "db": music_db, "sidechain_duck": bool(duck_music)}
            if resolved_mood:
                m_info["mood"] = resolved_mood
            if mparams is not None:
                if mparams["input_lufs"] is not None:
                    m_info["input_lufs"] = mparams["input_lufs"]
                    m_info["effective_db"] = mparams["effective_db"]
                if mparams["seamless"]:
                    m_info["seamless_loop_fade_s"] = mparams["loop_fade_s"]
            entry["music"] = m_info
        manifest_entries.append(entry)

    write_shorts_manifest_entry(chapter_dir, chapter, lang, manifest_entries)
    return 0


def build_shorts(
    myth_root: Path,
    chapter: str,
    langs: list[str],
    *,
    refresh_metadata: bool = True,
    dry_run: bool = False,
    **kwargs,
) -> int:
    seen = {
        build_shorts_for_lang(myth_root, chapter, lang, dry_run=dry_run, **kwargs)
        for lang in langs
    }
    if 1 in seen:
        return 1
    if 2 in seen:
        return 2
    if not dry_run and refresh_metadata:
        chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
        _post_build_artifacts(
            myth_root, chapter_dir, chapter, tuple(langs),
            export_subtitles=False,
            refresh_metadata=True,
        )
    return 0


def build_dual(myth_root: Path, chapter: str, motion: str, transition: str,
               fade_s: float, width: int, height: int, fps: int,
               dry_run: bool, skip_missing: bool,
               music: str = "", music_db: float = -14.0,
               music_mood: str = "", music_beds_dir: Path | None = None,
               reflection_music: str = "", reflection_mood: str = "",
               reflection_crossfade: bool = True,
               music_xfade_s: float = MUSIC_MOOD_XFADE_S,
               duck_music: bool = True,
               segments_spec: str = "", grain: int = GRAIN_DEFAULT,
               normalize_audio: bool = True,
               use_video_clips: bool = True,
               clip_loop: str = CLIP_LOOP_DEFAULT,
               clip_loop_fade: float = CLIP_LOOP_FADE_DEFAULT_S,
               use_variations: bool = True,
               min_variation_s: float = MIN_VARIATION_SHOT_S,
               skip_flagged_variations: bool = True,
               use_variation_plan: bool = True,
               export_subtitles: bool = True,
               refresh_metadata: bool = True) -> int:
    """One MP4 carrying both narration tracks (eng + hin), same length.

    The picture is cut to the longer track; the shorter is padded with
    trailing silence so both run exactly the video length. The two padded
    full-length WAVs are also written for direct upload (e.g. YouTube's
    additional-audio-track slot). With --music the same quiet bed runs
    under both tracks, carrying the tail where narration has ended.
    """
    chapter_dir = assert_inside(myth_root, Path("outputs") / chapter)
    if not chapter_dir.is_dir():
        print(f"! video: no chapter dir {chapter_dir}", file=sys.stderr)
        return 2
    music_path, resolved_mood, music_err = resolve_music(
        music,
        music_mood=music_mood,
        chapter_dir=chapter_dir,
        chapter=chapter,
        beds_dir=music_beds_dir,
    )
    if music_err:
        print(f"! video [dual]: {music_err}", file=sys.stderr)
        return 2
    refl_music_path, refl_mood, refl_err = resolve_reflection_music(
        music_path,
        resolved_mood,
        music_mood_arg=music_mood,
        reflection_music=reflection_music,
        reflection_mood=reflection_mood,
        reflection_crossfade=reflection_crossfade,
        beds_dir=music_beds_dir,
    )
    if refl_err:
        print(f"! video [dual]: {refl_err}", file=sys.stderr)
        return 2
    chunks, err = load_mapping(chapter_dir, chapter)
    if chunks is None:
        print(f"! video: {err}", file=sys.stderr)
        return 2
    tracks_en, errs = resolve_audio(chapter_dir, chapter, "en", len(chunks))
    tracks_hi, errs_hi = resolve_audio(chapter_dir, chapter, "hi", len(chunks))
    if tracks_en is None or tracks_hi is None:
        for e in (errs if tracks_en is None else errs_hi):
            print(f"! video [dual]: {e}", file=sys.stderr)
        return 2
    variation_plan = (
        load_variation_plan(chapter_dir, chapter)
        if (use_variations and use_variation_plan)
        else None
    )
    planned_chunk_ids = set(_planned_chunk_map(variation_plan).keys()) if variation_plan else set()
    if motion == "cinematic":
        base_tracks = (
            tracks_en
            if sum(t["duration_s"] for t in tracks_en)
            >= sum(t["duration_s"] for t in tracks_hi)
            else tracks_hi
        )
        chunks = inject_location_broll(chunks, chapter_dir, chapter,
                                       tracks=base_tracks,
                                       skip_chunks=planned_chunk_ids)
    if segments_spec:
        try:
            _, tracks_hi = filter_chunks_and_tracks(chunks, tracks_hi, segments_spec)
            chunks, tracks_en = filter_chunks_and_tracks(chunks, tracks_en, segments_spec)
        except ValueError as e:
            print(f"! video [dual]: {e}", file=sys.stderr)
            return 2
        if not chunks:
            print(f"! video [dual]: --segments {segments_spec!r} matched no chunks",
                  file=sys.stderr)
            return 2
    segs_en, errs = plan_segments(chunks, tracks_en, chapter_dir,
                                  skip_missing=skip_missing,
                                  use_video_clips=use_video_clips,
                                  use_variations=use_variations,
                                  min_variation_s=min_variation_s,
                                  skip_flagged_variations=skip_flagged_variations,
                                  lang="en",
                                  variation_plan=variation_plan)
    segs_hi, errs_hi = plan_segments(chunks, tracks_hi, chapter_dir,
                                     skip_missing=skip_missing,
                                     use_video_clips=use_video_clips,
                                     use_variations=use_variations,
                                     min_variation_s=min_variation_s,
                                     skip_flagged_variations=skip_flagged_variations,
                                     lang="hi",
                                     variation_plan=variation_plan)
    if segs_en is None or segs_hi is None:
        for e in (errs if segs_en is None else errs_hi):
            print(f"! video [dual]: {e}", file=sys.stderr)
        return 2
    tot_en = round(sum(s["duration_s"] for s in segs_en), 3)
    tot_hi = round(sum(s["duration_s"] for s in segs_hi), 3)
    base_lang = "en" if tot_en >= tot_hi else "hi"
    base_segs = segs_en if base_lang == "en" else segs_hi
    if motion == "cinematic":
        shots, fade = plan_shots_cinematic(base_segs, transition, fade_s, fps=fps)
        shots = shot_timeline_cinematic(shots, transition, fade)
        dust_plate = ensure_golden_dust_plate(chapter_dir) if not dry_run else None
        n = len(shots)
        vpart, vdur = build_cinematic_video_chain(
            shots, transition, fade, width, height, fps,
            dust_plate=dust_plate, grain=grain,
        )
    else:
        shots, fade = plan_shots(base_segs, transition, fade_s,
                                 motion=motion, fps=fps)
        shots = shot_timeline(shots, transition, fade)
        seg_durs = [s["duration_s"] for s in shots]
        n = len(shots)
        motions = [shot_motion(s, motion) for s in shots]
        vpart, vdur = build_video_chain(seg_durs, motions, transition, fade,
                                        width, height, fps, grain=grain)
    me, mh = len(tracks_en), len(tracks_hi)
    # Final per-track labels, with or without the bed mixed in.
    nen_m, nhi_m, nen_w, nhi_w = "aen_m", "ahi_m", "aen_w", "ahi_w"
    gparts = [vpart,
              build_audio_chain(n, me, vdur, "aen", normalize=normalize_audio),
              build_audio_chain(n + me, mh, vdur, "ahi", normalize=normalize_audio)]
    mparams_dual: dict | None = None
    refl_params_dual: dict | None = None
    active_refl_dual: Path | None = None
    disc_split_dual: float | None = None
    actual_dual_xf_s = 0.0
    narr_need_dual = vdur
    refl_need_dual = 0.0
    if music_path is not None:
        midx = n + me + mh
        disc_en_s = find_discussion_start_s(segs_en) if refl_music_path is not None else None
        disc_hi_s = find_discussion_start_s(segs_hi) if refl_music_path is not None else None
        disc_split_dual = disc_en_s if base_lang == "en" else disc_hi_s
        if refl_music_path is not None and disc_en_s is not None and disc_hi_s is not None:
            active_refl_dual = refl_music_path
            ridx = midx + 1
            narr_need_dual = max(disc_en_s, disc_hi_s) + float(music_xfade_s) / 2.0
            refl_need_dual = max(vdur - disc_en_s, vdur - disc_hi_s) + float(music_xfade_s) / 2.0
            mparams_dual = _music_bed_params(music_path, narr_need_dual, music_db, dry_run)
            refl_params_dual = _music_bed_params(active_refl_dual, refl_need_dual, music_db, dry_run)
            bed_en, xf_en = dual_mood_music_chain(
                midx, ridx, vdur, disc_en_s, music_db, "m1",
                narr_params=mparams_dual, refl_params=refl_params_dual,
                xfade_s=music_xfade_s,
                narr_input_spec="[mn_en]", refl_input_spec="[mr_en]",
            )
            bed_hi, _ = dual_mood_music_chain(
                midx, ridx, vdur, disc_hi_s, music_db, "m2",
                narr_params=mparams_dual, refl_params=refl_params_dual,
                xfade_s=music_xfade_s,
                narr_input_spec="[mn_hi]", refl_input_spec="[mr_hi]",
            )
            actual_dual_xf_s = xf_en
            gparts += [
                f"[{midx}:a]asplit=2[mn_en][mn_hi]",
                f"[{ridx}:a]asplit=2[mr_en][mr_hi]",
                bed_en,
                bed_hi,
                mix_chain("aen", "m1", "xen", duck=duck_music),
                mix_chain("ahi", "m2", "xhi", duck=duck_music),
            ]
        else:
            mparams_dual = _music_bed_params(music_path, vdur, music_db, dry_run)
            gparts += [music_bed_chain(midx, vdur, music_db, "mbed",
                                       clip_dur=mparams_dual["clip_dur"],
                                       loop_fade_s=mparams_dual["loop_fade_s"],
                                       gain_offset_db=mparams_dual["gain_offset_db"]),
                       "[mbed]asplit[m1][m2]",
                       mix_chain("aen", "m1", "xen", duck=duck_music),
                       mix_chain("ahi", "m2", "xhi", duck=duck_music)]
        nen_m, nhi_m, nen_w, nhi_w = "xen_m", "xhi_m", "xen_w", "xhi_w"
        gparts += [f"[xen]asplit[{nen_m}][{nen_w}]",
                   f"[xhi]asplit[{nhi_m}][{nhi_w}]"]
    else:
        gparts += ["[aen]asplit[aen_m][aen_w]",
                   "[ahi]asplit[ahi_m][ahi_w]"]
    graph = ";".join(gparts)
    suffix = "_preview" if segments_spec else ""
    out_path = chapter_dir / f"video_{chapter}_dual{suffix}.mp4"
    track_en = chapter_dir / f"audio_track_{chapter}_en{suffix}.wav"
    track_hi = chapter_dir / f"audio_track_{chapter}_hi{suffix}.wav"
    video_clips_used = sum(1 for s in shots if s.get("video"))
    variations_used = sum(1 for s in shots if int(s.get("variation") or 0) > 0)
    flashback_cues_used = sum(1 for s in base_segs if s.get("is_flashback"))
    entry = {
        "motion": motion, "transition": transition, "fade_s": fade,
        "fps": fps, "size": [width, height], "base_lang": base_lang,
        "segments": shots, "segment_count": n,
        "video_clips_used": video_clips_used,
        "variations_used": variations_used,
        "flashback_cues_used": flashback_cues_used,
        "en_total_s": tot_en, "hi_total_s": tot_hi,
        "video_total_s": round(vdur, 3),
        "video_file": out_path.name,
        "track_files": {"en": track_en.name, "hi": track_hi.name},
        "dry_run": dry_run,
    }
    if video_clips_used > 0:
        entry["clip_loop"] = clip_loop
        entry["clip_loop_fade_s"] = clip_loop_fade if clip_loop == "xfade" else 0.0
    if music_path is not None:
        m_info: dict = {"file": str(music_path), "db": music_db, "sidechain_duck": bool(duck_music)}
        if resolved_mood:
            m_info["mood"] = resolved_mood
        if mparams_dual is not None:
            if mparams_dual["input_lufs"] is not None:
                m_info["input_lufs"] = mparams_dual["input_lufs"]
                m_info["effective_db"] = mparams_dual["effective_db"]
            if mparams_dual["seamless"]:
                m_info["seamless_loop_fade_s"] = mparams_dual["loop_fade_s"]
        if active_refl_dual is not None and disc_split_dual is not None:
            r_info: dict = {
                "file": str(active_refl_dual),
                "crossfade_at_s": disc_split_dual,
                "crossfade_s": actual_dual_xf_s,
            }
            if refl_mood:
                r_info["mood"] = refl_mood
            if refl_params_dual is not None:
                if refl_params_dual["input_lufs"] is not None:
                    r_info["input_lufs"] = refl_params_dual["input_lufs"]
                    r_info["effective_db"] = refl_params_dual["effective_db"]
                if refl_params_dual["seamless"]:
                    r_info["seamless_loop_fade_s"] = refl_params_dual["loop_fade_s"]
            m_info["reflection_bed"] = r_info
        entry["music"] = m_info
    if dry_run:
        print(f"video [dual]: base {base_lang} (en {tot_en:.1f}s / "
              f"hi {tot_hi:.1f}s), {n} shots, {vdur:.1f}s, no ffmpeg call")
    else:
        if shutil.which("ffmpeg") is None:
            print("! video: ffmpeg not found on PATH", file=sys.stderr)
            return 1
        shot_inputs, prep_err = prepare_shot_inputs(
            chapter_dir, shots, width, height, fps,
            clip_loop=clip_loop, loop_fade_s=clip_loop_fade,
        )
        if shot_inputs is None:
            print(f"! video [dual]: {prep_err}", file=sys.stderr)
            return 1
        tmp_out = _unique_tmp(out_path)
        tmp_en = _unique_tmp(track_en)
        tmp_hi = _unique_tmp(track_hi)
        cmd = ["ffmpeg", "-y"]
        for item in shot_inputs:
            _append_visual_input(cmd, item)
        for t in tracks_en + tracks_hi:
            cmd += ["-i", str(chapter_dir / t["file"])]
        if music_path is not None:
            if _needs_music_stream_loop(mparams_dual, narr_need_dual):
                cmd += ["-vn", "-stream_loop", "-1", "-i", str(music_path)]
            else:
                cmd += ["-vn", "-i", str(music_path)]
            if active_refl_dual is not None:
                if _needs_music_stream_loop(refl_params_dual, refl_need_dual):
                    cmd += ["-vn", "-stream_loop", "-1", "-i", str(active_refl_dual)]
                else:
                    cmd += ["-vn", "-i", str(active_refl_dual)]
        cmd += ["-filter_complex", graph,
                "-map", "[vout]", "-map", f"[{nen_m}]", "-map", f"[{nhi_m}]",
                "-metadata:s:a:0", "language=eng",
                "-metadata:s:a:1", "language=hin",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-r", str(fps), "-pix_fmt", "yuv420p",
                "-colorspace", "bt709", "-color_primaries", "bt709",
                "-color_trc", "bt709", "-color_range", "tv",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(tmp_out),
                "-map", f"[{nen_w}]", "-c:a", "pcm_s16le", str(tmp_en),
                "-map", f"[{nhi_w}]", "-c:a", "pcm_s16le", str(tmp_hi)]
        entry["ffmpeg_cmd"] = [
            str(out_path) if a == str(tmp_out) else
            str(track_en) if a == str(tmp_en) else
            str(track_hi) if a == str(tmp_hi) else a
            for a in cmd
        ]
        clip_note = f", {video_clips_used} video clips/{clip_loop}" if video_clips_used else ""
        print(f"video [dual]: rendering {n} shots "
              f"({vdur:.1f}s, {motion}/{transition}{clip_note}) -> {out_path.name} ...",
              flush=True)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
        except BaseException:
            for tp in (tmp_out, tmp_en, tmp_hi):
                tp.unlink(missing_ok=True)
            raise
        if proc.returncode != 0 or not tmp_out.is_file():
            for tp in (tmp_out, tmp_en, tmp_hi):
                tp.unlink(missing_ok=True)
            tail = (proc.stderr or "").strip().splitlines()[-25:]
            for line in tail:
                print(f"! video ffmpeg: {line}", file=sys.stderr)
            return 1
        os.replace(tmp_out, out_path)
        if tmp_en.is_file():
            os.replace(tmp_en, track_en)
        if tmp_hi.is_file():
            os.replace(tmp_hi, track_hi)
        print(f"video [dual]: base {base_lang}, {n} shots, {vdur:.1f}s -> "
              f"{out_path.name} (+ full-length en/hi WAVs)")
    write_manifest_entry(chapter_dir, chapter, f"dual{suffix}", entry)
    if not dry_run and not segments_spec:
        _post_build_artifacts(
            myth_root, chapter_dir, chapter, ("en", "hi"),
            export_subtitles=export_subtitles,
            refresh_metadata=refresh_metadata,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="MythologyMuse video build stage")
    ap.add_argument("--mythology", default="mythologies/ramayana_dutt")
    ap.add_argument("--chapter", default="")
    ap.add_argument("--lang", choices=("en", "hi", "both"), default="both",
                    help="which TTS audio track to cut the video to")
    ap.add_argument("--dual", action="store_true",
                    help="one MP4 carrying both tracks (eng+hin): picture "
                         "follows the longer narration, the shorter is "
                         "silence-padded to match, and both full-length "
                         "WAVs are written for upload (ignores --lang)")
    ap.add_argument("--motion", choices=MOTIONS, default="kenburns",
                    help="kenburns: calm eased zoom/pan drift (default); "
                         "static: plain hold; "
                         "cinematic: headroom-safe eased multi-camera framing "
                         "+ wide location B-roll + animated golden dust/vignette")
    ap.add_argument("--transition", choices=TRANSITIONS, default="xfade",
                    help="xfade: cross-dissolve between images (default); "
                         "cut: hard cut")
    ap.add_argument("--xfade-s", type=float, default=XFADE_DEFAULT_S,
                    help="dissolve length in seconds (clamped below the "
                         "shortest segment)")
    ap.add_argument("--fps", type=int, default=FPS_DEFAULT)
    ap.add_argument("--size", default="1920x1080",
                    help="output WxH (images are headroom-cropped to fill)")
    ap.add_argument("--grain", type=int, default=GRAIN_DEFAULT,
                    help="optional temporal film grain strength (default 0: "
                         "crisper art and ~30%% smaller files)")
    ap.add_argument("--no-loudnorm", action="store_true",
                    help="skip EBU R128 loudness normalization on narration")
    ap.add_argument("--no-video-clips", action="store_true",
                    help="ignore studio_videos/slide_XX.mp4 clips and render "
                         "from still images only")
    ap.add_argument("--no-variations", action="store_true",
                    help="ignore sliced studio_images/slide_XX_var_*.jpg multi-angle "
                         "variations and hold only slide_XX_final.jpg")
    ap.add_argument("--no-variation-plan", action="store_true",
                    help="ignore variation_plan_<chapter>.json timed cues and fall back "
                         "to uniform Pack A/B variation cycling")
    ap.add_argument("--include-flagged-variations", action="store_true",
                    help="keep variations flagged as near-duplicates in variations_audit.json")
    ap.add_argument("--min-variation-s", type=float, default=MIN_VARIATION_SHOT_S,
                    help=f"minimum seconds per angle when cycling slide variations "
                         f"(default {MIN_VARIATION_SHOT_S})")
    ap.add_argument("--clip-loop", choices=CLIP_LOOPS, default=CLIP_LOOP_DEFAULT,
                    help="how slide videos loop across long holds: xfade "
                         "(default, smooth tail-to-head dissolve), pingpong "
                         "(forward+reverse), or raw (direct loop)")
    ap.add_argument("--clip-loop-fade", type=float,
                    default=CLIP_LOOP_FADE_DEFAULT_S,
                    help="tail-to-head dissolve overlap in seconds for "
                         "--clip-loop xfade (default 0.75)")
    ap.add_argument("--dry-run", action="store_true",
                    help="no ffmpeg: validate inputs + write the plan only")
    ap.add_argument("--skip-missing", action="store_true",
                    help="show a chunk's rendered images only instead of "
                         "failing on unrendered ones")
    ap.add_argument("--music", default="",
                    help="background bed (e.g. assets/music/meditation_"
                         "impromptu_01.mp3): looped, mixed quietly under "
                         "the narration, faded at both ends")
    ap.add_argument("--music-mood", default="",
                    help="Lyria mood preset under assets/music/beds/ "
                         "(devotional_yajna, court_solemn, forest_exile, "
                         "battle_tension, reflection_calm, or 'auto'); "
                         "ignored if --music is explicitly set")
    ap.add_argument("--music-beds-dir", default="",
                    help="optional directory containing generated mood beds "
                         "(default assets/music/beds)")
    ap.add_argument("--music-db", type=float, default=-14.0,
                    help="bed level in dB below full scale (default -14: "
                         "audible in silence, well under speech)")
    ap.add_argument("--no-duck-music", action="store_true",
                    help="disable FFmpeg sidechaincompress music ducking under speech")
    ap.add_argument("--reflection-music", default="",
                    help="explicit background music file to crossfade into when Discussion begins")
    ap.add_argument("--reflection-mood", default="",
                    help="explicit Lyria mood preset for Discussion crossfade "
                         "(default: auto reflection_calm when --music-mood is set)")
    ap.add_argument("--no-reflection-crossfade", action="store_true",
                    help="keep the narrative music bed flat across Discussion instead of "
                         "crossfading into reflection_calm")
    ap.add_argument("--music-xfade-s", type=float, default=MUSIC_MOOD_XFADE_S,
                    help=f"audio crossfade seconds between narrative and reflection beds "
                         f"(default {MUSIC_MOOD_XFADE_S})")
    ap.add_argument("--no-subtitles", action="store_true",
                    help="skip auto-exporting pause-snapped subtitles_<ch>_<lang>.srt after live build")
    ap.add_argument("--no-refresh-metadata", action="store_true",
                    help="skip refreshing upload_metadata_<ch>.json / upload_copy_<ch>.txt after live build")
    ap.add_argument("--segments", default="",
                    help="optional 1-based segment range/list (e.g. '1-2') "
                         "to render a fast preview MP4")
    ap.add_argument("--shorts-only", action="store_true",
                    help="render ONLY vertical 9:16 YouTube Shorts from all discussion chunks "
                         "(skips full-length chapter video)")
    ap.add_argument("--no-shorts", action="store_true",
                    help="skip rendering vertical YouTube Shorts from discussion chunks")
    ap.add_argument("--shorts-size", default="1080x1920",
                    help="vertical output WxH for YouTube Shorts (default 1080x1920)")
    ap.add_argument("--shorts-layout", choices=SHORTS_LAYOUTS, default=SHORTS_LAYOUT_DEFAULT,
                    help="card: blurred backdrop + full-width animated art + hook header + captions (default); "
                         "crop: full-bleed 9:16 center crop")
    ap.add_argument("--no-short-captions", action="store_true",
                    help="disable burned-in timed captions on YouTube Shorts (still writes .srt files)")
    ap.add_argument("--shorts-discussions", default="",
                    help="optional 1-based discussion index filter for Shorts (e.g. '1' or '1-2')")
    args = ap.parse_args(argv)
    if not args.chapter:
        print("nothing to do: give --chapter", file=sys.stderr)
        return 2
    # NOTE: no parse_chapter_id gate — like av-map, any chapter dir works,
    # so Book_0_Introduction and other non-Chapter_M ids build too.
    try:
        myth_root = resolve_mythology_root(args.mythology)
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2
    if args.fps < 1 or args.fps > 120:
        print(f"bad --fps {args.fps}", file=sys.stderr)
        return 2
    if args.grain < 0 or args.grain > 20:
        print(f"bad --grain {args.grain} (expected 0..20)", file=sys.stderr)
        return 2
    if args.clip_loop_fade < 0.0 or args.clip_loop_fade > 3.0:
        print(f"bad --clip-loop-fade {args.clip_loop_fade} (expected 0..3)",
              file=sys.stderr)
        return 2
    if args.min_variation_s < 0.5 or args.min_variation_s > 60.0:
        print(f"bad --min-variation-s {args.min_variation_s} (expected 0.5..60)",
              file=sys.stderr)
        return 2
    if args.music_xfade_s < 0.5 or args.music_xfade_s > 15.0:
        print(f"bad --music-xfade-s {args.music_xfade_s} (expected 0.5..15)",
              file=sys.stderr)
        return 2
    width, height = parse_size(args.size)
    short_w, short_h = parse_size(args.shorts_size)
    norm = not args.no_loudnorm
    use_clips = not args.no_video_clips
    use_vars = not args.no_variations
    use_vplan = not args.no_variation_plan
    skip_flagged = not args.include_flagged_variations
    duck_music = not args.no_duck_music
    refl_xfade = not args.no_reflection_crossfade
    export_srt = not args.no_subtitles
    refresh_meta = not args.no_refresh_metadata
    burn_short_caps = not args.no_short_captions
    beds_dir = Path(args.music_beds_dir) if args.music_beds_dir else None
    short_langs = ("en", "hi") if (args.dual or args.lang == "both") else (args.lang,)

    shorts_kwargs = dict(
        motion=args.motion,
        transition=args.transition,
        fade_s=args.xfade_s,
        width=short_w,
        height=short_h,
        fps=args.fps,
        layout=args.shorts_layout,
        burn_captions=burn_short_caps,
        dry_run=args.dry_run,
        skip_missing=args.skip_missing,
        music=args.music,
        music_db=args.music_db,
        music_mood=args.music_mood,
        music_beds_dir=beds_dir,
        reflection_music=args.reflection_music,
        reflection_mood=args.reflection_mood,
        duck_music=duck_music,
        discussions_spec=args.shorts_discussions,
        grain=args.grain,
        normalize_audio=norm,
        use_video_clips=use_clips,
        clip_loop=args.clip_loop,
        clip_loop_fade=args.clip_loop_fade,
        use_variations=use_vars,
        min_variation_s=args.min_variation_s,
        skip_flagged_variations=skip_flagged,
        use_variation_plan=use_vplan,
        refresh_metadata=refresh_meta,
    )
    if args.shorts_only:
        return build_shorts(myth_root, args.chapter, list(short_langs), **shorts_kwargs)

    if args.dual:
        rc = build_dual(myth_root, args.chapter, motion=args.motion,
                        transition=args.transition, fade_s=args.xfade_s,
                        width=width, height=height, fps=args.fps,
                        dry_run=args.dry_run,
                        skip_missing=args.skip_missing,
                        music=args.music, music_db=args.music_db,
                        music_mood=args.music_mood,
                        music_beds_dir=beds_dir,
                        reflection_music=args.reflection_music,
                        reflection_mood=args.reflection_mood,
                        reflection_crossfade=refl_xfade,
                        music_xfade_s=args.music_xfade_s,
                        duck_music=duck_music,
                        segments_spec=args.segments, grain=args.grain,
                        normalize_audio=norm,
                        use_video_clips=use_clips,
                        clip_loop=args.clip_loop,
                        clip_loop_fade=args.clip_loop_fade,
                        use_variations=use_vars,
                        min_variation_s=args.min_variation_s,
                        skip_flagged_variations=skip_flagged,
                        use_variation_plan=use_vplan,
                        export_subtitles=export_srt,
                        refresh_metadata=refresh_meta)
    else:
        langs = ("en", "hi") if args.lang == "both" else (args.lang,)
        rc = build(myth_root, args.chapter, list(langs), motion=args.motion,
                   transition=args.transition, fade_s=args.xfade_s,
                   width=width, height=height, fps=args.fps,
                   dry_run=args.dry_run, skip_missing=args.skip_missing,
                   music=args.music, music_db=args.music_db,
                   music_mood=args.music_mood,
                   music_beds_dir=beds_dir,
                   reflection_music=args.reflection_music,
                   reflection_mood=args.reflection_mood,
                   reflection_crossfade=refl_xfade,
                   music_xfade_s=args.music_xfade_s,
                   duck_music=duck_music,
                   segments_spec=args.segments, grain=args.grain,
                   normalize_audio=norm,
                   use_video_clips=use_clips,
                   clip_loop=args.clip_loop,
                   clip_loop_fade=args.clip_loop_fade,
                   use_variations=use_vars,
                   min_variation_s=args.min_variation_s,
                   skip_flagged_variations=skip_flagged,
                   use_variation_plan=use_vplan,
                   export_subtitles=export_srt,
                   refresh_metadata=refresh_meta)
    if rc != 0:
        return rc
    if not args.no_shorts and not args.segments:
        return build_shorts(myth_root, args.chapter, list(short_langs), **shorts_kwargs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
