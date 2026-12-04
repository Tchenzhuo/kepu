"""Final compositing: shot frames + post look + transitions + typography overlays + audio -> mp4/srt.

Overlays are positioned in 1920x1080 design space and scaled to the render size. Everything time-related comes
from 04_timeline.json, so subtitles are frame-accurate to the TTS clip of each line by construction.

Compositing is incremental (P0-4): each shot becomes a cached, content-keyed H.264 segment (`kepu/segment.py`);
only missing segments are rendered (in parallel), then all segments are concatenated without re-encoding and the
audio is re-mixed (seconds). A one-line script edit re-composites only the shot(s) whose pixels change.
"""
from __future__ import annotations

import json
import os
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from .audio import AUTO_SFX, mix
from .cache import Ledger, Timer, file_hash, h
from .segment import canonical_window, leader_end, render_segment, segment_key   # noqa: F401  (leader_end re-exported)
from .timeexpr import resolve

FADE_IN, FADE_OUT = 0.22, 0.18
CRF = {"final": 19, "preview": 22}


def _srt_time(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(tl, path: Path):
    rows = []
    for i, l in enumerate(tl["lines"], 1):
        rows.append(f"{i}\n{_srt_time(l['t0'])} --> {_srt_time(l['t1'])}\n{l['text']}\n")
    path.write_text("\n".join(rows), encoding="utf-8")


SUB_LEAD, SUB_HOLD = 0.04, 0.10   # subtitle appears slightly before the voice and lingers slightly after


def subtitle_windows(lines: list[dict]) -> list[tuple[float, float]]:
    """On-screen window per line. A subtitle ends where the next one starts (the next appears SUB_LEAD early):
    consecutive subtitles touch but never overlap, whatever the (frame-quantised) gap between lines."""
    out = []
    for i, l in enumerate(lines):
        t1 = l["t1"] + SUB_HOLD
        if i + 1 < len(lines):
            t1 = min(t1, lines[i + 1]["t0"] - SUB_LEAD)
        out.append((l["t0"] - SUB_LEAD, t1))
    return out


def subtitle_anchors(lines: list[dict], fps: int) -> list[tuple[tuple[int, float], tuple[int, float]]]:
    """Same rule as subtitle_windows, expressed as (frame, offset-seconds) pairs so that times relative to any
    shot can be computed from integer frame differences (bit-identical when only the shot's position moves)."""
    out = []
    for i, l in enumerate(lines):
        end = (l["f1"], SUB_HOLD)
        if i + 1 < len(lines):
            nxt = (lines[i + 1]["f0"], -SUB_LEAD)
            if nxt[0] + nxt[1] * fps < end[0] + end[1] * fps:
                end = nxt
        out.append(((l["f0"], -SUB_LEAD), end))
    return out


def subtitle_path(out_dir: Path, quality: str, voice_id: str) -> Path:
    """External subtitles are named subtitles_<lang>.srt, never like the video: a player would auto-load a
    same-name .srt on top of the burned-in subtitles (double subtitles)."""
    lang = (voice_id or "zh").split("-")[0] or "zh"
    return Path(out_dir) / (f"subtitles_{lang}.srt" if quality == "final" else f"subtitles_{lang}_preview.srt")


def _workers(n_jobs: int) -> tuple[int, int]:
    cpu = os.cpu_count() or 4
    w = max(1, min(n_jobs, 8, cpu // 2))
    return w, max(1, cpu // w)


SFX_DEDUPE_S = 0.08   # an automatic overlay sound this close to a hand-placed one is suppressed (double hits)


def music_textures(ep) -> dict:
    """BGM texture per chapter: storyboard music map > Chapter.music > the chapter role's default."""
    from .music.arrange import ROLE_TEXTURE
    return {c.id: (ep.storyboard.music.get(c.id) or c.music or ROLE_TEXTURE.get(c.role, "curious")) for c in ep.script.chapters}


def endcard_data(ep, tl: dict, data: dict) -> dict:
    """End-card credits come from SOURCES.jsonl (+ the sample libraries the score uses), never from a fixed text."""
    from . import sources
    led = sources.load(ep.root)
    if not led:
        return data
    try:
        music = sources.music_used(tl, music_textures(ep))
    except Exception:
        music = []
    return dict(data, credits=sources.endcard_credits(led, music))


def overlay_specs(ep, tl: dict, ov) -> dict:
    """Overlay layers, sfx events and blackouts as data (absolute times + (frame, offset) anchors). Needs no 3D
    render, so text gates (readcheck) run before anything is rendered."""
    shots = ep.storyboard.shots
    spans = tl["shots"]
    fps = tl["fps"]
    rng = np.random.default_rng(3)          # audio pans only (grain is seeded per shot-local frame in segment.py)
    specs: list[dict] = []
    sfx_events, blackouts, bo_anchor = [], [], []
    png_hash: dict[str, str] = {}

    # every time is (frame, offset-seconds): relative times come from integer frame differences
    def spec(meta, s0, s1, fin=FADE_IN, fout=FADE_OUT, anchor=None, shot=None, tpl="", data=None, pass_=False, allow_over=(),
             copy=None):
        if meta["png"] not in png_hash:
            png_hash[meta["png"]] = file_hash(Path(meta["png"]))
        specs.append(dict(png=meta["png"], png_hash=png_hash[meta["png"]], x=meta["x"], y=meta["y"],
                          box=[meta["x"], meta["y"], meta["w"], meta["h"]], s0=s0, s1=s1,
                          t0=s0[0] / fps + s0[1], t1=s1[0] / fps + s1[1], fin=fin, fout=fout, anchor=anchor, shot=shot,
                          tpl=tpl, data=data or {}, pass_=pass_, allow_over=list(allow_over), copy=copy))

    end_f0 = next((sp["f0"] for sh, sp in zip(shots, spans) if sh.type == "END_CARD"), spans[-1]["f1"])
    spec(ov.screen("logo", dict(name=ep.brief.brand.name)), (0, 0.5), (end_f0, 0.0), fin=0.5, fout=0.4, tpl="logo",
         data=dict(name=ep.brief.brand.name))
    title_lines = {lid for sh in shots if sh.type == "TITLE_CARD" for lid in sh.lines}
    lines = tl["lines"]
    for l, (s0, s1) in zip(lines, subtitle_anchors(lines, fps)):
        if l["id"] not in title_lines:
            spec(ov.screen("subtitle", dict(text=l["text"])), s0, s1, fin=0.10, fout=0.10, tpl="subtitle", data=dict(text=l["text"]))
    for sh, sp in zip(shots, spans):
        for oc in sh.overlays:
            a = resolve(oc.at, sp, tl)
            b = resolve(oc.until, sp, tl, start=a)
            data = endcard_data(ep, tl, oc.data) if oc.tpl == "endcard" else oc.data
            spec(ov.screen(oc.tpl, data), (sp["f0"], a), (sp["f0"], b), fin=0.6 if oc.tpl == "endcard" else FADE_IN,
                 anchor=oc.anchor, shot=sh.id, tpl=oc.tpl, data=data, pass_=oc.pass_, allow_over=oc.allow_over,
                 copy=oc.copy_)
            snd = AUTO_SFX.get(oc.tpl) if oc.sfx == "auto" else oc.sfx
            if snd:
                sfx_events.append(dict(cue=snd, t=sp["t0"] + a, gain_db=-3, pan=0.2, origin="auto", shot=sh.id, src=oc.tpl))
        for c in sh.sfx:
            a = resolve(c.at, sp, tl) + c.t_offset
            sfx_events.append(dict(cue=c.cue, t=sp["t0"] + a, gain_db=c.gain_db, pan=float(rng.uniform(-0.3, 0.3)),
                                   origin="explicit", shot=sh.id))
        if sh.post.get("blackout"):
            a = resolve(sh.post["blackout"][0], sp, tl)
            b = resolve(sh.post["blackout"][1], sp, tl, start=a)
            blackouts.append([sp["t0"] + a, sp["t0"] + b])
            bo_anchor.append(((sp["f0"], a), (sp["f0"], b)))
    explicit = [e["t"] for e in sfx_events if e["origin"] == "explicit"]
    for e in sfx_events:
        if e["origin"] == "auto" and any(abs(e["t"] - t) <= SFX_DEDUPE_S for t in explicit):
            e["suppressed"] = f"hand-placed sfx within {SFX_DEDUPE_S}s"
    layout = [dict(tpl=s_["tpl"], t0=round(s_["t0"], 3), t1=round(s_["t1"], 3), box=s_["box"], shot=s_["shot"],
                   allow_over=s_["allow_over"], png=s_["png"]) for s_ in specs]
    return dict(specs=specs, sfx_events=sfx_events, blackouts=blackouts, bo_anchor=bo_anchor, layout=layout)


# ----------------------------------------------------------------------------- adaptive subtitle scrim (V2 6.1)
SCRIM_TARGET = 5.0        # contrast the scrim aims for (the QA gate is the style's min_subtitle_contrast_ratio, 4.5)
SCRIM_MAX = 0.7
SCRIM_GROUP_GAP = 0.6     # consecutive subtitles of one shot closer than this share one scrim (no pumping)


def rel_luminance(rgb: np.ndarray) -> np.ndarray:
    """WCAG relative luminance of sRGB pixels (0..255)."""
    c = rgb.astype(np.float32) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * c[..., 0] + 0.7152 * c[..., 1] + 0.0722 * c[..., 2]


def hex_luminance(hex_: str) -> float:
    x = hex_.lstrip("#")
    return float(rel_luminance(np.array([[int(x[i:i + 2], 16) for i in (0, 2, 4)]], np.uint8))[0])


def subtitle_background(frame_rgb: np.ndarray, box: list, png: str, p: float = 90, composite: bool = False,
                        scrim: float = 0.0) -> float | None:
    """p-th percentile luminance of the pixels around a subtitle's glyphs (inside its box, where the subtitle's own
    alpha < 50 %). composite=True first lays a black scrim of opacity `scrim` and then the subtitle (glyphs + dark
    halo) over a raw render frame - blended on the encoded pixel values, as the compositor does - so compose
    predicts what QA later measures on the finished film."""
    Hh, Ww = frame_rgb.shape[:2]
    k = Ww / 1920.0
    x, y, w, h_ = box
    x0, y0, x1, y1 = int(x * k), int(y * k), int((x + w) * k), int((y + h_) * k)
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(Ww, x1), min(Hh, y1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    a = cv2.imread(png, cv2.IMREAD_UNCHANGED)
    if a is None or a.shape[2] < 4:
        return None
    al = cv2.resize(a[..., 3], (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)
    mask = al < 128
    if mask.sum() < 20:
        return None
    crop = frame_rgb[y0:y1, x0:x1].astype(np.float32)
    if composite:
        crop = crop * (1.0 - scrim)
        rgb = cv2.resize(a[..., :3][..., ::-1], (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA).astype(np.float32)
        k = (al.astype(np.float32) / 255.0)[..., None]
        crop = crop * (1 - k) + rgb * k
    return float(np.percentile(rel_luminance(crop)[mask], p))


def add_scrims(specs: list[dict], tl: dict, dirs: dict, style: dict, ov) -> tuple[list[dict], list[dict]]:
    """Insert a soft scrim under each group of subtitles whose rendered background is too bright for the style's
    ink colour. Opacity = max(style base, what reaches SCRIM_TARGET), quantised to 0.05. Background is measured on
    the 3D/web frames behind the text before anything is composited."""
    typo = style.get("typography_2d") or {}
    base = float((typo.get("subtitle") or {}).get("scrim", 0.0))
    lt = hex_luminance((typo.get("colors") or {}).get("white", "#f4f1ea"))
    lb_max = (lt + 0.05) / SCRIM_TARGET - 0.05
    fps = tl["fps"]
    spans = tl["shots"]

    steps = [round(0.05 * k, 2) for k in range(int(SCRIM_MAX / 0.05) + 1)]

    def need(s_):
        mid_vals = []
        for t in (s_["t0"] + 0.25, (s_["t0"] + s_["t1"]) / 2, s_["t1"] - 0.2):
            sp = next((x for x in spans if x["t0"] <= t < x["t1"]), None)
            if sp is None or sp["id"] not in dirs:
                continue
            f = Path(dirs[sp["id"]]) / f"f_{min(sp['frames'], max(1, int(round((t - sp['t0']) * fps)) + 1)):05d}.jpg"
            im = cv2.imread(str(f))
            if im is None:
                continue
            rgb = im[..., ::-1]
            a = next((x for x in steps if (subtitle_background(rgb, s_["box"], s_["png"], composite=True, scrim=x)
                                           or 0.0) <= lb_max), SCRIM_MAX)        # weakest band that reaches the target
            mid_vals.append(a)
        if not mid_vals:
            return base
        return max(base, max(mid_vals))

    def shot_of(s_):
        t = (s_["t0"] + s_["t1"]) / 2
        return next((x["id"] for x in spans if x["t0"] <= t < x["t1"]), None)

    subs = sorted([s_ for s_ in specs if s_["tpl"] == "subtitle"], key=lambda s_: s_["t0"])
    groups, cur = [], []
    for s_ in subs:
        if cur and (s_["t0"] - cur[-1]["t1"] > SCRIM_GROUP_GAP or shot_of(s_) != shot_of(cur[-1])):
            groups.append(cur); cur = []
        cur.append(s_)
    if cur:
        groups.append(cur)
    out_specs, layout, before = list(specs), [], {}
    for g in groups:
        a = min(SCRIM_MAX, max(need(s_) for s_ in g))
        a = round(np.ceil(a * 20 - 1e-6) / 20, 2)
        if a < 0.05:
            continue
        from .overlays import SCRIM_FEATHER
        w = int(min(1900, max(s_["box"][2] for s_ in g) + 2 * (SCRIM_FEATHER + 20)))
        meta = ov.screen("scrim", dict(w=w, a=a))
        first, last = g[0], g[-1]
        sc = dict(png=meta["png"], png_hash=file_hash(Path(meta["png"])), x=meta["x"], y=meta["y"],
                  box=[meta["x"], meta["y"], meta["w"], meta["h"]], s0=first["s0"], s1=last["s1"], t0=first["t0"], t1=last["t1"],
                  fin=first["fin"], fout=last["fout"], anchor=None, shot=None, tpl="scrim", data=dict(w=w, a=a),
                  pass_=True, allow_over=[], copy=None)
        before[id(first)] = sc
        layout.append(dict(tpl="scrim", t0=round(sc["t0"], 3), t1=round(sc["t1"], 3), box=sc["box"], shot=None,
                           allow_over=[], png=sc["png"], alpha=a))
    ordered = []
    for s_ in out_specs:                       # each scrim is drawn just before (under) its first subtitle
        if id(s_) in before:
            ordered.append(before[id(s_)])
        ordered.append(s_)
    return ordered, layout


def plan_compose(ep, tl: dict, dirs: dict, style: dict, ov, quality: str, W: int, H: int, probes: dict | None = None) -> dict:
    """Everything compose needs, as data: overlay layout, sfx events, blackouts, keepout boxes and one
    shot-relative segment job (+ cache key) per shot. No pixels are produced here."""
    shots = ep.storyboard.shots
    spans = tl["shots"]
    fps = tl["fps"]
    sc = W / 1920.0
    P = style.get("post", {})
    o = overlay_specs(ep, tl, ov)
    specs, sfx_events, blackouts, bo_anchor, layout = o["specs"], o["sfx_events"], o["blackouts"], o["bo_anchor"], o["layout"]
    specs, scrim_layout = add_scrims(specs, tl, dirs, style, ov)
    layout = layout + scrim_layout

    probes = probes or {}
    from .render3d import keepout_boxes_1080
    keepout = keepout_boxes_1080(probes, shots)

    # ------------------------------------------------------------------ per-shot segment jobs (shot-relative)
    jobs = []
    rel = lambda st, f0: (st[0] - f0) / fps + st[1]
    for i, (sh, sp) in enumerate(zip(shots, spans)):
        n, f0 = sp["frames"], sp["f0"]
        lay = []
        for s_ in specs:
            win = canonical_window(rel(s_["s0"], f0), rel(s_["s1"], f0), s_["fin"], s_["fout"], n, fps)
            if win:
                lay.append(dict(png=s_["png"], png_hash=s_["png_hash"], x=s_["x"], y=s_["y"], t0=win[0], t1=win[1],
                                fin=s_["fin"], fout=s_["fout"], anchor=s_["anchor"] if s_["shot"] == sh.id else None))
        bo = [[round(max(0.0, rel(a, f0)), 6), round(min(n / fps, rel(b, f0)), 6)] for a, b in bo_anchor
              if rel(b, f0) >= 0 and rel(a, f0) <= (n - 1) / fps]
        dissolve = sh.transition_in == "dissolve" and i > 0
        job = dict(shot=sh.id, frames=n, fps=fps, W=W, H=H, sc=sc, crf=CRF.get(quality, 22),
                   dir=str(dirs[sh.id]), render=Path(dirs[sh.id]).name,
                   dissolve=dissolve, prev_dir=str(dirs[shots[i - 1].id]) if dissolve else None,
                   prev_render=Path(dirs[shots[i - 1].id]).name if dissolve else None,
                   prev_frames=spans[i - 1]["frames"] if dissolve else None,
                   fade_in_black=sh.transition_in == "fade_black",
                   fade_out_black=i + 1 < len(shots) and shots[i + 1].transition_in == "fade_black",
                   film_start=i == 0, blackouts=bo, post=P, pov=bool(sh.post.get("pov")),
                   exposure=float(sh.post.get("exposure", 0.0)),
                   grain_seed=int(h(sh.id), 16) % 12, film_grain=int(P.get("film_grain", 0)), layers=lay,
                   probe_dir=str(probes[sh.id]) if sh.id in probes else None,
                   probe=Path(probes[sh.id]).name if sh.id in probes else None)
        jobs.append((job, segment_key(job)))
    return dict(layout=layout, sfx_events=sfx_events, blackouts=blackouts, keepout=keepout, jobs=jobs)


def compose(ep, tl: dict, dirs: dict, style: dict, ov, L: Ledger, quality: str, probes: dict | None = None) -> dict:
    out_dir = ep.dir("10_out")
    out_dir.mkdir(exist_ok=True)
    seg_dir = ep.root / ".cache" / "segments" / quality
    seg_dir.mkdir(parents=True, exist_ok=True)
    first = sorted(Path(dirs[ep.storyboard.shots[0].id]).glob("f_*.jpg"))[0]
    H, W = cv2.imread(str(first)).shape[:2]
    plan = plan_compose(ep, tl, dirs, style, ov, quality, W, H, probes)
    layout, sfx_events, blackouts, keepout = plan["layout"], plan["sfx_events"], plan["blackouts"], plan["keepout"]
    (out_dir / f"overlay_layout_{quality}.json").write_text(json.dumps(layout, ensure_ascii=False, indent=1), encoding="utf-8")
    jobs, segs = [], []
    for job, key in plan["jobs"]:
        job["out"] = str(seg_dir / f"{job['shot']}_{key}.mp4")
        segs.append(job["out"])
        if Path(job["out"]).exists():
            L.log(f"compose.segment.{quality}", key, True, job["shot"])
        else:
            jobs.append((job, key))

    with Timer() as tm:
        if jobs:
            nw, threads = _workers(len(jobs))
            for job, _ in jobs:
                job["threads"] = threads
            if nw == 1:
                secs = [render_segment(j) for j, _ in jobs]
            else:
                with ProcessPoolExecutor(max_workers=nw) as ex:
                    secs = list(ex.map(render_segment, [j for j, _ in jobs]))
            for (job, key), s_ in zip(jobs, secs):
                L.log(f"compose.segment.{quality}", key, False, job["shot"], s_)
        video = out_dir / f"_video_{quality}.mp4"
        lst = seg_dir / f"_concat_{quality}.txt"
        lst.write_text("".join(f"file '{Path(p).as_posix()}'\n" for p in segs), encoding="utf-8")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(video)], check=True)
    L.log("compose.video", quality, False, f"{len(jobs)}/{len(segs)} segments rendered + concat", tm.secs)

    # ------------------------------------------------------------------ audio + master + mux
    with Timer() as ta:
        am = mix(tl, sfx_events, music_textures(ep), out_dir, blackouts, cache_dir=ep.root / ".cache" / "music")
    L.log("compose.audio", quality, False, "voice+music+sfx premaster", ta.secs)
    final = out_dir / ("final.mp4" if quality == "final" else "preview.mp4")
    with Timer() as tmx:
        from .master import master_and_mux
        mr = master_and_mux(am["raw"], video, final, out_dir)
    am.update(master=mr["master"], master_report=mr, output_i=mr["output_i"], output_tp=mr["output_tp"], output_lra=mr["output_lra"])
    L.log("compose.master", quality, False, f"{len(mr['attempts'])} pass(es), TP {mr['output_tp']} dBTP", tmx.secs)
    # external subtitles must NOT share the video's name: players would show them on top of the burned-in ones
    srt = subtitle_path(out_dir, quality, ep.brief.voice.voice_id)
    write_srt(tl, srt)
    for stale in (out_dir / "final.srt", out_dir / "preview.srt"):
        if stale.exists():
            stale.unlink()
    (out_dir / f"sfx_events_{quality}.json").write_text(json.dumps(sfx_events, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / f"audio_report_{quality}.json").write_text(json.dumps(am, ensure_ascii=False, indent=1), encoding="utf-8")
    return dict(video=str(final), srt=str(srt), W=W, H=H, layout=layout, sfx=sfx_events, audio=am, keepout=keepout,
                blackouts=blackouts)
