"""TTS listen-back gate (module 6.2): transcribe every synthesised line with faster-whisper and compare it with
what the line should say.

* Model: faster-whisper "small" (CPU, int8), loaded with local_files_only=True: the gate never downloads
  anything by itself; if the model is not on this machine it reports "cannot check" (AsrUnavailable -> exit
  code 7, which is not a pass).
* Audio: the 48 kHz line WAV, padded with 0.6 s of silence on both sides, resampled to 16 kHz (soxr).
* Text: NFKC, punctuation and spaces removed, a small traditional->simplified map (Whisper is steered to
  simplified with a simplified-Chinese initial prompt); difflib character similarity must be >= 0.92 against
  Line.asr (if set: legitimate homophones) or the spoken text.
* Numbers are compared by value (kepu/cnnum.py): a misread or missing number fails the line even when the
  similarity passes.
* Results are cached per (TTS clip key, expected text, model, code), like the TTS clips themselves.
"""
from __future__ import annotations

import difflib
import json
import unicodedata
from pathlib import Path

import numpy as np

from .cache import Ledger, Timer, code_version, h
from .cnnum import same_numbers, strip_numbers

MODEL, COMPUTE, THRESHOLD = "small", "int8", 0.92
PROMPT = "以下是普通话的句子，使用简体中文。"
T2S = str.maketrans("這層會點為麼個們裡來樣說時實經過還結腳從與對開關觀現發應當將頭體號邊沒讓聽見話熱氣溫壓劃約傳廣單幾倫兩塊貼凍著鄰牽絆動極準態鍵學員寫問間門長東國語讀題顯響驗據變頁譯圖畫錄種統遠選錯際隨電風簡雜難觸該誤證識議負輕較轉進運達釋鏡閉隊雖離須領類驚穩隻研究歷雙嗎呢麼摩擦冰熔降度滑摔踩溜膜層",
                    "这层会点为么个们里来样说时实经过还结脚从与对开关观现发应当将头体号边没让听见话热气温压划约传广单几伦两块贴冻着邻牵绊动极准态键学员写问间门长东国语读题显响验据变页译图画录种统远选错际随电风简杂难触该误证识议负轻较转进运达释镜闭队虽离须领类惊稳只研究历双吗呢么摩擦冰熔降度滑摔踩溜膜层")


class AsrUnavailable(RuntimeError):
    pass


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(T2S)
    return "".join(c for c in s if not (unicodedata.category(c).startswith(("P", "Z", "S")) or c.isspace()))


def compare(expected: str, transcript: str, threshold: float = THRESHOLD) -> dict:
    # numbers are compared by value below; spelled differently (1850 / 一八五零) they must not lower similarity
    a, b = normalize(strip_numbers(expected)), normalize(strip_numbers(transcript))
    sim = difflib.SequenceMatcher(None, a, b).ratio() if a or b else 1.0
    num_ok, ne, ng = same_numbers(expected, transcript)
    reasons = []
    if sim < threshold:
        reasons.append(f"similarity {sim:.3f} < {threshold}")
    if not num_ok:
        reasons.append(f"numbers differ: expected {ne}, heard {ng}")
    return dict(ok=not reasons, similarity=round(sim, 3), numbers_expected=[str(x) for x in ne],
                numbers_heard=[str(x) for x in ng], reasons=reasons, expected=expected, heard=transcript)


class Transcriber:
    def __init__(self, model: str = MODEL):
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise AsrUnavailable(f"faster-whisper is not installed ({e})") from e
        try:
            self.model = WhisperModel(model, device="cpu", compute_type=COMPUTE, local_files_only=True)
        except Exception as e:                       # model files missing from the local cache
            raise AsrUnavailable(f"Whisper model '{model}' is not available locally ({type(e).__name__}: {e})") from e
        self.name = model

    def __call__(self, wav: str) -> str:
        import soundfile as sf
        import soxr
        x, sr = sf.read(wav, always_2d=True, dtype="float32")
        x = x.mean(1)
        pad = np.zeros(int(0.6 * sr), np.float32)
        x = soxr.resample(np.concatenate([pad, x, pad]), sr, 16000, quality="HQ").astype(np.float32)
        segs, _ = self.model.transcribe(x, language="zh", beam_size=5, initial_prompt=PROMPT,
                                        condition_on_previous_text=False, vad_filter=False)
        return "".join(s.text for s in segs).strip()


def expected_text(line) -> str:
    return line.asr or getattr(line, "say", None) or line.text


def check_lines(lines, tts: dict, cache_dir: Path, ledger: Ledger, transcriber: Transcriber | None = None) -> list[dict]:
    """One result per line (cached). Raises AsrUnavailable if a transcription is needed and no model is present."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    ver = code_version("asr_check.py", "cnnum.py")
    out = []
    for ln in lines:
        exp = expected_text(ln)
        key = h(tts[ln.id]["key"], exp, MODEL, COMPUTE, ver)
        p = cache_dir / f"{ln.id}_{key}.json"
        if p.exists():
            ledger.log("asr", key, True, ln.id)
            out.append(json.loads(p.read_text(encoding="utf-8")))
            continue
        if transcriber is None:
            transcriber = Transcriber()
        with Timer() as t:
            r = dict(id=ln.id, **compare(exp, transcriber(tts[ln.id]["wav"])))
        p.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        ledger.log("asr", key, False, ln.id, t.secs)
        out.append(r)
    return out
