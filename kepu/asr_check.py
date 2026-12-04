"""TTS listen-back gate (module 6.2): transcribe every synthesised line with faster-whisper and compare it with
what the line should say.

* Model: faster-whisper "small" (CPU, int8), loaded with local_files_only=True: the gate never downloads
  anything by itself; if the model is not on this machine it reports "cannot check" (AsrUnavailable -> exit
  code 7, which is not a pass).
* Audio: the 48 kHz line WAV, padded with 0.6 s of silence on both sides, resampled to 16 kHz (soxr).
* Text: NFKC, punctuation and spaces removed, traditional->simplified (zhconv when installed, else the built-in
  table kepu/t2s_table.py; Whisper is also steered to simplified by its initial prompt); difflib character
  similarity must be >= 0.92 against Line.asr (if set: legitimate homophones) or the spoken text. With pypinyin
  installed, a toneless pinyin similarity >= 0.92 also passes (homophones read correctly); two characters match
  when they share any reading, so polyphones (露 lu/lou) are not held against the line.
* Numbers are compared by value (kepu/cnnum.py), including clock times (3:50 = 三点五十), magnitudes
  (1.9万 = 一万九千 = 19000) and percentages (30% = 百分之三十): a misread or missing number fails the line even
  when the similarity passes.
* Word timings (V2 6.3): word_times() gives per-character timings from Whisper's word timestamps, aligned to the
  script text, for TTS backends that report no word boundaries (written into the clip metadata by tts.py).
* Model location: KEPU_ASR_MODEL_DIR or kepu.local.yaml `asr_model_dir`, else the Hugging Face cache;
  `python -m kepu setup-asr` checks it and (only with --download, after showing what it fetches) downloads it,
  optionally through a mirror (--mirror -> HF_ENDPOINT=https://hf-mirror.com).
* Forced choice (homophones): Chinese ASR cannot tell same-sounding characters apart (路面/露面, 牵绊/千瓣,
  法拉第/法拉蒂, 它/他), so a text mismatch is not proof of a misreading. When the text check fails, the same
  audio is scored under both readings with Whisper's teacher-forced token probabilities:
      delta = log P(heard | audio) - log P(script | audio)      (nats, summed over tokens)
  The line passes when delta <= FORCED_MAX_DELTA: the audio supports the script about as well as what was heard,
  and the transcript only differs where the language model prefers another spelling. Calibration on the
  ice-slippery clips (qa/asr_calibration.json): real lines 0 .. 6.9, synthetic misreadings (千->三, 零下->零上,
  两->三, 少->多, 冻成一块->分成两块) 12.4 .. 28.9.
* Tail hallucinations: segments that start after the speech has ended with no_speech_prob > 0.5 are dropped.
* Results are cached per (TTS clip key, expected text, model, code, pypinyin version or none), like the TTS
  clips themselves.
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
FORCED_MAX_DELTA = 9.0          # nats; see the module docstring for the calibration
PAD_S = 0.6                     # silence added on both sides before transcription
PROMPT = "以下是普通话的句子，使用简体中文。"
HF_REPO = "Systran/faster-whisper-small"
HF_MIRROR = "https://hf-mirror.com"
T2S = str.maketrans("這層會點為麼個們裡來樣說時實經過還結腳從與對開關觀現發應當將頭體號邊沒讓聽見話熱氣溫壓劃約傳廣單幾倫兩塊貼凍著鄰牽絆動極準態鍵學員寫問間門長東國語讀題顯響驗據變頁譯圖畫錄種統遠選錯際隨電風簡雜難觸該誤證識議負輕較轉進運達釋鏡閉隊雖離須領類驚穩隻研究歷雙嗎呢麼摩擦冰熔降度滑摔踩溜膜層",
                    "这层会点为么个们里来样说时实经过还结脚从与对开关观现发应当将头体号边没让听见话热气温压划约传广单几伦两块贴冻着邻牵绊动极准态键学员写问间门长东国语读题显响验据变页译图画录种统远选错际随电风简杂难触该误证识议负轻较转进运达释镜闭队虽离须领类惊稳只研究历双吗呢么摩擦冰熔降度滑摔踩溜膜层")


class AsrUnavailable(RuntimeError):
    pass


def _t2s_table():
    from .t2s_table import TABLE
    t = dict(TABLE)
    t.update({chr(k): v for k, v in T2S.items()})
    return str.maketrans(t)


_T2S_FULL = None


def to_simplified(s: str) -> str:
    """Traditional -> simplified: zhconv (full MediaWiki table) if installed, else the built-in table."""
    global _T2S_FULL
    try:
        import zhconv
        return zhconv.convert(s, "zh-cn")
    except ImportError:
        if _T2S_FULL is None:
            _T2S_FULL = _t2s_table()
        return s.translate(_T2S_FULL)


def normalize(s: str, t2s: bool = True) -> str:
    s = unicodedata.normalize("NFKC", s)
    if t2s:
        s = to_simplified(s)
    return "".join(c for c in s if not (unicodedata.category(c).startswith(("P", "Z", "S")) or c.isspace()))


def pinyin_backend() -> str:
    """'pypinyin <version>' or 'none': part of the ASR cache key, since installing pypinyin changes verdicts."""
    try:
        import pypinyin
    except ImportError:
        return "none"
    return f"pypinyin {pypinyin.__version__}"


def _readings(text: str) -> list[frozenset]:
    """Every toneless reading of each character, looked up one character at a time so a polyphone keeps all of
    its readings (露 = lu / lou: in the word 露面 pypinyin would give only lou, but the TTS may have said lu)."""
    from pypinyin import Style, pinyin
    return [frozenset(pinyin(ch, style=Style.NORMAL, heteronym=True)[0]) for ch in text]


def pinyin_similarity(a: str, b: str) -> float | None:
    """Toneless pinyin similarity: 2 * LCS / (len a + len b), where two characters match when they share any
    reading (homophones and polyphones count as equal). None when pypinyin is not installed."""
    try:
        ra, rb = _readings(a), _readings(b)
    except ImportError:
        return None
    if not ra and not rb:
        return 1.0
    prev = [0] * (len(rb) + 1)
    for x in ra:
        cur = [0]
        for j, y in enumerate(rb):
            cur.append(prev[j] + 1 if x & y else max(prev[j + 1], cur[j]))
        prev = cur
    return 2 * prev[-1] / (len(ra) + len(rb))


def compare(expected: str, transcript: str, threshold: float = THRESHOLD) -> dict:
    # numbers are compared by value below; spelled differently (1850 / 一八五零) they must not lower similarity
    a, b = normalize(strip_numbers(expected)), normalize(strip_numbers(transcript))
    sim = difflib.SequenceMatcher(None, a, b).ratio() if a or b else 1.0
    num_ok, ne, ng = same_numbers(expected, transcript)
    psim = pinyin_similarity(a, b) if sim < threshold else None
    reasons = []
    if sim < threshold and not (psim is not None and psim >= threshold):
        reasons.append(f"similarity {sim:.3f} < {threshold}" + (f" (pinyin {psim:.3f})" if psim is not None else ""))
    if not num_ok:
        reasons.append(f"numbers differ: expected {ne}, heard {ng}")
    return dict(ok=not reasons, similarity=round(sim, 3), pinyin_similarity=round(psim, 3) if psim is not None else None,
                numbers_expected=[str(x) for x in ne],
                numbers_heard=[str(x) for x in ng], reasons=reasons, expected=expected, heard=transcript)


class Transcriber:
    def __init__(self, model: str = MODEL, model_dir: str | None = None):
        try:
            from faster_whisper import WhisperModel
            from faster_whisper.tokenizer import Tokenizer
        except ImportError as e:
            raise AsrUnavailable(f"faster-whisper is not installed ({e})") from e
        model_dir = model_dir or model_dir_config()
        try:
            self.model = WhisperModel(model_dir or model, device="cpu", compute_type=COMPUTE, local_files_only=True)
        except Exception as e:                       # model files missing from the local cache
            raise AsrUnavailable(f"Whisper model '{model}' is not available locally ({type(e).__name__}: {e}); "
                                 f"run `python -m kepu setup-asr`") from e
        self.tok = Tokenizer(self.model.hf_tokenizer, self.model.model.is_multilingual, task="transcribe", language="zh")
        self.name = model

    @staticmethod
    def load(wav: str) -> tuple[np.ndarray, float]:
        """16 kHz mono float32, padded with PAD_S of silence on both sides; plus the end of speech (s)."""
        import soundfile as sf
        import soxr
        x, sr = sf.read(wav, always_2d=True, dtype="float32")
        x = x.mean(1)
        pad = np.zeros(int(PAD_S * sr), np.float32)
        y = soxr.resample(np.concatenate([pad, x, pad]), sr, 16000, quality="HQ").astype(np.float32)
        return y, PAD_S + len(x) / sr

    def transcribe(self, audio: np.ndarray, speech_end: float | None = None) -> str:
        segs, _ = self.model.transcribe(audio, language="zh", beam_size=5, initial_prompt=PROMPT,
                                        condition_on_previous_text=False, vad_filter=False)
        keep = [s for s in segs if not (speech_end is not None and s.start > speech_end - 0.1 and s.no_speech_prob > 0.5)]
        return "".join(s.text for s in keep).strip()

    def logp(self, audio: np.ndarray, text: str) -> float:
        """Teacher-forced log probability of `text` (punctuation removed) given the audio, summed over tokens."""
        from faster_whisper.audio import pad_or_trim
        feats = self.model.feature_extractor(audio)
        enc = self.model.encode(pad_or_trim(feats))
        toks = self.tok.encode(normalize(text, t2s=False))
        if not toks:
            return 0.0
        r = self.model.model.align(enc, self.tok.sot_sequence, [toks], feats.shape[-1])[0]
        p = np.clip(np.asarray(r.text_token_probs[: len(toks)], dtype=np.float64), 1e-9, 1.0)
        return float(np.log(p).sum())

    def __call__(self, wav: str) -> str:
        audio, end = self.load(wav)
        return self.transcribe(audio, end)


def model_dir_config() -> str | None:
    import os
    from .paths import local_config
    return os.environ.get("KEPU_ASR_MODEL_DIR") or local_config().get("asr_model_dir")


_TR = None


def shared_transcriber() -> Transcriber:
    global _TR
    if _TR is None:
        _TR = Transcriber()
    return _TR


def align_chars(script: str, heard: list[tuple[str, float, float]]) -> list[dict]:
    """Per-character timings of `script` from recognised characters with times: matching characters take the
    heard timing, the others are interpolated between their matched neighbours. -> [{w, t0, t1}]."""
    chars = [c for c in script if not (unicodedata.category(c).startswith(("P", "Z", "S")) or c.isspace())]
    if not chars:
        return []
    hs = "".join(normalize(c) or "?" for c, _, _ in heard)
    ss = "".join(normalize(c) or "?" for c in chars)
    t0 = [None] * len(chars)
    t1 = [None] * len(chars)
    for blk in difflib.SequenceMatcher(None, ss, hs, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            t0[blk.a + k], t1[blk.a + k] = heard[blk.b + k][1], heard[blk.b + k][2]
    known = [i for i, v in enumerate(t0) if v is not None]
    start = heard[0][1] if heard else 0.0
    end = heard[-1][2] if heard else 0.3 * len(chars)
    for i in range(len(chars)):
        if t0[i] is not None:
            continue
        prev = max((k for k in known if k < i), default=None)
        nxt = min((k for k in known if k > i), default=None)
        a = t1[prev] if prev is not None else start
        b = t0[nxt] if nxt is not None else end
        lo = prev if prev is not None else -1
        hi = nxt if nxt is not None else len(chars)
        u0, u1 = (i - lo - 1) / (hi - lo - 1), (i - lo) / (hi - lo - 1)
        t0[i], t1[i] = a + (b - a) * u0, a + (b - a) * u1
    return [dict(w=c, t0=round(max(0.0, x), 3), t1=round(max(0.0, y), 3)) for c, x, y in zip(chars, t0, t1)]


def word_times(wav, spoken: str, tr: Transcriber | None = None) -> list[dict]:
    """Word (character) timings of a TTS clip in clip seconds, from Whisper word timestamps (V2 6.3 back-fill for
    TTS backends without word boundaries)."""
    tr = tr or shared_transcriber()
    audio, end = tr.load(str(wav))
    segs, _ = tr.model.transcribe(audio, language="zh", beam_size=5, initial_prompt=PROMPT, word_timestamps=True,
                                  condition_on_previous_text=False, vad_filter=False)
    heard = []
    for sgm in segs:
        if sgm.start > end - 0.1 and sgm.no_speech_prob > 0.5:
            continue
        for w in sgm.words or []:
            cs = [c for c in w.word.strip() if not (unicodedata.category(c).startswith(("P", "Z", "S")) or c.isspace())]
            for k, c in enumerate(cs):                      # split a multi-character word evenly
                a = w.start + (w.end - w.start) * k / len(cs)
                b = w.start + (w.end - w.start) * (k + 1) / len(cs)
                heard.append((c, a - PAD_S, b - PAD_S))
    return align_chars(spoken, heard)


def setup_asr(download: bool = False, mirror: bool = False, model_dir: str | None = None) -> int:
    """`python -m kepu setup-asr`: report whether the listen-back model is available; download it only when asked."""
    import os
    try:
        Transcriber(model_dir=model_dir)
        print(f"ASR ready: faster-whisper {MODEL} ({model_dir or model_dir_config() or 'Hugging Face cache'})")
        return 0
    except AsrUnavailable as e:
        print(f"ASR not available: {e}")
    src = HF_MIRROR if mirror else os.environ.get("HF_ENDPOINT", "https://huggingface.co")
    print(f"needed: {HF_REPO} (CTranslate2 int8-ready weights, about 480 MB) from {src}"
          + (f" into {model_dir}" if model_dir else " into the Hugging Face cache"))
    if not download:
        print("nothing downloaded: re-run with --download to fetch it (add --mirror to use hf-mirror.com), or put the "
              "model files in a folder and set KEPU_ASR_MODEL_DIR / kepu.local.yaml asr_model_dir")
        return 7
    if mirror:
        os.environ["HF_ENDPOINT"] = HF_MIRROR
    from huggingface_hub import snapshot_download
    path = snapshot_download(HF_REPO, local_dir=model_dir) if model_dir else snapshot_download(HF_REPO)
    print(f"downloaded to {path}")
    Transcriber(model_dir=model_dir)
    print("ASR ready")
    return 0


def judge(expected: str, wav: str, tr: Transcriber) -> dict:
    """Text check first; if it fails, the forced-choice check decides (see module docstring)."""
    audio, end = tr.load(wav)
    heard = tr.transcribe(audio, end)
    r = compare(expected, heard)
    r["method"] = "pinyin" if r["ok"] and r["similarity"] < THRESHOLD else "text"
    if not r["ok"]:
        delta = tr.logp(audio, heard) - tr.logp(audio, expected)
        r["forced_delta"] = round(delta, 2)
        if delta <= FORCED_MAX_DELTA:
            r.update(ok=True, method="forced_choice",
                     note=f"transcript differs, but the audio fits the script (delta {delta:.2f} <= {FORCED_MAX_DELTA}): "
                          + "; ".join(r["reasons"]))
            r["reasons"] = []
        else:
            r["reasons"].append(f"audio fits what was heard better than the script (delta {delta:.2f} > {FORCED_MAX_DELTA})")
    return r


def expected_text(line) -> str:
    return line.asr or line.say or line.text


def check_lines(lines, tts: dict, cache_dir: Path, ledger: Ledger, transcriber: Transcriber | None = None) -> list[dict]:
    """One result per line (cached). Raises AsrUnavailable if a transcription is needed and no model is present."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    ver = code_version("asr_check.py", "cnnum.py")
    out = []
    for ln in lines:
        exp = expected_text(ln)
        key = h(tts[ln.id]["key"], exp, MODEL, COMPUTE, ver, pinyin_backend())
        p = cache_dir / f"{ln.id}_{key}.json"
        if p.exists():
            ledger.log("asr", key, True, ln.id)
            out.append(json.loads(p.read_text(encoding="utf-8")))
            continue
        if transcriber is None:
            transcriber = Transcriber()
        with Timer() as t:
            r = dict(id=ln.id, **judge(exp, tts[ln.id]["wav"], transcriber))
        p.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        ledger.log("asr", key, False, ln.id, t.secs)
        out.append(r)
    return out
