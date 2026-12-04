"""Procedural audio: narration bed + pad BGM with ducking + event SFX + loudness master.

Reference rules (phase-1 §5.4): sustained pad/drone (no beat), ducked ~7-15 dB under narration and swelling in
chapter breaths; SFX follow on-screen element entrances; master -14 LUFS, TP <= -1.5 dBTP, LRA small.
All sounds are synthesised here (no third-party samples -> no licensing questions).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
from scipy.signal import butter, lfilter, sosfilt

SR = 48000
RNG = np.random.default_rng(11)


def _env(n, a=0.005, d=0.2, curve=4.0):
    t = np.arange(n) / SR
    e = np.minimum(1, t / max(a, 1e-4)) * np.exp(-np.maximum(0, t - a) * curve / max(d, 1e-3))
    return e


def _bp(x, lo, hi, order=2):
    sos = butter(order, [lo / (SR / 2), min(hi / (SR / 2), 0.99)], btype="band", output="sos")
    return sosfilt(sos, x)


def _lp(x, fc, order=2):
    return sosfilt(butter(order, fc / (SR / 2), output="sos"), x)


def _noise(sec):
    return RNG.standard_normal(int(sec * SR))


def _sine(f, sec, ph=0.0):
    t = np.arange(int(sec * SR)) / SR
    f = np.broadcast_to(np.asarray(f, float), t.shape) if np.ndim(f) else f
    if np.ndim(f):
        return np.sin(2 * np.pi * np.cumsum(f) / SR + ph)
    return np.sin(2 * np.pi * f * t + ph)


def _bell(freqs, sec, decay=1.2, amp=1.0):
    t = np.arange(int(sec * SR)) / SR
    y = np.zeros_like(t)
    for i, f in enumerate(freqs):
        for k, (r, g) in enumerate([(1, 1), (2.76, 0.4), (5.4, 0.18), (8.9, 0.08)]):
            y += g / (1 + i * 0.3) * np.sin(2 * np.pi * f * r * t) * np.exp(-t * (1 + k * 1.5) / decay)
    return amp * y * np.minimum(1, t / 0.003)


# ----------------------------------------------------------------------------- SFX library
SFX_ROOM = dict(size=0.3, mix=0.12)      # every synthetic foley sound gets the same soft, short room
SFX_SHELF = dict(fc=4000.0, gain_db=-6.0)  # and loses some bite above 4 kHz (synthetic noise is harsh there)


def high_shelf(x: np.ndarray, fc: float, gain_db: float, slope: float = 1.0) -> np.ndarray:
    """RBJ-cookbook high-shelf biquad: unity well below fc, `gain_db` well above it (half of it at fc)."""
    A = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * fc / SR
    cw, al = np.cos(w0), np.sin(w0) / 2 * np.sqrt((A + 1 / A) * (1 / slope - 1) + 2)
    b = [A * ((A + 1) + (A - 1) * cw + 2 * np.sqrt(A) * al), -2 * A * ((A - 1) + (A + 1) * cw),
         A * ((A + 1) + (A - 1) * cw - 2 * np.sqrt(A) * al)]
    a = [(A + 1) - (A - 1) * cw + 2 * np.sqrt(A) * al, 2 * ((A - 1) - (A + 1) * cw),
         (A + 1) - (A - 1) * cw - 2 * np.sqrt(A) * al]
    return lfilter(np.array(b) / a[0], np.array(a) / a[0], x)


def sfx(name: str) -> np.ndarray:
    """Finished sound effect: raw synthesis -> high shelf -> short room (tail included)."""
    from .music.room import room
    return room(high_shelf(_sfx_raw(name), **SFX_SHELF), **SFX_ROOM)


def _sfx_raw(name: str) -> np.ndarray:
    if name == "footstep_ice":
        n = _bp(_noise(0.22), 900, 6000) * _env(int(0.22 * SR), 0.002, 0.06)
        n += 0.6 * _bp(_noise(0.22), 120, 500) * _env(int(0.22 * SR), 0.004, 0.05)
        return 0.5 * n
    if name == "slip_whoosh":
        sec = 0.55
        f = np.linspace(500, 3500, int(sec * SR))
        x = _noise(sec)
        y = np.zeros_like(x)
        for i in range(0, len(x), 2400):   # moving band-pass by blocks
            seg = x[i:i + 2400]
            fc = f[min(i, len(f) - 1)]
            y[i:i + 2400] = _bp(seg, fc * 0.7, fc * 1.4)
        return 0.6 * y * np.hanning(len(y)) ** 0.7
    if name in ("thud", "thud_small", "press_thump", "stamp_thump"):
        sec = 0.5 if name == "thud" else 0.3
        f = np.linspace(95 if name != "press_thump" else 140, 45, int(sec * SR))
        y = _sine(f, sec) * _env(int(sec * SR), 0.003, 0.12)
        y += 0.3 * _lp(_noise(sec), 900) * _env(int(sec * SR), 0.002, 0.04)
        return (1.0 if name == "thud" else 0.6) * y
    if name == "title_sting":
        sec = 2.6
        boom = _sine(np.linspace(70, 38, int(sec * SR)), sec) * _env(int(sec * SR), 0.01, 0.9)
        bell = _bell([659.3, 987.8, 1318.5], sec, decay=1.4, amp=0.18)
        air = _bp(_noise(sec), 3000, 9000) * np.exp(-np.arange(int(sec * SR)) / SR * 3) * 0.06
        return 0.8 * boom + bell + air
    if name == "tick":
        y = _bp(_noise(0.05), 2000, 6000) * _env(int(0.05 * SR), 0.0005, 0.008)
        return 0.6 * y + 0.2 * _sine(2400, 0.05) * _env(int(0.05 * SR), 0.0005, 0.01)
    if name == "slide_hiss":
        sec = 0.9
        return 0.25 * _bp(_noise(sec), 2500, 9000) * np.hanning(int(sec * SR))
    if name == "ice_clink":
        return _bell([2093.0, 3136.0], 0.9, decay=0.35, amp=0.35)
    if name == "shimmer":
        sec = 1.6
        y = np.zeros(int(sec * SR))
        for i, f in enumerate([1318.5, 1568.0, 1975.5, 2637.0]):
            b = _bell([f], sec - i * 0.08, decay=0.6, amp=0.12)
            y[int(i * 0.08 * SR):int(i * 0.08 * SR) + len(b)] += b
        return y
    if name == "paper_slide":
        sec = 0.6
        x = _bp(_noise(sec), 900, 5000) * np.hanning(int(sec * SR))
        return 0.22 * x * (1 + 0.5 * np.sin(np.arange(len(x)) / SR * 2 * np.pi * 9))
    if name == "pop_soft":
        sec = 0.12
        return 0.35 * _sine(np.linspace(950, 620, int(sec * SR)), sec) * _env(int(sec * SR), 0.002, 0.035)
    if name == "end_chime":
        return _bell([523.25, 659.3, 783.99, 1046.5], 3.0, decay=1.6, amp=0.16)
    raise KeyError(name)


AUTO_SFX = dict(plate="pop_soft", keycard="pop_soft", person_label="pop_soft", readout="tick", stamp="stamp_thump",
                title=None, credit=None, endcard=None, subtitle=None, logo=None)


# ----------------------------------------------------------------------------- BGM
CHORDS = {  # gentle, slightly cold palette (A minor / F / C / G with add9 colours)
    "hook": [[110.0, 164.8, 220.0, 246.9, 329.6], [87.3, 130.8, 174.6, 220.0, 261.6]],
    "body": [[130.8, 196.0, 261.6, 293.7, 329.6], [98.0, 146.8, 196.0, 246.9, 293.7],
             [110.0, 164.8, 220.0, 261.6, 329.6], [87.3, 130.8, 174.6, 220.0, 261.6]],
    "ending": [[110.0, 164.8, 220.0, 246.9, 329.6], [130.8, 196.0, 261.6, 329.6, 392.0]],
}


def pad(duration: float, chapters: list[dict]) -> np.ndarray:
    n = int(duration * SR)
    t = np.arange(n) / SR
    L, R = np.zeros(n), np.zeros(n)
    # chord schedule: change every ~6 s, palette by chapter role
    sched = []
    for ch in chapters:
        pal = CHORDS.get(ch.get("role", "body"), CHORDS["body"])
        a, b = ch["t0_abs"], ch["t1_abs"]
        k = 0
        s = a
        while s < b - 0.5:
            sched.append((s, min(b, s + 6.0), pal[k % len(pal)]))
            s += 6.0; k += 1
    if not sched:
        sched = [(0, duration, CHORDS["body"][0])]
    sched[0] = (0.0, sched[0][1], sched[0][2])
    sched[-1] = (sched[-1][0], duration, sched[-1][2])
    xf = 1.5
    for s, e, notes in sched:
        i0, i1 = int(max(0, s - xf) * SR), int(min(duration, e + xf) * SR)
        tt = t[i0:i1]
        w = np.clip((tt - (s - xf)) / xf, 0, 1) * np.clip(((e + xf) - tt) / xf, 0, 1)
        for j, f in enumerate(notes):
            for side, det in ((L, 0.998), (R, 1.002)):
                ph = RNG.uniform(0, 6.28)
                lfo = 0.75 + 0.25 * np.sin(2 * np.pi * (0.07 + 0.02 * j) * tt + ph)
                tone = sum(g * np.sin(2 * np.pi * f * det * k * tt + ph * k) for k, g in ((1, 1.0), (2, 0.35), (3, 0.12)))
                side[i0:i1] += (0.11 / (1 + 0.25 * j)) * w * lfo * tone
    # icy shimmer layer (very soft high bells)
    for s, e, notes in sched:
        for q in range(3):
            st = s + 0.7 + q * 1.9
            if st >= duration - 1:
                continue
            b = _bell([notes[-1] * 4], 2.0, decay=0.9, amp=0.035)
            i = int(st * SR)
            j = min(n, i + len(b))
            (L if q % 2 else R)[i:j] += b[: j - i]
    L, R = _lp(L, 5000), _lp(R, 5000)
    return np.stack([L, R], 1)


def duck_curve(duration: float, lines: list[dict], breaths: list[list[float]], depth_db=-13.0, swell_db=2.5,
               attack=0.12, release=0.45) -> np.ndarray:
    fr = 100
    n = int(duration * fr) + 1
    g = np.zeros(n)
    for l in lines:
        a, b = int(max(0, l["t0"] - attack) * fr), int(min(duration, l["t1"] + 0.05) * fr)
        g[a:b] = depth_db
    for a, b in breaths:
        g[int(a * fr):int(b * fr)] = np.maximum(g[int(a * fr):int(b * fr)], swell_db)
    # smooth (asymmetric one-pole)
    out = np.zeros(n)
    cur = g[0]
    ka, kr = 1 - np.exp(-1 / (attack * fr)), 1 - np.exp(-1 / (release * fr))
    for i in range(n):
        k = ka if g[i] < cur else kr
        cur += (g[i] - cur) * k
        out[i] = cur
    gain = 10 ** (out / 20)
    return np.interp(np.arange(int(duration * SR)) / SR, np.arange(n) / fr, gain)


def read_wav(p) -> np.ndarray:
    """Mono float32 from a WAV, after checking the RIFF data size matches the file (no truncated clips)."""
    from .master import check_wav
    check_wav(p)
    import soundfile as sf
    x, _ = sf.read(str(p), always_2d=True, dtype="float32")
    return x.mean(1) if x.shape[1] > 1 else x[:, 0]


def write_wav(p, x: np.ndarray):
    """Float32 WAV (no clipping, no requantisation before mastering)."""
    import soundfile as sf
    sf.write(str(p), np.asarray(x, np.float32), SR, subtype="FLOAT")


# ----------------------------------------------------------------------------- dynamics
def compressor(x: np.ndarray, thr_db: float, ratio: float, attack: float, release: float, rms_ms: float = 10.0,
               makeup_db: float = 0.0) -> np.ndarray:
    """Feed-forward RMS compressor (1 ms control rate, gain smoothed in dB). Mono or stereo (linked)."""
    mono = x if x.ndim == 1 else x.mean(1)
    hop = SR // 1000
    n = max(1, len(mono) // hop)
    env = (mono[: n * hop].reshape(n, hop) ** 2).mean(1)
    k = max(1, int(rms_ms))
    env = np.sqrt(np.convolve(env, np.ones(k) / k, mode="same"))
    lvl = 20 * np.log10(env + 1e-9)
    target = -np.maximum(0.0, lvl - thr_db) * (1 - 1 / ratio)
    ka, kr = 1 - np.exp(-1 / (attack * 1000)), 1 - np.exp(-1 / (release * 1000))
    out, cur = np.empty(n), 0.0
    for i in range(n):
        cur += (target[i] - cur) * (ka if target[i] < cur else kr)
        out[i] = cur
    g = 10 ** ((np.interp(np.arange(len(mono)) / hop, np.arange(n), out) + makeup_db) / 20)
    return (x * (g if x.ndim == 1 else g[:, None])).astype(np.float32)


def _rms_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(np.asarray(x, np.float64) ** 2)) + 1e-9))


# ITU-R BS.1770 K-weighting at 48 kHz (pre-filter shelf + RLB high-pass): levels are compared the way loudness
# meters (and LRA) see them, not as plain RMS -- broadband music reads louder than speech of equal RMS.
_KW = ((np.array([1.53512485958697, -2.69169618940638, 1.19839281085285]), np.array([1.0, -1.69065929318241, 0.73248077421585])),
       (np.array([1.0, -2.0, 1.0]), np.array([1.0, -1.99004745483398, 0.99007225036621])))


def k_weight(x: np.ndarray) -> np.ndarray:
    for b, a in _KW:
        x = lfilter(b, a, x, axis=0)
    return x


def _k_db(x: np.ndarray) -> float:
    """K-weighted level in dB. Stereo (n, 2): channel POWERS are summed, as BS.1770 meters do (mono-averaging
    would under-read uncorrelated stereo music by up to 3 dB)."""
    k = k_weight(np.asarray(x, np.float64))
    pw = (k ** 2).mean(0).sum() if k.ndim == 2 else (k ** 2).mean()
    return float(10 * np.log10(pw + 1e-18))


def peak_limit(x: np.ndarray, ceil: float, lookahead: float = 0.002, release: float = 0.06) -> np.ndarray:
    """Sample-peak limiter (1 ms control rate, block lookahead, smooth release). Bus-level PLR control only;
    the true-peak ceiling is enforced later by the 4x-oversampled limiter in master.py."""
    a = np.abs(x) if x.ndim == 1 else np.abs(x).max(1)
    hop = SR // 1000
    n = -(-len(a) // hop)
    pad = np.zeros(n * hop - len(a))
    blk = np.concatenate([a, pad]).reshape(n, hop).max(1)
    need = np.minimum(1.0, ceil / np.maximum(blk, 1e-9))
    la = max(1, int(round(lookahead * 1000)))
    need = np.array([need[max(0, i - la):i + la + 1].min() for i in range(n)])       # attack ahead of the peak
    kr = 1 - np.exp(-1 / (release * 1000))
    g, cur = np.empty(n), 1.0
    for i in range(n):
        cur = need[i] if need[i] < cur else cur + (min(1.0, need[i]) - cur) * kr
        g[i] = cur
    gs = np.repeat(g, hop)[: len(a)]
    return (x * (gs if x.ndim == 1 else gs[:, None])).astype(np.float32)


def leveler(x: np.ndarray, window: float = 1.0, smooth: float = 2.0, max_db: float = 6.0) -> np.ndarray:
    """Slow automatic level rider on K-weighted short-term level: pulls every passage toward the median level
    (+-max_db), so a music bed has a small loudness range (LRA) without pumping."""
    kx = k_weight((x.mean(1) if x.ndim == 2 else x).astype(np.float64))
    hop = SR // 10
    n = max(1, len(kx) // hop)
    e = (kx[: n * hop].reshape(n, hop) ** 2).mean(1)
    w = max(1, int(window * 10))
    lvl = 10 * np.log10(np.convolve(e, np.ones(w) / w, mode="same") + 1e-12)
    active = lvl > lvl.max() - 40
    target = np.median(lvl[active]) if active.any() else 0.0
    corr = np.clip(target - lvl, -max_db, max_db)
    corr[~active] = 0.0
    k = 1 - np.exp(-1 / (smooth * 10))
    out, cur = np.empty(n), corr[0]
    for i in range(n):
        cur += (corr[i] - cur) * k
        out[i] = cur
    g = 10 ** (np.interp(np.arange(len(kx)) / hop, np.arange(n), out) / 20)
    return (x * (g if x.ndim == 1 else g[:, None])).astype(np.float32)


def voice_bus(tl: dict, n: int) -> np.ndarray:
    """All narration lines on one mono bus: 80 Hz high-pass + light compression (tames TTS peak-to-average)."""
    v = np.zeros(n, np.float32)
    clips = [read_wav(l["wav"]) for l in tl["lines"]]
    lv = [_k_db(x) for x in clips]
    ref = float(np.median(lv))
    for l, x, k in zip(tl["lines"], clips, lv):
        x = x * 10 ** (np.clip(ref - k, -4.0, 4.0) / 20)       # dialogue normalisation: every line at the same loudness
        i = int(l["t0"] * SR)
        v[i:i + len(x)] += x[: max(0, min(len(x), n - i))]
    v = sosfilt(butter(2, 80 / (SR / 2), btype="high", output="sos"), v).astype(np.float32)
    before = _rms_db(v[np.abs(v) > 1e-4]) if np.any(np.abs(v) > 1e-4) else -99
    v = compressor(v, thr_db=-24.0, ratio=3.0, attack=0.005, release=0.08)
    after = _rms_db(v[np.abs(v) > 1e-4]) if np.any(np.abs(v) > 1e-4) else -99
    v = (v * 10 ** ((before - after) / 20)).astype(np.float32)          # make-up: same speech RMS as before
    return peak_limit(v, 10 ** ((before + VOICE_PLR_DB) / 20))          # consonant spikes: peak <= RMS + 12 dB


DUCK_RANGE_DB = (-13.0, -10.0)    # adaptive depth window
DUCK_MEDIAN_DB = -10.5            # the global music gain puts the median line depth here (gaps ~ speech loudness)
VOICE_OVER_MUSIC_DB = 10.0        # target speech-to-music level during lines (K-weighted, as loudness meters see it)
BREATH_SWELL_DB = 3.0             # music lifts audibly in chapter breaths (V2 6.2: documentary breathing, LRA 2.5-6.5 LU)
HUSH_DB = -36.0                   # Line.hush_before: the music dips this far below its bed level before the line
HUSH_FADE_S = 0.25                # smooth fade into the hush
VOICE_PLR_DB = 12.0               # voice bus peaks limited to speech RMS + 12 dB
MUSIC_PLR_DB = 11.0               # music bus peaks limited to its RMS + 11 dB
SFX_BUS_DB = -1.5                 # foley sits a little under the voice


def duck_adaptive(voice: np.ndarray, music: np.ndarray, lines: list[dict], breaths: list[list[float]],
                  attack: float = 0.12, release: float = 0.45, hush: list[list[float]] = ()) -> tuple[np.ndarray, float, list[float]]:
    """Global music gain + per-line duck depth (within DUCK_RANGE_DB) so speech sits ~10 dB above music; chapter
    breaths swell by BREATH_SWELL_DB; hush windows [t0, t1] (Line.hush_before) fade the music to HUSH_DB and the
    next line brings it back under the voice. Returns (gain curve per sample, music gain dB, depths)."""
    n = len(voice)
    V = np.array([_k_db(voice[int(l["t0"] * SR):int(l["t1"] * SR)]) for l in lines])
    M = np.array([_k_db(music[int(l["t0"] * SR):int(l["t1"] * SR)]) for l in lines])     # music: (n, 2)
    G = float(np.median(V - VOICE_OVER_MUSIC_DB - M) - DUCK_MEDIAN_DB)
    depths = [float(np.clip(v - VOICE_OVER_MUSIC_DB - m - G, *DUCK_RANGE_DB)) for v, m in zip(V, M)]
    fr = 100
    nf = int(n / SR * fr) + 2
    tgt = np.zeros(nf)
    for (a, b) in breaths:
        tgt[int(a * fr):int(b * fr)] = BREATH_SWELL_DB
    for l, d in zip(lines, depths):
        tgt[int(max(0, l["t0"] - attack) * fr):int(l["t1"] * fr) + 5] = d
    hush_at = np.zeros(nf, bool)
    for a, b in hush:
        tgt[int(a * fr):int(max(a, b - attack) * fr)] = HUSH_DB
        hush_at[int(a * fr):int(b * fr)] = True
    ka, kr = 1 - np.exp(-1 / (attack * fr)), 1 - np.exp(-1 / (release * fr))
    kh = 1 - np.exp(-1 / (HUSH_FADE_S / 3 * fr))            # ~95 % of the way down within HUSH_FADE_S
    out, cur = np.zeros(nf), tgt[0]
    for i in range(nf):
        k = kh if hush_at[i] and tgt[i] < cur else (ka if tgt[i] < cur else kr)
        cur += (tgt[i] - cur) * k
        out[i] = cur
    g = 10 ** ((np.interp(np.arange(n) / SR, np.arange(nf) / fr, out) + G) / 20)
    return g.astype(np.float32), G, depths


def gap_rider(voice: np.ndarray, music: np.ndarray, lines: list[dict], max_cut_db: float = 6.0) -> tuple[np.ndarray, dict]:
    """Music-only passages (holds, breaths, end card) must not jump above the loudness of the narrated passages:
    measure the short-term (3 s) K-weighted loudness of voice+music, take the median over narrated windows as the
    target, and pull the music down (never up, at most max_cut_db, smoothed) where a window has no narration."""
    n = len(voice)
    hop = SR // 10
    nf = n // hop
    mix = k_weight((voice[:, None] * 0.707 + music).astype(np.float64))           # stereo, as the meter sees it
    e = (mix[: nf * hop].reshape(nf, hop, 2) ** 2).mean(1).sum(1)
    S = 10 * np.log10(np.convolve(e, np.ones(30) / 30, mode="same") + 1e-12)       # 3 s windows at 10 Hz
    speech = np.zeros(nf, bool)
    for l in lines:
        speech[int(l["t0"] * 10):int(l["t1"] * 10) + 1] = True
    near = np.convolve(speech.astype(float), np.ones(30), mode="same") > 0          # narration inside the 3 s window
    target = float(np.median(S[near])) if near.any() else float(np.median(S))
    cut = np.where(~near, np.clip(target - S, -max_cut_db, 0.0), 0.0)
    k = 1 - np.exp(-1 / 10.0)                                                       # ~1 s smoothing
    out, cur = np.empty(nf), 0.0
    for i in range(nf):
        cur += (cut[i] - cur) * k
        out[i] = cur
    g = 10 ** (np.interp(np.arange(n) / hop, np.arange(nf), out) / 20)
    return (music * g[:, None]).astype(np.float32), dict(target_lufs_k=round(target, 2), max_cut_db=round(float(out.min()), 2))


def music_bus(tl: dict, textures: dict, dur: float, out_dir: Path, cache_dir: Path | None = None) -> tuple[np.ndarray, dict]:
    """Sampled score (kepu/music, cached per chapter in cache_dir); falls back to the old synthetic pad (with a
    warning) if samples are missing."""
    try:
        from .music.arrange import arrange, render
        events = arrange(tl, textures, dur)
        (out_dir / "music_events.json").write_text(json.dumps(events, ensure_ascii=False, indent=0), encoding="utf-8")
        bus, rep = render(events, dur, cache_dir=cache_dir)
        rep["engine"] = "sampled"
    except Exception as e:                                     # no sample library on this machine
        print(f"  [audio] WARNING sampled music unavailable ({e}); using the synthetic pad")
        roles = {c["id"]: "body" for c in tl["chapters"]}
        chapters = [dict(role=roles[c["id"]], t0_abs=c["t0"], t1_abs=c["breath"][1]) for c in tl["chapters"]]
        if chapters:
            chapters[0]["t0_abs"], chapters[-1]["t1_abs"] = 0.0, dur
        bus, rep = pad(dur, chapters).astype(np.float32), dict(engine="synthetic_pad", error=str(e))
    # small loudness range: slow level rider (+-6 dB) then gentle compression, then peak control (PLR)
    bus = leveler(bus)
    lvl = _rms_db(bus)
    bus = compressor(bus, thr_db=lvl - 2.0, ratio=2.0, attack=0.5, release=2.0, rms_ms=300)
    bus = peak_limit(bus, 10 ** ((_rms_db(bus) + MUSIC_PLR_DB) / 20))
    return bus[: int(dur * SR)], rep


def mix(tl: dict, sfx_events: list[dict], textures: dict, out_dir: Path, blackouts: list[list[float]],
        cache_dir: Path | None = None) -> dict:
    """Voice bus + sampled music (adaptive ducking) + SFX -> float32 premaster WAV (mastering is in master.py)."""
    dur = tl["duration"]
    n = int(dur * SR)
    voice = voice_bus(tl, n)
    music, mrep = music_bus(tl, textures, dur, out_dir, cache_dir)
    music = np.pad(music, ((0, max(0, n - len(music))), (0, 0)))[:n]
    g, G, depths = duck_adaptive(voice, music, tl["lines"], [c["breath"] for c in tl["chapters"]], hush=tl.get("hush", []))
    music = music * g[:, None]
    music, rider = gap_rider(voice, music, tl["lines"])
    fx = np.zeros((n, 2), np.float32)
    played = 0
    for ev in sfx_events:
        if ev.get("suppressed"):
            continue
        try:
            s = sfx(ev["cue"])
        except KeyError:
            print("  [audio] unknown sfx", ev["cue"]); continue
        s = s * 10 ** ((ev.get("gain_db", 0) + SFX_BUS_DB) / 20) * 0.8
        i = int(max(0, ev["t"]) * SR)
        j = min(n, i + len(s))
        pan = ev.get("pan", 0.0)
        fx[i:j, 0] += s[: j - i] * np.sqrt(0.5 * (1 - pan))
        fx[i:j, 1] += s[: j - i] * np.sqrt(0.5 * (1 + pan))
        played += 1
    out = voice[:, None] * np.float32(0.5 ** 0.5) + music + fx
    for a, b in blackouts:   # "consciousness lost" device: music + sfx drop away, the voice stays
        ia, ib = int(a * SR), int(b * SR)
        ramp = np.linspace(1, 0.15, max(1, ib - ia))[:, None]
        out[ia:ib] = voice[ia:ib, None] * 0.707 + (out[ia:ib] - voice[ia:ib, None] * 0.707) * ramp
    # V2 6.2: no slow leveler on the whole mix any more (it flattened voice/music layering); master.py's linear
    # two-pass loudnorm sets the level, the music bus keeps its own rider.
    peak = float(np.abs(out).max())
    if peak > 0.9:
        out = out * (0.9 / peak)
    raw = out_dir / "mix_raw.wav"
    write_wav(raw, out)
    sp = np.concatenate([voice[int(l["t0"] * SR):int(l["t1"] * SR)] for l in tl["lines"]])
    mu = np.concatenate([music[int(l["t0"] * SR):int(l["t1"] * SR)] for l in tl["lines"]], 0)
    return dict(raw=str(raw), music=mrep, music_gain_db=round(G, 2), duck_depths_db=[round(d, 2) for d in depths],
                speech_over_music_db=round(_k_db(sp) - _k_db(mu), 2), gap_rider=rider, sfx_played=played,
                sfx_suppressed=sum(1 for e in sfx_events if e.get("suppressed")))
