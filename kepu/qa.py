"""Automated QA (gate G5 helper). Re-uses the phase-1 measurement methods so outputs are directly comparable
with the reference films: spec, loudness, silences, subtitle timing (measured from pixels), overlay collisions,
image statistics, visual beat rate, contact sheet."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import cv2
import numpy as np
from .paths import pil_font
from PIL import Image, ImageDraw, ImageFont

from .schemas import count_chars


def _probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,sample_rate,channels",
                        "-of", "json", path], capture_output=True, text=True)
    return json.loads(r.stdout)


def loudness(path) -> dict:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    s = r.stderr[r.stderr.rfind("Summary"):]
    g = lambda k: float(re.search(k + r":\s+(-?[\d.]+)", s).group(1))
    return dict(I_LUFS=g("I"), LRA_LU=g("LRA"), true_peak_dBFS=g("Peak"))


def silences(path, db=-40, d=0.25) -> list:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-vn", "-af", f"silencedetect=noise={db}dB:d={d}", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    st = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    du = [float(x) for x in re.findall(r"silence_duration: ([\d.]+)", r.stderr)]
    return [(round(a, 2), round(b, 2)) for a, b in zip(st, du)]


def frames_at(path, fps, W=480, H=270, crop=None):
    vf = f"fps={fps}"
    if crop:
        vf += f",crop={crop}"
    vf += f",scale={W}:{H}"
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path, "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True)
    return np.frombuffer(p.stdout, np.uint8).reshape(-1, H, W, 3)


def subtitle_onsets(path, vw, vh, fps=10, presence: list | None = None):
    """Measure subtitle on/change times from pixels (same white+halo mask as phase-1 tools/subs.py).
    `presence`, if given, receives the per-sample bool array (fps samples per second)."""
    sx = vw / 1920
    x0, y0, w, h = int(160 * sx), int(950 * sx), int(1600 * sx), int(70 * sx)
    fr = frames_at(path, fps, W=800, H=35, crop=f"{w}:{h}:{x0}:{y0}").astype(np.int16)
    mn, mx = fr.min(3), fr.max(3)
    m = (mn >= 222) & ((mx - mn) <= 20)
    lum = fr.mean(3); dark = lum < 150
    halo = np.zeros_like(dark)
    halo[:, :-3] |= dark[:, 3:]; halo[:, 3:] |= dark[:, :-3]
    halo[:, :, :-3] |= dark[:, :, 3:]; halo[:, :, 3:] |= dark[:, :, :-3]
    m &= halo
    cols = m.reshape(m.shape[0], 35, 200, 4).any(3).sum(1) >= 2
    cnt = m.reshape(m.shape[0], -1).sum(1)
    present = cnt > 40
    if presence is not None:
        presence.append(present)
    on = []
    for k in range(1, len(present)):
        if present[k] and (not present[k - 1] or (np.logical_xor(cols[k], cols[k - 1]).sum() > 0.4 * max(1, cols[k].sum()))):
            on.append(round(k / fps, 2))
    return on, float(present.mean())


def image_stats(frames: np.ndarray) -> dict:
    L, C, B, dk, cl = [], [], [], [], []
    for f in frames:
        lab = cv2.cvtColor(f, cv2.COLOR_RGB2LAB)
        l = lab[..., 0].astype(np.float32) * 100 / 255
        L.append(l.mean()); C.append(l.std()); B.append(float(lab[..., 2].astype(np.float32).mean() - 128))
        dk.append(float((l < 15).mean())); cl.append(float((l > 95).mean()))
    return dict(luma_mean=round(float(np.mean(L)), 1), contrast_std=round(float(np.mean(C)), 1), lab_b_mean=round(float(np.mean(B)), 1),
                frac_px_L_lt15=round(float(np.mean(dk)), 3), frac_px_L_gt95=round(float(np.mean(cl)), 4))


def beats_per_min(frames2s: np.ndarray) -> float:
    """Phase-1 calibrated change detector on 1-frame-per-2-s samples (bhattacharyya>0.4 or corr<-0.1)."""
    H, G = [], []
    for f in frames2s:
        bgr = cv2.cvtColor(f, cv2.COLOR_RGB2BGR); hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        hh = cv2.calcHist([hsv], [0, 1, 2], None, [12, 6, 6], [0, 180, 0, 256, 0, 256]); cv2.normalize(hh, hh); H.append(hh)
        g = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (48, 27)).astype(np.float32).ravel(); g = (g - g.mean()) / (g.std() + 1e-6); G.append(g)
    ch = 0
    for i in range(1, len(H)):
        if cv2.compareHist(H[i - 1], H[i], cv2.HISTCMP_BHATTACHARYYA) > 0.4 or float(np.dot(G[i - 1], G[i]) / len(G[i])) < -0.1:
            ch += 1
    return round(ch / (len(H) * 2) * 60, 2)


def contact_sheet(frames: np.ndarray, step_s: float, out: Path, cols=6):
    h, w = frames.shape[1:3]
    rows = (len(frames) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * w, rows * h), (30, 30, 30))
    d = ImageDraw.Draw(sheet); f = pil_font(16)
    for k, fr in enumerate(frames):
        x, y = (k % cols) * w, (k // cols) * h
        sheet.paste(Image.fromarray(fr), (x, y))
        t = k * step_s + step_s / 2
        d.rectangle([x, y, x + 56, y + 19], fill=(0, 0, 0)); d.text((x + 3, y + 1), f"{int(t // 60):02d}:{t % 60:04.1f}", fill=(255, 230, 0), font=f)
    sheet.save(out, quality=88)


def overlay_collisions(layout: list[dict]) -> list[dict]:
    hits = []
    for i in range(len(layout)):
        for j in range(i + 1, len(layout)):
            a, b = layout[i], layout[j]
            if a["t1"] <= b["t0"] or b["t1"] <= a["t0"]:
                continue
            ax, ay, aw, ah = a["box"]; bx, by, bw, bh = b["box"]
            if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                if {a["tpl"], b["tpl"]} == {"endcard", "logo"}:
                    continue
                if "endcard" in (a["tpl"], b["tpl"]) or "scrim" in (a["tpl"], b["tpl"]):
                    continue
                hits.append(dict(a=a["tpl"], b=b["tpl"], t=[max(a["t0"], b["t0"]), min(a["t1"], b["t1"])]))
    return hits


KEEPOUT_EXEMPT = {"subtitle", "scrim", "logo", "credit", "endcard"}   # fixed-position chrome; designed overlays are checked


def overlay_keepout(layout: list[dict], keepout: dict, spans: list[dict], fps: int, max_frac=0.02) -> list[dict]:
    """Designed overlays (readout, keycard, label, stamp, plate, title) must not cover the shot's key 3D objects.
    keepout = {shot: {obj: [[x0,y0,x1,y1] | None per frame]}} in 1920x1080 pixels (projected in Blender).
    A hit = intersection larger than max_frac of the overlay's area on any frame where both are visible."""
    sp = {s["id"]: s for s in spans}
    hits = []
    for l in layout:
        if l["tpl"] in KEEPOUT_EXEMPT or l.get("shot") not in keepout:
            continue
        s = sp[l["shot"]]
        x, y, w, h = l["box"]
        f0 = max(0, int((l["t0"] - s["t0"]) * fps))
        f1 = max(f0, int((min(l["t1"], s["t1"]) - s["t0"]) * fps))
        for name, boxes in keepout[l["shot"]].items():
            if name in (l.get("allow_over") or []):     # intentionally placed over this object (e.g. labels on a lattice)
                continue
            worst, at = 0.0, None
            for i, b in enumerate(boxes[f0:f1]):
                if not b:
                    continue
                ix = max(0.0, min(x + w, b[2]) - max(x, b[0]))
                iy = max(0.0, min(y + h, b[3]) - max(y, b[1]))
                fr = ix * iy / max(1.0, w * h)
                if fr > worst:
                    worst, at = fr, round(s["t0"] + (f0 + i) / fps, 2)
            if worst > max_frac:
                hits.append(dict(tpl=l["tpl"], shot=l["shot"], obj=name, overlap=round(worst, 3), t=at))
    return hits


