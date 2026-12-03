"""Sampled-instrument player (CC0 / CC BY recordings) for the music bus.

* Instruments are declared in `library/instruments.yaml` (directory, filename pattern, articulation, licence).
* `build_index()` measures every sample's fundamental (YIN) once: sample libraries disagree on octave naming
  (VSCO 2 CE strings/bass/glock name middle C "C3", harp/piano "C4"), so the octave offset per instrument and a
  fine-tune per sample come from the audio, not from the file name. The index is cached next to the samples.
* note(): picks the closest sample (transposition kept within +-4 semitones), round-robins among equally good
  samples without repeating the last one, pitch-shifts with soxr, extends sustained notes past the end of the
  recording by splicing 0.4-1.0 s grains from the steady part (aligned on the fundamental period by cross-
  correlation, 100 ms raised-cosine crossfades), and applies velocity, release and constant-power pan.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr
import yaml

SR = 48000
MAX_SHIFT = 4                       # semitones: beyond this, timbre turns cartoonish
REF_DB = -18.0                      # every sample is played back normalised to this loudest-window RMS
INDEX_VERSION = 2
CODE_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_ROOT = Path(os.environ.get("KEPU_SAMPLES", CODE_ROOT.parent / "kepu_assets" / "samples"))
INSTRUMENTS_YAML = CODE_ROOT / "library" / "instruments.yaml"
PC = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}


class SampleError(RuntimeError):
    pass


def midi_to_hz(m: float) -> float:
    return 440.0 * 2 ** ((m - 69) / 12)


def name_to_midi(name: str, octave_offset: int = 0) -> int:
    m = re.fullmatch(r"([A-G]#?)(-?\d)", name)
    if not m:
        raise ValueError(name)
    return (int(m.group(2)) + 1 + octave_offset) * 12 + PC[m.group(1)]


# ----------------------------------------------------------------------------- pitch analysis
def yin_f0(x: np.ndarray, sr: int, fmin=30.0, fmax=4200.0, threshold=0.12) -> tuple[float, float]:
    """YIN fundamental estimate on a steady excerpt -> (f0 Hz or 0, aperiodicity 0..1 lower = more confident)."""
    W = int(sr / fmin) * 2 + 64
    best = []
    starts = [int(0.12 * sr) + k * W // 2 for k in range(6)]
    for s0 in starts:
        frame = x[s0:s0 + 2 * W]
        if len(frame) < 2 * W:
            break
        frame = frame - frame.mean()
        n = 1 << int(np.ceil(np.log2(3 * W)))
        A = np.fft.rfft(frame[:W], n)                       # r(tau) = sum_{j<W} x[j] * x[j+tau]
        B = np.fft.rfft(frame, n)
        acf = np.fft.irfft(np.conj(A) * B, n)[:W]
        energy = np.cumsum(frame ** 2)
        e0 = energy[W - 1]
        d = np.empty(W)
        d[0] = 0.0
        tau = np.arange(1, W)
        d[1:] = e0 + (energy[W - 1 + tau] - energy[tau - 1]) - 2 * acf[1:]
        cmnd = np.ones(W)
        cmnd[1:] = d[1:] * tau / np.maximum(np.cumsum(d[1:]), 1e-12)
        lo, hi = int(sr / fmax), min(W - 2, int(sr / fmin))
        seg = cmnd[lo:hi]
        below = np.where(seg < threshold)[0]
        if len(below):
            i = below[0]
            while i + 1 < len(seg) and seg[i + 1] < seg[i]:
                i += 1
        else:
            i = int(np.argmin(seg))
        t = lo + i
        if 1 <= t < W - 1:                                   # parabolic refinement
            a, b, c = cmnd[t - 1], cmnd[t], cmnd[t + 1]
            den = a - 2 * b + c
            t = t + (0.5 * (a - c) / den if abs(den) > 1e-12 else 0.0)
        best.append((sr / t, float(seg[min(i, len(seg) - 1)])))
    if not best:
        return 0.0, 1.0
    best.sort(key=lambda p: p[1])
    good = [f for f, ap in best if ap < 0.35]
    return (float(np.median(good)) if good else best[0][0]), best[0][1]


def load_instruments() -> dict:
    return yaml.safe_load(INSTRUMENTS_YAML.read_text(encoding="utf-8"))["instruments"]


def build_index(force: bool = False) -> dict:
    """Scan instrument folders, parse names, measure f0, fix octave naming per instrument. Cached as JSON."""
    out_p = SAMPLE_ROOT / "kepu_index.json"
    insts = load_instruments()
    sig = dict(version=INDEX_VERSION, insts={k: dict(v) for k, v in insts.items()})
    if out_p.exists() and not force:
        idx = json.loads(out_p.read_text(encoding="utf-8"))
        if idx.get("instruments_sig") == sig:
            return idx
    index = dict(instruments_sig=sig, instruments={})
    for name, spec in insts.items():
        d = SAMPLE_ROOT / spec["dir"]
        if not d.exists():
            continue
        rx = re.compile(spec["pattern"])
        rows = []
        for p in sorted(d.glob("*.wav")):
            m = rx.fullmatch(p.name)
            if not m:
                continue
            x, sr = sf.read(str(p), always_2d=True)
            mono = x.mean(1)
            f0, ap = yin_f0(mono, sr) if spec.get("pitched", True) else (0.0, 1.0)
            hop = int(0.4 * sr)                                   # loudest 0.4 s window RMS (dBFS)
            wins = [mono[i:i + hop] for i in range(0, max(1, len(mono) - hop), hop // 2)]
            rms_db = 20 * np.log10(max(np.sqrt((w ** 2).mean()) for w in wins) + 1e-9)
            rows.append(dict(file=str(p.relative_to(SAMPLE_ROOT)), name=m.group("note"), rms_db=round(float(rms_db), 2),
                             vel=int(m.groupdict().get("vel") or 1), rr=int(m.groupdict().get("rr") or 1),
                             sr=sr, dur=round(len(mono) / sr, 3), f0=round(f0, 3), aperiodicity=round(ap, 3)))
        if not rows:
            continue
        # octave naming: choose the offset that best explains the measured pitches
        def err(off):
            e = []
            for r in rows:
                if r["f0"] > 0 and r["aperiodicity"] < 0.35:
                    cents = 1200 * np.log2(r["f0"] / midi_to_hz(name_to_midi(r["name"], off)))
                    e.append(min(abs(cents), 1200))
            return np.median(e) if e else 1e9
        off = spec.get("octave_offset")
        if off is None:
            off = min((-1, 0, 1, 2), key=err)
        for r in rows:
            r["midi"] = name_to_midi(r["name"], off)
            cents = 1200 * np.log2(r["f0"] / midi_to_hz(r["midi"])) if r["f0"] > 0 and r["aperiodicity"] < 0.35 else 0.0
            trust = spec.get("tune", True) and abs(cents) < 30                    # inharmonic (glock) / shaky: name pitch
            r["tune_cents"] = round(float(cents), 1) if trust else 0.0
        index["instruments"][name] = dict(octave_offset=off, naming_error_cents=round(float(err(off)), 1), samples=rows)
    out_p.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    return index


# ----------------------------------------------------------------------------- playback
@lru_cache(maxsize=256)
def _load(rel: str) -> tuple[np.ndarray, int]:
    x, sr = sf.read(str(SAMPLE_ROOT / rel), always_2d=True, dtype="float32")
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    return x[:, :2], sr


@lru_cache(maxsize=512)
def _shifted(rel: str, semis: float) -> np.ndarray:
    """Sample transposed by `semis` semitones and resampled to SR (soxr HQ)."""
    x, sr = _load(rel)
    ratio = 2 ** (semis / 12)
    return soxr.resample(x, sr * ratio, SR, quality="HQ").astype(np.float32)


def _raised_cos(n: int) -> np.ndarray:
    return 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n))


def _steady_region(x: np.ndarray) -> tuple[int, int]:
    """Longest stretch after the attack whose RMS stays within 6 dB of the loudest steady level."""
    hop = int(0.05 * SR)
    m = x.mean(1)
    n = len(m) // hop
    if n < 8:
        return int(0.3 * len(m)), int(0.8 * len(m))
    rms = 20 * np.log10(np.sqrt((m[: n * hop].reshape(n, hop) ** 2).mean(1)) + 1e-9)
    start = max(2, int(0.15 * SR / hop))
    ref = np.percentile(rms[start:], 90)
    ok = rms > ref - 6
    best, cur, bs = (start, start), None, None
    for i in range(start, n):
        if ok[i] and cur is None:
            cur = i
        if (not ok[i] or i == n - 1) and cur is not None:
            end = i if not ok[i] else i + 1
            if end - cur > best[1] - best[0]:
                best = (cur, end)
            cur = None
    a, b = best[0] * hop, best[1] * hop
    if b - a < int(0.6 * SR):
        return int(0.3 * len(m)), int(0.8 * len(m))
    return a, b


def extend(x: np.ndarray, need: int, f0: float, rng: np.random.Generator, xfade: float = 0.1) -> np.ndarray:
    """Lengthen a sustained sample to `need` samples by splicing grains from its steady region."""
    if len(x) >= need:
        return x
    a, b = _steady_region(x)
    period = max(8, int(SR / max(f0, 20.0)))
    nx = int(xfade * SR)
    out = x[:b].copy()
    ref_rms = np.sqrt((x[a:b] ** 2).mean()) + 1e-9
    while len(out) < need + nx:
        L = int(rng.uniform(0.4, 1.0) * SR)
        L = min(L, b - a - 2 * period - 1)
        if L <= nx * 2:
            L = max(nx * 2 + period, (b - a) // 2)
        s = int(rng.integers(a, max(a + 1, b - L - period)))
        tail = out[-nx:].mean(1)
        cands = [x[s + k: s + k + nx].mean(1) for k in range(0, period)]
        k = int(np.argmax([np.dot(tail, c) / (np.linalg.norm(c) + 1e-9) for c in cands]))   # align on the period
        g = x[s + k: s + k + L]
        g = g * (ref_rms / (np.sqrt((g ** 2).mean()) + 1e-9))                                 # level match
        w = _raised_cos(nx)[:, None]
        out[-nx:] = out[-nx:] * (1 - w) + g[:nx] * w
        out = np.concatenate([out, g[nx:]], 0)
    return out[:need]


class Sampler:
    def __init__(self, seed: int = 1):
        self.index = build_index()
        self.specs = load_instruments()
        self.rng = np.random.default_rng(seed)
        self.last: dict[tuple, str] = {}
        self.used: set[str] = set()

    def has(self, inst: str) -> bool:
        return inst in self.index["instruments"]

    def _pick(self, inst: str, midi: float, vel: float) -> tuple[dict, float]:
        rows = self.index["instruments"][inst]["samples"]
        layers = sorted({r["vel"] for r in rows})
        want = layers[min(len(layers) - 1, int(vel * len(layers)))]
        def cost(r):
            d = midi - r["midi"]
            return abs(d) + (0.3 if d > 0 else 0.0) + 4 * abs(layers.index(r["vel"]) - layers.index(want))
        ok = [r for r in rows if abs(midi - r["midi"]) <= MAX_SHIFT]
        if not ok:
            lo, hi = min(r["midi"] for r in rows), max(r["midi"] for r in rows)
            raise SampleError(f"{inst}: MIDI {midi} outside sampled range {lo}-{hi} +-{MAX_SHIFT}")
        best = min(cost(r) for r in ok)
        cands = [r for r in ok if cost(r) <= best + 0.5]
        key = (inst, round(midi))
        if len(cands) > 1 and key in self.last:                   # round robin: never the same take twice in a row
            cands = [r for r in cands if r["file"] != self.last[key]] or cands
        r = cands[int(self.rng.integers(len(cands)))]
        self.last[key] = r["file"]
        return r, midi - r["midi"] - r.get("tune_cents", 0.0) / 100.0

    def note(self, inst: str, midi: float, dur: float, vel: float = 0.6, pan: float = 0.0, gain_db: float = 0.0) -> np.ndarray:
        spec = self.specs[inst]
        r, semis = self._pick(inst, midi, vel)
        self.used.add(inst)
        x = _shifted(r["file"], round(semis, 3))
        rel = float(spec.get("release", 0.4))
        n_on, n_rel = int(dur * SR), int(rel * SR)
        if spec.get("sustain", False):
            x = extend(x, n_on + n_rel, midi_to_hz(midi), self.rng)
        x = x[: n_on + n_rel].copy()
        if len(x) > n_on:                                          # note-off: raised-cosine release
            k = len(x) - n_on
            x[n_on:] *= (1 - _raised_cos(k))[:, None]
        norm_db = REF_DB - r.get("rms_db", REF_DB)                 # level-match takes across the library
        g = (vel ** 1.5) * 10 ** ((norm_db + gain_db + spec.get("gain_db", 0.0)) / 20)
        th = (pan + 1) * np.pi / 4                                 # constant-power balance
        return (x * g * np.array([np.cos(th), np.sin(th)]) * np.sqrt(2)).astype(np.float32)

    def credits(self) -> list[dict]:
        return [dict(instrument=i, source=self.specs[i].get("source", ""), license=self.specs[i].get("license", ""),
                     url=self.specs[i].get("url", "")) for i in sorted(self.used)]
