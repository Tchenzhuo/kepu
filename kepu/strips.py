"""Action strips + unexpected-black detection (module 6.5 / 6.6).

Action strips: every key action (falls, joins, flips, pushes) as frames every 0.2 s in one row, for a human (or
Claude) to check continuity, speed and in-between frames. Windows come from Shot.strips ({at, dur}, any time
expression) plus automatic ones: big location/rotation actions and explicit camera-move windows.

Black detection: ffmpeg blackdetect on the finished film; every black interval must be explained by the plan
(film fade-in, fades through black, scripted blackouts) -- anything else is an accidental black frame.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .timeexpr import resolve

STEP = 0.2
BIG_MOVE_M, BIG_TURN_DEG = 0.15, 20.0
MAX_STRIP_S = 3.0


def _delta(a: dict) -> float:
    to, frm = a.get("to"), a.get("frm")
    if frm is None or isinstance(to, (int, float, bool)) or isinstance(frm, (int, float, bool)):
        return 0.0
    try:
        return float(np.linalg.norm(np.array(to, float) - np.array(frm, float)))
    except (TypeError, ValueError):
        return 0.0


def windows(sh, sp: dict, tl: dict) -> list[tuple[float, float, str]]:
    """(t0, t1, why) in absolute seconds, merged, each at most MAX_STRIP_S long."""
    out = []
    for st in sh.strips:
        a = resolve(st.get("at", 0.0), sp, tl)
        out.append((a, a + float(st.get("dur", 1.6)), "storyboard"))
    for act in sh.actions:
        d = act.model_dump()
        big = (d["prop"] == "location" and (_delta(d) >= BIG_MOVE_M or d.get("frm") is None)) or \
              (d["prop"] == "rotation" and (_delta(d) >= BIG_TURN_DEG or d.get("frm") is None))
        if not big:
            continue
        a = resolve(d["t0"], sp, tl)
        b = resolve(d["t1"], sp, tl, start=a)
        out.append((a - 0.2, b + 0.4, f"{d['obj']}.{d['prop']}"))
    if sh.camera.move:
        a = resolve(sh.camera.move[0], sp, tl)
        b = resolve(sh.camera.move[1], sp, tl, start=a)
        out.append((a - 0.2, b + 0.2, "camera move"))
    dur = sp["t1"] - sp["t0"]
    out = sorted((max(0.0, a), min(dur, b), why) for a, b, why in out if b > a)
    merged = []
    for a, b, why in out:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]), merged[-1][2] + "+" + why)
        else:
            merged.append((a, b, why))
    res = []
    for a, b, why in merged:
        while b - a > MAX_STRIP_S + 1e-6:
            res.append((sp["t0"] + a, sp["t0"] + a + MAX_STRIP_S, why))
            a += MAX_STRIP_S
        res.append((sp["t0"] + a, sp["t0"] + b, why))
    return res


def make_strips(video: str, ep, tl: dict, out_dir: Path, height: int = 216) -> list[dict]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        old.unlink()
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 16)
    spans = {s["id"]: s for s in tl["shots"]}
    index = []
    for sh in ep.storyboard.shots:
        for k, (a, b, why) in enumerate(windows(sh, spans[sh.id], tl)):
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{a:.3f}", "-t", f"{b - a + 1e-3:.3f}",
                                "-i", video, "-vf", f"fps={1 / STEP},scale=-2:{height}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                               capture_output=True, check=True)
            w = int(round(height * 16 / 9 / 2) * 2)
            n = len(r.stdout) // (w * height * 3)
            if n == 0:
                continue
            frames = np.frombuffer(r.stdout[: n * w * height * 3], np.uint8).reshape(n, height, w, 3)
            sheet = Image.new("RGB", (n * w + (n - 1) * 4, height + 22), (16, 16, 16))
            d = ImageDraw.Draw(sheet)
            for i, f in enumerate(frames):
                sheet.paste(Image.fromarray(f), (i * (w + 4), 22))
                d.text((i * (w + 4) + 4, 3), f"{a + i * STEP:.1f}s", fill=(255, 220, 0), font=font)
            p = out_dir / f"{sh.id}_{k + 1}.jpg"
            sheet.save(p, quality=85)
            index.append(dict(shot=sh.id, file=str(p), t0=round(a, 2), t1=round(b, 2), frames=n, why=why))
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    return index


def black_intervals(video: str, min_d: float = 0.1, pix_th: float = 0.04, pic_th: float = 0.98) -> list[tuple[float, float]]:
    """pix_th 0.04 (ffmpeg default 0.10): this is a low-key look; a night sky with snow, a lamp and a subtitle is
    dark, not black. Real accidents (missing frames, failed decodes, unplanned fades) sit near 0 and are caught."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", video, "-vf",
                        f"blackdetect=d={min_d}:pix_th={pix_th}:pic_th={pic_th}", "-an", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return [(float(a), float(b)) for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", r.stderr)]


def expected_black(ep, tl: dict, blackouts: list[list[float]]) -> list[tuple[float, float]]:
    """Where the plan itself makes the picture black (with the same fade lengths as segment.render_segment)."""
    win = [(0.0, 0.3)] + [(a, b) for a, b in blackouts]
    shots, spans = ep.storyboard.shots, tl["shots"]
    for i, (sh, sp) in enumerate(zip(shots, spans)):
        if sh.transition_in == "fade_black":
            win.append((sp["t0"] - 0.3, sp["t0"] + 0.4))
    return win


def unexpected_black(found, expected, tol: float = 0.1) -> list[tuple[float, float]]:
    bad = []
    for a, b in found:
        if not any(a >= x - tol and b <= y + tol for x, y in expected):
            bad.append((round(a, 3), round(b, 3)))
    return bad