def double_sfx(events: list[dict], window: float = 0.08) -> list[dict]:
    """The same sound cue twice within `window` seconds (a double hit), ignoring suppressed events."""
    live = sorted((e for e in events if not e.get("suppressed")), key=lambda e: e["t"])
    hits = []
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if b["t"] - a["t"] > window:
                break
            if b["cue"] == a["cue"]:
                hits.append(dict(cue=a["cue"], t=round(a["t"], 3), dt=round(b["t"] - a["t"], 3)))
    return hits


def safe_area(layout, margin=20) -> list[dict]:
    bad = []
    for l in layout:
        x, y, w, h = l["box"]
        if l["tpl"] in ("endcard", "scrim"):
            continue
        if x < margin or y < margin or x + w > 1920 - margin or y + h > 1080 - margin:
            bad.append(dict(tpl=l["tpl"], box=l["box"]))
    return bad


def advisories(shots) -> dict:
    """Non-blocking checks (V2 3.1.4): reported in the QA summary, never an exit code."""
    from .schemas import scale_tier
    tiers = [scale_tier(sh) for sh in shots]
    return {"macro_establishing_shot": len(shots) < 6 or "macro" in tiers}


MASTER_CHECKS = ("loudness_-14±0.4", "true_peak_le_-1.5", "lra_in_2.5_to_6.5")    # failures -> exit code 5 (others 6)
LRA_RANGE = (2.5, 6.5)   # V2 6.2: natural documentary dynamics (V1 capped LRA at 3 LU and flattened the music)
COVERAGE_MIN = 0.85
END_CARD_EST_S = 4.0


