"""Per-line TTS with word timings (Edge-TTS provider).

Each script line is synthesised on its own so that
  * line timing is exact by construction (no forced alignment needed for subtitles),
  * editing one line re-synthesises only that line (cache key = text + voice + code).
Edge-TTS pads clips (~0.23 s lead, ~0.9 s tail) and renders a space as a 0.4-0.6 s pause; we trim the
padding and compress internal pauses to `voice.max_internal_pause`, remapping word boundaries.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from .cache import Ledger, Timer, code_version, h
from .schemas import Line, Voice

SR = 48000
FRAME = 480  # 10 ms


async def _edge(text: str, v: Voice):
    import edge_tts
    c = edge_tts.Communicate(text, v.voice_id, rate=v.rate, pitch=v.pitch, boundary="WordBoundary")
    audio, words = bytearray(), []
    async for ch in c.stream():
        if ch["type"] == "audio":
            audio += ch["data"]
        elif ch["type"] == "WordBoundary":
            words.append(dict(w=ch["text"], t0=ch["offset"] / 1e7, t1=(ch["offset"] + ch["duration"]) / 1e7))
    return bytes(audio), words


def _decode(mp3: bytes) -> np.ndarray:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(SR),
                        "-f", "f32le", "pipe:1"], input=mp3, capture_output=True, check=True)
    return np.frombuffer(p.stdout, np.float32).copy()


def _tighten(x: np.ndarray, max_pause: float, lead_keep=0.02, tail_keep=0.08, thr_db=-42.0):
    """Trim lead/tail silence and shorten internal pauses. Returns (audio, time_map)."""
    n = len(x) // FRAME
    rms = np.sqrt((x[: n * FRAME].reshape(n, FRAME) ** 2).mean(1) + 1e-12)
    loud = 20 * np.log10(rms) > thr_db
    if not loud.any():
        return x, [(0.0, 0.0)]
    first, last = np.argmax(loud), n - 1 - np.argmax(loud[::-1])
    # silent runs inside [first, last]
    keep_segments = []  # (src_start_sample, src_end_sample)
    s0 = max(0, first * FRAME - int(lead_keep * SR))
    i = first
    cur_start = s0
    while i <= last:
        if not loud[i]:
            j = i
            while j <= last and not loud[j]:
                j += 1
            run = (j - i) * FRAME / SR
            if run > max_pause:
                cut_a = i * FRAME + int(max_pause / 2 * SR)
                cut_b = j * FRAME - int(max_pause / 2 * SR)
                keep_segments.append((cur_start, cut_a))
                cur_start = cut_b
            i = j
        else:
            i += 1
    end = min(len(x), (last + 1) * FRAME + int(tail_keep * SR))
    keep_segments.append((cur_start, end))
    out, tmap, t_new = [], [], 0
    fade = int(0.008 * SR)
    for a, b in keep_segments:
        seg = x[a:b].copy()
        if len(seg) > 2 * fade:
            seg[:fade] *= np.linspace(0, 1, fade)
            seg[-fade:] *= np.linspace(1, 0, fade)
        tmap.append((a / SR, b / SR, t_new / SR))
        out.append(seg)
        t_new += len(seg)
    return np.concatenate(out), tmap


def _map_t(t: float, tmap) -> float:
    for a, b, n0 in tmap:
        if t < a:
            return n0
        if t <= b:
            return n0 + (t - a)
    a, b, n0 = tmap[-1]
    return n0 + (b - a)


def _write_wav(path: Path, x: np.ndarray):
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


def synth_lines(lines: list[Line], voice: Voice, out_dir: Path, ledger: Ledger,
                overrides: dict[str, dict] | None = None) -> dict[str, dict]:
    """overrides: {line_id: {voice field: value}} (e.g. a nudged rate after a failed ASR listen-back).
    Line.rate / Line.pitch (per-line delivery) apply first; overrides win over them. Line.say is what is read."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ver = code_version("tts.py")
    res = {}
    for ln in lines:
        upd = {k: getattr(ln, k) for k in ("rate", "pitch") if getattr(ln, k)}
        upd.update((overrides or {}).get(ln.id, {}))
        v = voice.model_copy(update=upd)
        spoken = ln.spoken().replace("「", "").replace("」", "").replace("“", "").replace("”", "")
        key = h(spoken, v, ver)
        wav, meta = out_dir / f"{ln.id}_{key}.wav", out_dir / f"{ln.id}_{key}.json"
        if wav.exists() and meta.exists():
            ledger.log("tts", key, True, ln.id)
        else:
            with Timer() as t:
                mp3, words = asyncio.run(_edge(spoken, v))
                x = _decode(mp3)
                y, tmap = _tighten(x, v.max_internal_pause)
                peak = np.abs(y).max() + 1e-9
                y = y * (10 ** (-3 / 20) / peak)  # normalise line peak to -3 dBFS; loudness fixed at master
                words = [dict(w=w["w"], t0=round(_map_t(w["t0"], tmap), 3), t1=round(_map_t(w["t1"], tmap), 3))
                         for w in words]
                _write_wav(wav, y)
                meta.write_text(json.dumps(dict(id=ln.id, text=ln.text, dur=round(len(y) / SR, 3), words=words),
                                           ensure_ascii=False, indent=1), encoding="utf-8")
            ledger.log("tts", key, False, ln.id, t.secs)
        m = json.loads(meta.read_text(encoding="utf-8"))
        m["wav"] = str(wav)
        m["key"] = key
        res[ln.id] = m
    return res
