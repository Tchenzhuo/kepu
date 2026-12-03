"""Mastering + mux (module 2.3): two-pass LINEAR loudnorm -> 4x-oversampled (192 kHz) limiter -> AAC ->
true-peak verification on the encoded file -> audio-only retry -> atomic replace.

    pass 1   loudnorm=I=-14:TP=-1.2:LRA=11:print_format=json            (pre-attenuate first if the mix is > 0 LUFS)
    pass 2   loudnorm=...:measured_*:linear=true,aresample=192000,
             alimiter=limit=<ceil>:attack=10:release=200:level=disabled:latency=1,aresample=48000
    verify   ebur128=peak=true on the muxed mp4; while TP > -1.5 dBTP: lower the ceiling and re-encode audio only
             (-c:v copy), at most 3 retries.

loudnorm silently falls back to DYNAMIC (AGC) mode when the linear gain would push the true peak past its TP
target; we check `normalization_type` and, if needed, pre-limit the mix (also 4x oversampled) so linear is
always possible. Hard gates (QA): I = -14.0 +- 0.4 LUFS, TP <= -1.5 dBTP, LRA <= 3.0 LU.
"""
from __future__ import annotations

import json
import os
import re
import struct
import subprocess
from pathlib import Path

TARGET_I, TARGET_TP, TARGET_LRA = -14.0, -1.2, 11.0      # loudnorm targets (pass 1/2)
GATE_I_TOL, GATE_TP, GATE_LRA = 0.4, -1.5, 3.0           # delivery gates
CEIL0_DB = -1.6                                           # limiter ceiling (0.8318 linear)
MAX_RETRIES = 3
FF = ["ffmpeg", "-hide_banner", "-nostats"]


class WavIntegrityError(RuntimeError):
    pass


class MasterError(RuntimeError):
    pass