def script_estimate_s(script, cps: float = 5.1) -> float:
    """Expected film length from the script alone: speech at `cps` + pauses + chapter breaths + lead-in + end card."""
    from .timeline import LEAD_IN, PAUSE
    t = LEAD_IN + END_CARD_EST_S
    for ch in script.chapters:
        for i, ln in enumerate(ch.lines):
            t += count_chars(ln.spoken()) / cps + ln.hush_before
            t += ch.breath_after if i == len(ch.lines) - 1 else PAUSE[ln.pause_after]
    return t


def target_duration(ep) -> tuple[float, float, str]:
    """00_brief.yaml target_duration [min, max] if set, else the script estimate +-25 % (no fixed 30-75 s cap)."""
    if ep.brief.target_duration:
        a, b = ep.brief.target_duration
        return float(a), float(b), "brief"
    e = script_estimate_s(ep.script)
    return round(e * 0.75, 1), round(e * 1.25, 1), f"script estimate {e:.1f} s +-25%"


def narrative_coverage(present, fps: float, tl: dict, ep, end_t0: float) -> dict:
    """Share of the narrative span (first spoken line -> end card) with words on screen, from pixels.
    Excluded as deliberate silence: chapter breaths (designed musical pauses) and hush_before windows.
    The title-card line counts as covered: its words are on screen as the title."""
    title_lines = {lid for sh in ep.storyboard.shots if sh.type == "TITLE_CARD" for lid in sh.lines}
    a0 = tl["lines"][0]["t0"]
    excl = [tuple(c["breath"]) for c in tl.get("chapters", [])] + [tuple(h) for h in tl.get("hush", [])]
    title_w = [(l["t0"], l["t1"]) for l in tl["lines"] if l["id"] in title_lines]
    n = cov = 0
    for k, p in enumerate(present):
        t = k / fps
        if t < a0 or t >= end_t0 or any(x <= t < y for x, y in excl):
            continue
        n += 1
        cov += bool(p) or any(x <= t < y for x, y in title_w)
    from .compose import subtitle_windows
    span = end_t0 - a0
    ex = sum(max(0.0, min(b, end_t0) - max(a, a0)) for a, b in excl)
    plan = sum(max(0.0, min(b, end_t0) - max(a, a0)) for a, b in subtitle_windows(tl["lines"]))
    return dict(measured=round(cov / max(1, n), 3), plan=round(plan / max(1e-6, span - ex), 3),
                span=[round(a0, 2), round(end_t0, 2)], excluded_s=round(ex, 2))


