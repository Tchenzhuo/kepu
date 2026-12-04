"""Per-shot compositing segments (P0-4).

A segment = one shot's finished frames (3D frames + post look + transitions + overlays + leader lines), encoded to
its own H.264 file. compose() builds a plain-data job per shot, hashes it into a cache key, renders only the
missing segments (in parallel processes) and losslessly concatenates them.

Everything in a job is expressed RELATIVE TO THE SHOT START (overlay windows, blackouts, fades) and canonicalised
(a layer that is fully faded in before the shot starts looks the same however long before), so a timing change
earlier in the film does not invalidate later segments. Grain is indexed by the shot-local frame, never by a
film-wide counter. The key covers: the 3D render directory (itself content-keyed), overlay PNG pixel hashes,
positions, canonical windows, post settings, transition flags, encoder settings and this file's source.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .cache import code_version, h

LEADER_COLOR, DOT_COLOR = (0.84, 0.64, 0.29), (0.95, 0.92, 0.85)
GRAIN_BANK_SEED, GRAIN_BANK_N = 7, 12


# ----------------------------------------------------------------------------- building blocks
class Layer:
    """An overlay PNG with a fade-in/out window. Times are shot-relative seconds."""

    def __init__(self, spec: dict, scale: float):
        im = Image.open(spec["png"]).convert("RGBA")
        if scale != 1.0:
            im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
        a = np.asarray(im).astype(np.float32) / 255.0
        self.rgb = np.ascontiguousarray(a[..., :3])
        self.a = np.ascontiguousarray(np.repeat(a[..., 3:4], 3, axis=2))   # 3-channel: numpy (H,W,1) broadcasts are slow
        self.x, self.y = round(spec["x"] * scale), round(spec["y"] * scale)
        self.t0, self.t1, self.fin, self.fout = spec["t0"], spec["t1"], spec["fin"], spec["fout"]
        self.anchor = spec.get("anchor")

    def alpha(self, t):
        if t < self.t0 or t > self.t1:
            return 0.0
        return float(min(1.0, (t - self.t0) / self.fin, (self.t1 - t) / self.fout))

    def draw(self, frame: np.ndarray, k: float):
        if k <= 0:
            return
        H, W = frame.shape[:2]
        h_, w_ = self.a.shape[:2]
        x0, y0 = max(0, self.x), max(0, self.y)
        x1, y1 = min(W, self.x + w_), min(H, self.y + h_)
        if x1 <= x0 or y1 <= y0:
            return
        sa = self.a[y0 - self.y:y1 - self.y, x0 - self.x:x1 - self.x] * k
        roi = frame[y0:y1, x0:x1]
        roi += (self.rgb[y0 - self.y:y1 - self.y, x0 - self.x:x1 - self.x] - roi) * sa


def canonical_window(t0_rel: float, t1_rel: float, fin: float, fout: float, n_frames: int, fps: int):
    """Shot-relative [t0, t1] reduced to what is observable inside the shot: a layer that finished fading in before
    the shot starts is equivalent to t0 = -fin; one that fades out after it ends is equivalent to t1 = dur + fout.
    Returns None if the layer is never visible on any frame of the shot."""
    last = (n_frames - 1) / fps
    if t1_rel <= 1e-6 or t0_rel >= last - 1e-6:   # tolerance: a window that merely touches the shot is invisible
        return None
    return round(max(t0_rel, -fin), 6), round(min(t1_rel, n_frames / fps + fout), 6)


def _vignette(W, H, strength):
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2) / np.sqrt(2)
    return (1 - strength * np.clip(r, 0, 1) ** 2.2).astype(np.float32), r.astype(np.float32)


class PostLook:
    """The shot-independent finishing look (desaturation, bloom, vignette, POV edge blur), with every
    per-pixel constant precomputed as a 3-channel image so each frame is a handful of OpenCV calls."""

    def __init__(self, W: int, H: int, P: dict, pov: bool):
        self.W, self.H, self.pov = W, H, pov
        vig, r = _vignette(W, H, P.get("vignette", 0.4))
        self.vig3 = cv2.merge([vig ** 1.6 if pov else vig] * 3)
        self.m3 = cv2.merge([np.clip((r - 0.45) / 0.4, 0, 1).astype(np.float32)] * 3) if pov else None
        s = P.get("saturation", 0.92)
        lum = np.array([0.2126, 0.7152, 0.0722], np.float32)
        self.desat = (np.eye(3, dtype=np.float32) * s + (1 - s) * np.tile(lum, (3, 1))).astype(np.float32)
        self.bloom = P.get("bloom", 0.2)      # film grain is added by the encoder (encoder_args), not baked here

    def __call__(self, img: np.ndarray, grain_idx: int = 0) -> np.ndarray:
        W, H = self.W, self.H
        x = cv2.transform(img, self.desat)                       # lum + (x - lum) * saturation
        if self.bloom > 0:
            small = cv2.resize(x, (W // 4, H // 4), interpolation=cv2.INTER_AREA)
            hi = cv2.GaussianBlur(np.clip(small - 0.62, 0, None), (0, 0), W / 4 * 0.025)
            x = cv2.scaleAdd(cv2.resize(hi, (W, H), interpolation=cv2.INTER_LINEAR), self.bloom, x)
        if self.pov:   # POV: edge blur (blurred at 1/4 res: same look, ~13x cheaper) + stronger vignette
            small = cv2.resize(x, (W // 4, H // 4), interpolation=cv2.INTER_AREA)
            blur = cv2.resize(cv2.GaussianBlur(small, (0, 0), W * 0.006 / 4), (W, H), interpolation=cv2.INTER_LINEAR)
            x = cv2.add(x, cv2.multiply(cv2.subtract(blur, x), self.m3))
        x = cv2.multiply(x, self.vig3)
        return np.clip(x, 0, 1, out=x)


def read_frame(p: Path, W: int, H: int) -> np.ndarray:
    im = cv2.imread(str(p), cv2.IMREAD_COLOR)
    if im is None:
        raise FileNotFoundError(p)
    if im.shape[1] != W:
        im = cv2.resize(im, (W, H), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(im, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0


def leader_end(ex, ey, ax, ay, box, inset=14.0):
    """Leader lines stop where the segment label-edge (ex,ey) -> anchor (ax,ay) enters the anchored object's screen
    box (+ a small inset), instead of running across the object to its centre (it crossed Faraday's eye).
    Returns the original anchor if the label edge is already inside the box or the segment misses it."""
    x0, y0, x1, y1 = box
    if x0 <= ex <= x1 and y0 <= ey <= y1:
        return ax, ay
    dx, dy = ax - ex, ay - ey
    t0, t1 = 0.0, 1.0
    for p_, q_ in ((-dx, ex - x0), (dx, x1 - ex), (-dy, ey - y0), (dy, y1 - ey)):
        if p_ == 0:
            if q_ < 0:
                return ax, ay
            continue
        r = q_ / p_
        t0, t1 = (max(t0, r), t1) if p_ < 0 else (t0, min(t1, r))
    if t0 > t1:
        return ax, ay
    t = min(1.0, t0 + inset / max(1e-6, (dx * dx + dy * dy) ** 0.5))
    return ex + dx * t, ey + dy * t


def draw_leader(img: np.ndarray, a: tuple, e: tuple, alpha: float, sc: float):
    """Leader line + anchor dot, blended with `alpha`, touching only the pixels around the line."""
    H, W = img.shape[:2]
    pad = max(4, round(8 * sc))
    x0, x1 = max(0, int(min(a[0], e[0])) - pad), min(W, int(max(a[0], e[0])) + pad + 1)
    y0, y1 = max(0, int(min(a[1], e[1])) - pad), min(H, int(max(a[1], e[1])) + pad + 1)
    if x1 <= x0 or y1 <= y0:
        return
    roi = img[y0:y1, x0:x1]
    ov = roi.copy()
    cv2.line(ov, (int(a[0]) - x0, int(a[1]) - y0), (int(e[0]) - x0, int(e[1]) - y0), LEADER_COLOR, max(1, round(2 * sc)), cv2.LINE_AA)
    cv2.circle(ov, (int(a[0]) - x0, int(a[1]) - y0), max(2, round(5 * sc)), DOT_COLOR, -1, cv2.LINE_AA)
    roi += (ov - roi) * alpha


# ----------------------------------------------------------------------------- jobs
KEY_EXCLUDE = ("dir", "prev_dir", "probe_dir", "out", "threads")   # machine-local paths / scheduling: not content


def segment_key(job: dict) -> str:
    content = {k: v for k, v in job.items() if k not in KEY_EXCLUDE}
    content["layers"] = [{k: v for k, v in l.items() if k != "png"} for l in job["layers"]]
    return h(content, code_version("segment.py"))


GRAIN_SEED = 123457   # fixed seed: the same segment always encodes to the same bits


def encoder_args(W, H, fps, crf, threads=0, grain=0) -> list[str]:
    """x264 encode of raw RGB frames. Film grain (temporal luma noise) is added here, once per segment, instead of
    being baked into every frame in Python; strength 0 disables it (vector/pixel styles)."""
    vf = (["-vf", f"format=yuv420p,noise=c0s={int(grain)}:c0_seed={GRAIN_SEED}:allf=t"] if grain else [])
    return (["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
             "-r", str(fps), "-i", "-"] + vf + ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-tune", "film",
             "-pix_fmt", "yuv420p", "-video_track_timescale", str(fps * 512)] + (["-threads", str(threads)] if threads else []))


def render_segment(job: dict) -> float:
    """Render one shot's finished frames and encode them to job['out'] (written atomically). Returns seconds."""
    t_start = time.time()
    if job.get("threads"):
        cv2.setNumThreads(int(job["threads"]))
    W, H, fps, n, sc = job["W"], job["H"], job["fps"], job["frames"], job["sc"]
    d = Path(job["dir"])
    look = PostLook(W, H, job["post"], job["pov"])
    layers = [Layer(s, sc) for s in job["layers"]]
    anchors, keep, kscale = {}, {}, 1.0
    if job.get("probe_dir") and (Path(job["probe_dir"]) / "probe.json").exists():
        pr = json.loads((Path(job["probe_dir"]) / "probe.json").read_text(encoding="utf-8"))
        kscale = W / pr["size"][0]                                  # probe design space -> this frame's pixels
        anchors, keep = pr.get("anchors", {}), pr.get("keepout", {})
    prev = read_frame(Path(job["prev_dir"]) / f"f_{job['prev_frames']:05d}.jpg", W, H) if job.get("dissolve") else None
    ev = 2.0 ** float(job.get("exposure", 0.0)) if job.get("exposure") else 0.0
    tmp = Path(job["out"]).with_suffix(".part.mp4")
    enc = subprocess.Popen(encoder_args(W, H, fps, job["crf"], job.get("threads", 0), job.get("film_grain", 0)) + [str(tmp)],
                           stdin=subprocess.PIPE)
    try:
        for lf in range(n):
            t = lf / fps
            img = read_frame(d / f"f_{lf + 1:05d}.jpg", W, H)
            if ev:                                                   # Shot.post.exposure: gentle EV trim in linear light
                img = np.clip(np.power(img, 2.2) * ev, 0.0, 1.0) ** (1 / 2.2)
            if prev is not None and lf < int(0.5 * fps):          # dissolve from the previous shot's last frame
                u = lf / (0.5 * fps)
                img = prev * (1 - u) + img * u
            img = look(img, lf + job["grain_seed"])
            k = 1.0                                                  # fades through black / blackouts
            if job["fade_in_black"] and lf < int(0.4 * fps):
                k = min(k, lf / (0.4 * fps))
            if job["fade_out_black"] and n - lf < int(0.3 * fps):
                k = min(k, (n - lf) / (0.3 * fps))
            for a, b in job["blackouts"]:
                if a <= t <= b:
                    k = min(k, max(0.0, 1 - (t - a) / 0.08))
            if job["film_start"] and lf < int(0.3 * fps):
                k = min(k, lf / (0.3 * fps))
            if k < 1.0:
                img *= k
            for ly in layers:                                        # overlays (+ leader lines to 3D anchors)
                al = ly.alpha(t)
                if al <= 0:
                    continue
                tr = anchors.get(ly.anchor) if ly.anchor else None
                if tr and lf < len(tr) and tr[lf] and tr[lf][2]:
                    ax, ay = tr[lf][0] * kscale, tr[lf][1] * kscale
                    ex = ly.x if ax < ly.x else ly.x + ly.a.shape[1]
                    ey = ly.y + ly.a.shape[0] // 2
                    kb = keep.get(ly.anchor)
                    if kb and lf < len(kb) and kb[lf]:
                        ax, ay = leader_end(ex, ey, ax, ay, [v * kscale for v in kb[lf]], 14 * sc)
                    draw_leader(img, (ax, ay), (ex, ey), al, sc)
                ly.draw(img, al)
            enc.stdin.write(cv2.convertScaleAbs(img, alpha=255.0).tobytes())   # img is in [0, 1]: saturating round
        enc.stdin.close()
        if enc.wait() != 0:
            raise RuntimeError(f"encoder failed for {job['shot']}")
    except BaseException:
        enc.kill()
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, job["out"])
    return time.time() - t_start