def check_wav(path) -> dict:
    """RIFF/WAVE sanity: the `data` chunk length must match the bytes actually present (no truncated files)."""
    p = Path(path)
    b = p.read_bytes()
    if len(b) < 12 or b[:4] != b"RIFF" or b[8:12] != b"WAVE":
        raise WavIntegrityError(f"{p.name}: not a RIFF/WAVE file")
    pos, fmt, data = 12, None, None
    while pos + 8 <= len(b):
        cid, size = b[pos:pos + 4], struct.unpack("<I", b[pos + 4:pos + 8])[0]
        if cid == b"fmt ":
            fmt = struct.unpack("<HHIIHH", b[pos + 8:pos + 24])
        if cid == b"data":
            data = (pos + 8, size)
            break
        pos += 8 + size + (size & 1)
    if fmt is None or data is None:
        raise WavIntegrityError(f"{p.name}: missing fmt/data chunk")
    off, size = data
    actual = len(b) - off
    if size not in (0xFFFFFFFF,) and size != actual and size != actual - (actual & 1):
        raise WavIntegrityError(f"{p.name}: data chunk says {size} bytes, file has {actual}")
    ch, rate, bits = fmt[1], fmt[2], fmt[5]
    return dict(channels=ch, rate=rate, bits=bits, seconds=round(size / max(1, ch * bits // 8) / rate, 3))


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise MasterError(f"ffmpeg failed ({r.returncode}): {' '.join(cmd[:8])} ...\n{r.stderr[-1500:]}")
    return r


def loudnorm_measure(src, pre_db: float = 0.0) -> dict:
    af = (f"volume={pre_db:.2f}dB," if pre_db else "") + f"loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json"
    r = _run(FF + ["-i", str(src), "-af", af, "-f", "null", "-"])
    js = r.stderr[r.stderr.rfind("{"): r.stderr.rfind("}") + 1]
    return {k: (float(v) if k != "normalization_type" else v) for k, v in json.loads(js).items()}


def ebur128(path) -> dict:
    """Integrated loudness, LRA and true peak of a file (audio stream), as the delivery gates measure them."""
    r = _run(FF + ["-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"])
    s = r.stderr[r.stderr.rfind("Summary:"):]
    get = lambda k: float(re.search(k + r":\s+(-?[\d.]+|-inf)", s).group(1).replace("-inf", "-120"))
    return dict(I=get("I"), LRA=get("LRA"), TP=get("Peak"))


def _limiter(ceil_db: float, attack: float = 10, release: float = 200) -> str:
    return (f"aresample=192000,alimiter=limit={max(0.0625, 10 ** (ceil_db / 20)):.4f}:attack={attack}:release={release}:"
            f"level=disabled:latency=1,aresample=48000")


def master_wav(src, dst, ceil_db: float = CEIL0_DB, work: Path | None = None) -> dict:
    """Pass 1 + pass 2 -> dst (48 kHz, 24-bit). Guarantees the loudnorm stage ran in linear mode."""
    src, dst = Path(src), Path(dst)
    check_wav(src)
    work = work or dst.parent
    m = loudnorm_measure(src)
    pre_db = 0.0
    if m["input_i"] > 0:                                     # absurdly hot input: attenuate and re-measure
        pre_db = -(m["input_i"] - TARGET_I)
        m = loudnorm_measure(src, pre_db)
    stage = src
    prelimited = 0
    while m["input_tp"] + (TARGET_I - m["input_i"]) > TARGET_TP - 0.1:   # linear impossible -> pre-limit (4x oversampled)
        if prelimited >= 4:
            raise MasterError(f"cannot make linear loudnorm possible (TP {m['input_tp']}, I {m['input_i']})")
        gain = TARGET_I - m["input_i"]
        ceil = TARGET_TP - 0.4 - gain - 0.3 * prelimited              # re-measure: limiting lowers I, so iterate
        nxt = work / f"_premaster_limited{prelimited}.wav"
        _run(FF + ["-y", "-i", str(stage), "-af", (f"volume={pre_db:.2f}dB," if pre_db else "") + _limiter(ceil, 5, 50),
                   "-c:a", "pcm_s24le", str(nxt)])
        stage, pre_db, prelimited = nxt, 0.0, prelimited + 1
        m = loudnorm_measure(stage)
    ln = (f"loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
          f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true:print_format=json")
    af = (f"volume={pre_db:.2f}dB," if pre_db else "") + ln + "," + _limiter(ceil_db)
    r = _run(FF + ["-y", "-i", str(stage), "-af", af, "-c:a", "pcm_s24le", "-ar", "48000", str(dst)])
    js = json.loads(r.stderr[r.stderr.rfind("{"): r.stderr.rfind("}") + 1])
    if js.get("normalization_type") != "linear":
        raise MasterError(f"loudnorm fell back to {js.get('normalization_type')} mode")
    check_wav(dst)
    return dict(input_i=m["input_i"], input_tp=m["input_tp"], input_lra=m["input_lra"], prelimited=prelimited,
                ceil_db=round(ceil_db, 2), normalization=js.get("normalization_type"))


def _mux(video, audio, out):
    _run(FF + ["-y", "-i", str(video), "-i", str(audio), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
               "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-shortest", "-movflags", "+faststart", str(out)])


def master_and_mux(mix_wav, video, final_mp4, work: Path) -> dict:
    """Master the mix, mux it with the (copied) video into final_mp4 atomically, verify TP on the encoded file."""
    final_mp4 = Path(final_mp4)
    part = final_mp4.with_name(final_mp4.stem + ".part.mp4")
    ceil, attempts = CEIL0_DB, []
    try:
        for attempt in range(MAX_RETRIES + 1):
            master = Path(work) / "mix_master.wav"
            st = master_wav(mix_wav, master, ceil, work)
            _mux(video, master, part)
            meas = ebur128(part)
            attempts.append(dict(ceil_db=round(ceil, 2), **meas))
            if meas["TP"] <= GATE_TP:
                break
            # lower the ceiling by the overshoot + 0.2 dB margin (the reference used peak + 1.3 against a -1.0
            # threshold; our gate is -1.5 dBTP, so the step is measured against that)
            ceil -= (meas["TP"] - GATE_TP) + 0.2
        os.replace(part, final_mp4)
    finally:
        if part.exists():
            part.unlink()
        for tmp in Path(work).glob("_premaster_limited*.wav"):   # intermediate pre-limiter passes
            tmp.unlink()
    final = attempts[-1]
    return dict(master=str(Path(work) / "mix_master.wav"), attempts=attempts, **st,
                output_i=final["I"], output_tp=final["TP"], output_lra=final["LRA"],
                gates=dict(I=abs(final["I"] - TARGET_I) <= GATE_I_TOL, TP=final["TP"] <= GATE_TP, LRA=final["LRA"] <= GATE_LRA))