def shot_luma(ep, tl: dict, f05: np.ndarray, blackouts: list) -> dict:
    """Per-shot mean L* on the 2 fps samples, leaving out designed darkness: fades through black at the shot's
    edges and blackout windows. -> {shot: L* | None}."""
    shots, spans = ep.storyboard.shots, tl["shots"]
    out = {}
    for i, (sh, sp) in enumerate(zip(shots, spans)):
        a, b = sp["t0"], sp["t1"]
        if sh.transition_in == "fade_black" or i == 0:
            a += 0.5
        if i + 1 < len(shots) and shots[i + 1].transition_in == "fade_black":
            b -= 0.4
        vals = []
        for k in range(int(np.ceil(a * 2)), int(np.floor(b * 2)) + 1):
            t = k / 2
            if k < len(f05) and a <= t < b and not any(x0 - 0.1 <= t <= x1 + 0.1 for x0, x1 in blackouts):
                lab = cv2.cvtColor(f05[k], cv2.COLOR_RGB2LAB)
                vals.append(float(lab[..., 0].astype(np.float32).mean() * 100 / 255))
        out[sh.id] = round(float(np.mean(vals)), 1) if vals else None
    return out


def luma_consistency(ep, tl: dict, f05: np.ndarray, qt: dict, blackouts: list) -> dict:
    """V2 6.1 per_shot_luma_consistent: every shot (except BLACKOUT shots) inside the style's per-shot L* band
    (no crushed-black shots: L* >= 16) and no jump > max_adjacent_luma_jump between neighbours."""
    lo, hi = qt["per_shot_luma_min_max"]
    jump = qt["max_adjacent_luma_jump"]
    L = shot_luma(ep, tl, f05, blackouts)
    probs, prev = [], None
    for sh in ep.storyboard.shots:
        v = L.get(sh.id)
        if v is None or sh.type == "BLACKOUT":
            prev = None
            continue
        if not lo <= v <= hi:
            probs.append(dict(shot=sh.id, issue="L* outside band", L=v, band=[lo, hi]))
        if prev is not None and abs(v - prev[1]) > jump:
            probs.append(dict(shot=sh.id, issue="luma cliff", L=v, prev=prev[0], prev_L=prev[1], max_jump=jump))
        prev = (sh.id, v)
    vals = [v for v in L.values() if v is not None]
    return dict(per_shot=L, range=[min(vals), max(vals)] if vals else None, problems=probs)


def frame_at(path: str, t: float) -> np.ndarray | None:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    pr = _probe(path)
    v = next(s for s in pr["streams"] if s["codec_type"] == "video")
    W, H = int(v["width"]), int(v["height"])
    if len(p.stdout) < W * H * 3:
        return None
    return np.frombuffer(p.stdout[: W * H * 3], np.uint8).reshape(H, W, 3)


def subtitle_contrast(path: str, layout: list[dict], style: dict) -> dict:
    """V2 6.1 subtitle_bg_contrast_ok: on the finished video, at two moments of every subtitle, the luminance of
    the pixels just behind the text (p90 inside the subtitle box, outside glyphs and halo; scrim included) must give
    the style's ink colour a contrast ratio >= min_subtitle_contrast_ratio (WCAG 4.5:1)."""
    from .compose import hex_luminance, subtitle_background
    need = style["qa_targets"]["min_subtitle_contrast_ratio"]
    lt = hex_luminance(style["typography_2d"]["colors"]["white"])
    rows = []
    for l in layout:
        if l["tpl"] != "subtitle" or not l.get("png"):
            continue
        worst = None
        for t in (l["t0"] + 0.3, (l["t0"] + l["t1"]) / 2):
            fr = frame_at(path, t)
            lb = subtitle_background(fr, l["box"], l["png"]) if fr is not None else None
            if lb is not None:
                r = (lt + 0.05) / (lb + 0.05)
                worst = r if worst is None else min(worst, r)
        rows.append(dict(t0=l["t0"], ratio=round(worst, 2) if worst else None))
    bad = [r for r in rows if r["ratio"] is not None and r["ratio"] < need]
    measured = [r["ratio"] for r in rows if r["ratio"] is not None]
    return dict(ok=bool(measured) and not bad, min_ratio=min(measured) if measured else None, need=need, failing=bad,
                n=len(rows))


