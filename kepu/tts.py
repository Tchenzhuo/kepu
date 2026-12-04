"""Per-line TTS with word timings, behind a provider interface (V2 6.3).

Each script line is synthesised on its own so that
  * line timing is exact by construction (no forced alignment needed for subtitles),
  * editing one line re-synthesises only that line (cache key = text + voice + provider code).
Every backend returns mono audio; the pipeline makes it a 48 kHz mono WAV, trims lead/tail padding, compresses
internal pauses to `voice.max_internal_pause` and normalises the peak. Word timings: Edge-TTS reports word
boundaries; backends without them get word timings from the Whisper listen-back model (asr_check.word_times),
written into the same clip metadata, so `word:` anchors and subtitles work with every backend.

Backends (Voice.provider):
  edge               Edge-TTS (default, free; needs network). rate / pitch native.
  kokoro_local       Kokoro-82M offline (`pip install kokoro`, model in the Hugging Face cache): deterministic.
  gemini_tts         Gemini speech generation (env var Voice.api_key_env, default GEMINI_API_KEY).
  openai_compatible  any /v1/audio/speech server (Voice.endpoint, Voice.model, env var Voice.api_key_env).
Line.rate / Line.pitch apply to every backend (native for edge, ffmpeg atempo / pitch shift for the others).
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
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


# ----------------------------------------------------------------------------- providers
EDGE_KEY_VERSION = "a338efd7246fead6"   # code_version("tts.py") of the V1 edge synthesis: existing takes stay valid.
                                        # Bump it when the edge synthesis or post-processing changes.
LEGACY_VOICE_KEYS = ("provider", "voice_id", "rate", "pitch", "max_internal_pause")


class ProviderUnavailable(RuntimeError):
    pass


class TTSProvider:
    """A TTS backend: text -> (mono float32 audio at `sr`, sr, word timings or None)."""
    name = ""
    native_words = False

    def synth(self, text: str, v: Voice) -> tuple[np.ndarray, int, list[dict] | None]:
        raise NotImplementedError

    def key(self, spoken: str, v: Voice) -> str:
        return h(spoken, v, self.name, code_version("tts.py"))


class EdgeProvider(TTSProvider):
    name, native_words = "edge", True

    def synth(self, text, v):
        mp3, words = asyncio.run(_edge(text, v))
        return _decode(mp3), SR, words

    def key(self, spoken, v):                  # identical to the V1 key (same takes, same timeline)
        return h(spoken, {k: getattr(v, k) for k in LEGACY_VOICE_KEYS}, EDGE_KEY_VERSION)


def _rate_factor(rate: str) -> float:
    m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*%\s*", rate or "+0%")
    return 1.0 + float(m.group(1)) / 100 if m else 1.0


def _pitch_semitones(pitch: str, f0: float = 150.0) -> float:
    m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*Hz\s*", pitch or "+0Hz")
    return 12 * math.log2(max(20.0, f0 + float(m.group(1))) / f0) if m else 0.0


def apply_rate_pitch(x: np.ndarray, sr: int, rate: str, pitch: str) -> np.ndarray:
    """Edge-style rate ("+8%") and pitch ("+2Hz") for backends that have no such controls (ffmpeg)."""
    r, st = _rate_factor(rate), _pitch_semitones(pitch)
    if abs(r - 1) < 1e-3 and abs(st) < 1e-3:
        return x
    k = 2 ** (st / 12)
    af = [f"asetrate={int(sr * k)}", f"aresample={sr}"] if abs(st) >= 1e-3 else []
    tempo = r / k                                     # asetrate also speeds up by k
    while tempo > 2.0:
        af.append("atempo=2.0"); tempo /= 2.0
    while tempo < 0.5:
        af.append("atempo=0.5"); tempo /= 0.5
    af.append(f"atempo={tempo:.5f}")
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "pipe:0",
                        "-af", ",".join(af), "-f", "f32le", "pipe:1"], input=x.astype(np.float32).tobytes(), capture_output=True, check=True)
    return np.frombuffer(p.stdout, np.float32).copy()


def _resample(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == SR:
        return x.astype(np.float32)
    import soxr
    return soxr.resample(x.astype(np.float32), sr, SR).astype(np.float32)


class KokoroProvider(TTSProvider):
    name = "kokoro_local"

    def synth(self, text, v):
        try:
            from kokoro import KPipeline
        except ImportError as e:
            raise ProviderUnavailable("kokoro_local needs `pip install kokoro` and the Kokoro-82M model in the Hugging "
                                      "Face cache (ask before downloading)") from e
        pipe = KPipeline(lang_code=v.model or "z")
        chunks = [np.asarray(a, np.float32) for _, _, a in pipe(text, voice=v.voice_id or "zf_xiaoxiao")]
        x = np.concatenate(chunks) if chunks else np.zeros(1, np.float32)
        return apply_rate_pitch(x, 24000, v.rate, v.pitch), 24000, None


def _api_key(v: Voice, default_env: str) -> str:
    env = v.api_key_env or default_env
    key = os.environ.get(env)
    if not key:
        raise ProviderUnavailable(f"{v.provider}: set the API key in the environment variable {env}")
    return key


class GeminiTTSProvider(TTSProvider):
    name = "gemini_tts"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def synth(self, text, v):
        import base64
        import httpx
        key = _api_key(v, "GEMINI_API_KEY")
        prompt = f"{v.instructions}: {text}" if v.instructions else text
        body = dict(contents=[dict(parts=[dict(text=prompt)])],
                    generationConfig=dict(responseModalities=["AUDIO"],
                                          speechConfig=dict(voiceConfig=dict(prebuiltVoiceConfig=dict(voiceName=v.voice_id)))))
        r = httpx.post(self.URL.format(model=v.model or "gemini-2.5-flash-preview-tts"), json=body,
                       headers={"x-goog-api-key": key}, timeout=120)
        r.raise_for_status()
        part = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
        pcm = np.frombuffer(base64.b64decode(part["data"]), np.int16).astype(np.float32) / 32768
        sr = int(re.search(r"rate=(\d+)", part.get("mimeType", "")).group(1)) if "rate=" in part.get("mimeType", "") else 24000
        return apply_rate_pitch(pcm, sr, v.rate, v.pitch), sr, None


class OpenAICompatibleProvider(TTSProvider):
    name = "openai_compatible"

    def synth(self, text, v):
        import httpx
        if not v.endpoint:
            raise ProviderUnavailable("openai_compatible needs Voice.endpoint (base URL of a /v1/audio/speech server)")
        key = _api_key(v, "OPENAI_API_KEY")
        body = dict(model=v.model or "gpt-4o-mini-tts", input=text, voice=v.voice_id, response_format="wav")
        if v.instructions:
            body["instructions"] = v.instructions
        r = httpx.post(v.endpoint.rstrip("/") + "/v1/audio/speech", json=body,
                       headers={"Authorization": f"Bearer {key}"}, timeout=120)
        r.raise_for_status()
        x = _decode(r.content)                     # any container ffmpeg reads -> 48 kHz mono
        return apply_rate_pitch(x, SR, v.rate, v.pitch), SR, None


PROVIDERS: dict[str, TTSProvider] = {p.name: p for p in (EdgeProvider(), KokoroProvider(), GeminiTTSProvider(),
                                                           OpenAICompatibleProvider())}


def register(p: TTSProvider):
    PROVIDERS[p.name] = p


def get_provider(name: str) -> TTSProvider:
    if name not in PROVIDERS:
        raise ProviderUnavailable(f"unknown TTS provider '{name}' (have {sorted(PROVIDERS)})")
    return PROVIDERS[name]


# ----------------------------------------------------------------------------- per-line synthesis
def synth_lines(lines: list[Line], voice: Voice, out_dir: Path, ledger: Ledger,
                overrides: dict[str, dict] | None = None, aligner=None) -> dict[str, dict]:
    """overrides: {line_id: {voice field: value}} (e.g. a nudged rate after a failed ASR listen-back).
    Line.rate / Line.pitch (per-line delivery) apply first; overrides win over them. Line.say is what is read.
    aligner(wav_path, spoken) -> [{w, t0, t1}] gives word timings for backends that report none (default: the
    Whisper listen-back model, asr_check.word_times)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {}
    for ln in lines:
        upd = {k: getattr(ln, k) for k in ("rate", "pitch") if getattr(ln, k)}
        upd.update((overrides or {}).get(ln.id, {}))
        v = voice.model_copy(update=upd)
        prov = get_provider(v.provider)
        spoken = ln.spoken().replace("「", "").replace("」", "").replace("“", "").replace("”", "")
        key = prov.key(spoken, v)
        wav, meta = out_dir / f"{ln.id}_{key}.wav", out_dir / f"{ln.id}_{key}.json"
        if wav.exists() and meta.exists():
            ledger.log("tts", key, True, ln.id)
        else:
            with Timer() as t:
                x, sr, words = prov.synth(spoken, v)
                x = _resample(np.asarray(x, np.float32), sr)
                y, tmap = _tighten(x, v.max_internal_pause)
                peak = np.abs(y).max() + 1e-9
                y = y * (10 ** (-3 / 20) / peak)  # normalise line peak to -3 dBFS; loudness fixed at master
                _write_wav(wav, y)
                src = "provider"
                if words is not None:
                    words = [dict(w=w["w"], t0=round(_map_t(w["t0"], tmap), 3), t1=round(_map_t(w["t1"], tmap), 3))
                             for w in words]
                else:                              # no word boundaries from this backend: listen back with Whisper
                    if aligner is None:
                        from .asr_check import word_times as aligner
                    words, src = aligner(wav, spoken), "whisper"
                meta.write_text(json.dumps(dict(id=ln.id, text=ln.text, dur=round(len(y) / SR, 3), words=words,
                                                provider=prov.name, words_from=src), ensure_ascii=False, indent=1),
                                encoding="utf-8")
            ledger.log("tts", key, False, ln.id, t.secs)
        m = json.loads(meta.read_text(encoding="utf-8"))
        m["wav"] = str(wav)
        m["key"] = key
        res[ln.id] = m
    return res