def sources_check(ep, out: dict) -> list[str]:
    from . import sources
    led = sources.load(ep.root)
    doc_ids = [p.params["image"].get("data", {}).get("source_id") for sh in ep.storyboard.shots for p in sh.props
               if isinstance(p.params.get("image"), dict) and p.params["image"].get("tex") == "doc_page"]
    if led is None and not any(doc_ids):
        return []                                         # V1 episode without a ledger: nothing to check
    return sources.check(led, out.get("audio"), [d for d in doc_ids if d] + (["<doc_page without source_id>"] if None in doc_ids else []))


def run_qa(ep, tl: dict, out: dict, quality: str, style: dict | None = None) -> dict:
    """style: the resolved modeling style; its qa_targets set the image bands (default style when None)."""
    if style is None:
        from .modeling_style import resolve
        style = resolve()
    qt = style["qa_targets"]
    path = out["video"]
    pr = _probe(path)
    v = next(s for s in pr["streams"] if s["codec_type"] == "video")
    a = next(s for s in pr["streams"] if s["codec_type"] == "audio")
    dur = float(pr["format"]["duration"])
    loud = loudness(path)
    sil = silences(path)
    end_t0 = next((sp["t0"] for sh, sp in zip(ep.storyboard.shots, tl["shots"]) if sh.type == "END_CARD"), dur)
    bad_sil = [s for s in sil if s[1] >= 1.5 and s[0] < end_t0]
    pres: list = []
    onsets, sub_cov = subtitle_onsets(path, v["width"], v["height"], presence=pres)
    ncov = narrative_coverage(pres[0], 10, tl, ep, end_t0)
    tmin, tmax, tsrc = target_duration(ep)
    title_lines = {lid for sh in ep.storyboard.shots if sh.type == "TITLE_CARD" for lid in sh.lines}
    expected = [l["t0"] for l in tl["lines"] if l["id"] not in title_lines]
    errs = [min(abs(o - e) for o in onsets) if onsets else 9.9 for e in expected]
    f05 = frames_at(path, 2)
    f2s = frames_at(path, 0.5)
    stats = image_stats(f05)
    per_shot = {}
    for sh, sp in zip(ep.storyboard.shots, tl["shots"]):
        sel = f05[int(sp["t0"] * 2):max(int(sp["t0"] * 2) + 1, int(sp["t1"] * 2))]
        per_shot[sh.id] = dict(type=sh.type, dur=round(sp["t1"] - sp["t0"], 2), **image_stats(sel))
    luma = luma_consistency(ep, tl, f05, qt, out.get("blackouts", []))
    contrast = subtitle_contrast(path, out["layout"], style)
    src_problems = sources_check(ep, out)
    sheet = ep.path("qa", f"contact_sheet_{quality}.jpg")
    contact_sheet(frames_at(path, 1, W=320, H=180), 1.0, sheet, cols=8)
    col = overlay_collisions(out["layout"])
    unsafe = safe_area(out["layout"])
    ko = overlay_keepout(out["layout"], out.get("keepout", {}), tl["shots"], tl["fps"])
    n_keepout = sum(len(v) for v in out.get("keepout", {}).values())
    from .strips import black_intervals, expected_black, make_strips, unexpected_black
    strips = make_strips(path, ep, tl, ep.dir("qa") / "strips")
    black = black_intervals(path)
    black_bad = unexpected_black(black, expected_black(ep, tl, out.get("blackouts", [])))
    pre = {}
    for g in ("lint", "readcheck", "keepout", "collision", "asr", "provenance"):   # pre-render gate reports
        f = ep.dir("qa") / f"{g}.json"
        pre[g] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    lens = [count_chars(l["text"]) for l in tl["lines"]]
    chars = sum(lens); speech = sum(l["t1"] - l["t0"] for l in tl["lines"])
    gaps = [b["t0"] - a["t1"] for a, b in zip(tl["lines"][:-1], tl["lines"][1:])]
    shots = ep.storyboard.shots
    checks = {
        "spec_1080p30": (v["width"], v["height"]) == (1920, 1080) and v["r_frame_rate"] == "30/1",
        "duration_in_target": tmin <= dur <= tmax,
        "subtitle_coverage_ge_85pct": ncov["measured"] >= COVERAGE_MIN,
        "shot_types_ge5": len({s.type for s in shots}) >= 5,
        "loudness_-14±0.4": abs(loud["I_LUFS"] + 14) <= 0.4,
        "true_peak_le_-1.5": loud["true_peak_dBFS"] <= -1.5,
        "lra_in_2.5_to_6.5": LRA_RANGE[0] <= loud["LRA_LU"] <= LRA_RANGE[1],
        "no_unplanned_silence_ge1.5s": not bad_sil,
        "subtitle_onset_err_le_0.15s": max(errs) <= 0.15 if errs else False,
        "no_overlay_collisions": not col,
        "overlays_in_safe_area": not unsafe,
        "overlays_clear_of_keepout": n_keepout > 0 and not ko,
        "no_double_sfx": not double_sfx(out.get("sfx", [])),
        "no_unexpected_black": not black_bad,
        "action_strips_generated": len(strips) > 0,
        "external_srt_not_named_like_video": Path(out["srt"]).stem != Path(path).stem,
        "line_len_le_max": max(lens) <= ep.script.max_line_chars,
        "luma_mean_in_style_band": qt["luma_mean_range"][0] <= stats["luma_mean"] <= qt["luma_mean_range"][1],
        "clip_frac_in_style_limit": stats["frac_px_L_gt95"] < qt["clip_frac_max"],
        "per_shot_luma_consistent": not luma["problems"],
        "subtitle_bg_contrast_ok": contrast["ok"],
        "sources_credited": not src_problems,
    }
    from .schemas import scale_tier
    summary = dict(video=path, duration=round(dur, 2), scale_tiers={sh.id: scale_tier(sh) for sh in shots},
                   advisories=advisories(shots), size=f"{v['width']}x{v['height']}", fps=v["r_frame_rate"],
                   audio=f"{a['sample_rate']}Hz/{a['channels']}ch", loudness=loud, n_shots=len(shots),
                   shot_types=sorted({s.type for s in shots}), mean_shot_s=round(dur / len(shots), 2),
                   speech_cps=round(chars / speech, 2), line_gap_median=round(float(np.median(gaps)), 2),
                   subtitle_coverage=ncov["measured"], subtitle_coverage_detail=ncov, subtitle_coverage_film=round(sub_cov, 3),
                   target_duration=dict(min=tmin, max=tmax, source=tsrc),
                   subtitle_onset_err_max=round(max(errs), 3) if errs else None,
                   subtitle_onset_err_mean=round(float(np.mean(errs)), 3) if errs else None,
                   silences=sil, image=stats, beats_per_min=beats_per_min(f2s),
                   checks=checks, passed=sum(checks.values()), total=len(checks))
    from .modeling_style import focal_advice
    summary["luma_consistency"] = luma
    summary["subtitle_contrast"] = contrast
    summary["sources"] = dict(problems=src_problems)
    summary["style"] = dict(id=style["id"], hash=style["hash"][:12], luma_mean_range=qt["luma_mean_range"],
                            clip_frac_max=qt["clip_frac_max"], lens_outside_band=focal_advice(style, shots, scale_tier))
    return dict(summary=summary, per_shot=per_shot, overlay_collisions=col, unsafe_overlays=unsafe, keepout_hits=ko,
                subtitle_onsets=onsets, contact_sheet=str(sheet), black=dict(found=black, unexpected=black_bad),
                action_strips=strips, pre_render_gates=pre)
