"""V2 Phase E tests (UPGRADE_V2_SPEC.md modules 6.3 and 7): TTS provider interface (edge keys unchanged, a backend
without word boundaries gets Whisper word timings), ASR enhancements (traditional->simplified, clock times /
magnitudes / percentages, word-time alignment, setup-asr), the director's treatment precheck and the storyboard
draft tool."""
import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from kepu.cache import Ledger
from kepu.episode import Episode

ROOT = Path(__file__).resolve().parents[1]
EP = ROOT / "episodes" / "ice-slippery"


def _have_whisper():
    try:
        from kepu.asr_check import Transcriber
        Transcriber()
        return True
    except Exception:
        return False


whisper = pytest.mark.skipif(not _have_whisper(), reason="faster-whisper small not available locally")


# ----------------------------------------------------------------------------- 6.3 TTS providers
def test_edge_keys_unchanged_and_cached():
    from kepu.tts import PROVIDERS, synth_lines
    assert {"edge", "kokoro_local", "gemini_tts", "openai_compatible"} <= set(PROVIDERS)
    ep = Episode(EP)
    L = Ledger()
    synth_lines(ep.script.all_lines(), ep.brief.voice, EP / "03_tts", L)   # would need the network on a miss
    assert all(e["hit"] for e in L.events if e["stage"] == "tts") and len(L.events) == len(ep.script.all_lines())


def test_backend_without_word_boundaries_gets_aligned_words(tmp_path):
    from kepu import tts
    from kepu.schemas import Line, Voice

    class Tone(tts.TTSProvider):
        name = "test_tone"

        def synth(self, text, v):
            sr = 22050
            t = np.arange(int(sr * 0.25 * len(text))) / sr
            x = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
            return tts.apply_rate_pitch(x, sr, v.rate, v.pitch), sr, None
    tts.register(Tone())
    try:
        calls = []

        def aligner(wav, spoken):
            calls.append(spoken)
            return [dict(w=c, t0=0.25 * k, t1=0.25 * (k + 1)) for k, c in enumerate(spoken)]
        v = Voice.model_construct(**{**Voice().model_dump(), "provider": "test_tone"})
        lines = [Line(id="a1", text="冰面很滑"), Line(id="a2", text="冰面很滑", rate="+25%")]
        res = tts.synth_lines(lines, v, tmp_path, Ledger(), aligner=aligner)
        import soundfile as sf
        x, sr = sf.read(res["a1"]["wav"])
        assert sr == 48000 and x.ndim == 1
        assert res["a1"]["words_from"] == "whisper" and [w["w"] for w in res["a1"]["words"]] == list("冰面很滑")
        assert res["a2"]["dur"] < res["a1"]["dur"] * 0.88                      # Line.rate applied by ffmpeg atempo
        assert res["a1"]["key"] != res["a2"]["key"] and len(calls) == 2
        tts.synth_lines(lines, v, tmp_path, Ledger(), aligner=aligner)
        assert len(calls) == 2                                                  # cached, no second alignment
    finally:
        tts.PROVIDERS.pop("test_tone", None)


def test_commercial_backends_explain_what_they_need(monkeypatch):
    from kepu.schemas import Voice
    from kepu.tts import ProviderUnavailable, get_provider
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ProviderUnavailable, match="GEMINI_API_KEY"):
        get_provider("gemini_tts").synth("测试", Voice(provider="gemini_tts", voice_id="Kore"))
    with pytest.raises(ProviderUnavailable, match="endpoint"):
        get_provider("openai_compatible").synth("测试", Voice(provider="openai_compatible", voice_id="alloy"))
    with pytest.raises(ProviderUnavailable):
        get_provider("nope")


# ----------------------------------------------------------------------------- 6.3 ASR
def test_traditional_to_simplified():
    from kepu.asr_check import compare, normalize
    assert normalize("這層會點為麼個們裡來樣說時實經過還結腳從與對開關觀現發應當將頭體") == \
        normalize("这层会点为么个们里来样说时实经过还结脚从与对开关观现发应当将头体")
    assert normalize("學習與問題變化鐘錶電腦網絡車輛") == normalize("学习与问题变化钟表电脑网络车辆")
    assert compare("冰面最外层的水分子", "冰面最外層的水分子")["similarity"] == 1.0


@pytest.mark.parametrize("expected,heard,ok", [
    ("你一脚踩上结冰的路面", "你一脚踩上结冰的露面。", True),      # polyphone: 露面 is lou mian as a word, 露 is also lu
    ("法拉第把两块冰贴在一起", "法拉蒂把两块冰贴在一起", True),
    ("少了邻居的牵绊", "多了邻居的牵绊", False),                   # 少 -> 多 is a misreading
    ("两块冰冻成一块", "两块冰分成两块", False)])
def test_pinyin_tolerates_homophones_only(expected, heard, ok):
    pytest.importorskip("pypinyin")
    from kepu.asr_check import compare
    r = compare(expected, heard)
    assert r["ok"] is ok and r["similarity"] < 0.92
    assert (r["pinyin_similarity"] >= 0.92) is ok


def test_asr_cache_key_tracks_pinyin_backend(monkeypatch):
    import builtins
    from kepu.asr_check import pinyin_backend, pinyin_similarity
    real_import = builtins.__import__

    def no_pypinyin(name, *a, **k):
        if name.split(".")[0] == "pypinyin":
            raise ImportError(name)
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_pypinyin)
    assert pinyin_backend() == "none" and pinyin_similarity("路面", "露面") is None


@pytest.mark.parametrize("a,b,ok", [
    ("3:50", "三点五十", True), ("3点50分", "三点五十分", True), ("三点半", "3:30", True),
    ("1.9万", "一万九千", True), ("30%", "百分之三十", True), ("约千分之三度", "约0.003度", True),
    ("1850年", "一八五零年", True), ("零点零零三", "0.003", True),
    ("3:50", "三点五", False), ("1.9万", "一万八千", False), ("30%", "百分之十三", False)])
def test_numeric_equivalence(a, b, ok):
    from kepu.cnnum import same_numbers
    assert same_numbers(a, b)[0] is ok


def test_align_chars_interpolates():
    from kepu.asr_check import align_chars
    heard = [("冰", 0.0, 0.2), ("面", 0.2, 0.4), ("滑", 0.8, 1.0)]       # 很 not recognised
    w = align_chars("冰面很滑！", heard)
    assert [x["w"] for x in w] == list("冰面很滑")
    assert w[2]["t0"] == pytest.approx(0.4) and w[2]["t1"] == pytest.approx(0.8) and w[3]["t0"] == 0.8


@whisper
def test_word_times_match_edge_boundaries():
    from kepu.asr_check import word_times
    from kepu.tts import get_provider
    ep = Episode(EP)
    ln = next(l for l in ep.script.all_lines() if l.id == "l07")
    key = get_provider("edge").key(ln.spoken(), ep.brief.voice)
    meta = json.loads((EP / "03_tts" / f"l07_{key}.json").read_text(encoding="utf-8"))
    edge = [w["t0"] + (w["t1"] - w["t0"]) * k / len(w["w"]) for w in meta["words"] for k in range(len(w["w"]))]
    wt = word_times(EP / "03_tts" / f"l07_{key}.wav", ln.spoken())
    err = sorted(abs(a - b["t0"]) for a, b in zip(edge, wt))
    assert len(wt) == len(edge) and err[len(err) // 2] < 0.1 and err[-1] < 0.3


@whisper
def test_setup_asr_reports_ready(capsys):
    from kepu.asr_check import setup_asr
    assert setup_asr() == 0 and "ASR ready" in capsys.readouterr().out


# ----------------------------------------------------------------------------- 7.1 treatment precheck
GOOD = """# 导演阐述
## 候选叙事结构
- 方案 A：误区拆解
- 方案 B：历史侦探
- 方案 C：微观漫游
## 最终选型理由
选 A。
## 6 步开场
1. 踩冰 2. 打滑
1. 感官
2. 反常识
3. 悬念
4. 赌注
5. 误区
6. 主线
## 量级换算表
| 数字 | 类比 |
|---|---|
| 0.003 ℃ | 一根头发丝 |
| 4.6e4 Pa | 一只脚 |
## 反常识因果桥
压力不够，所以靠表面预融。
## 逐镜尺度与构图
s01 近景……
## 三层声效表
| 层 | 内容 |
|---|---|
| 环境 | 风 |
| 动作 | 脚步 |
| 音乐 | 弦乐 |
## 刻意静音与 J/L-cut
- l18 前刻意静音 0.7 s
- s06h J-cut 0.3 s
"""


def test_treatment_check():
    from kepu.treatment import check
    assert check(GOOD) == []
    assert check(None) and "不存在" in check(None)[0]
    bad = check(GOOD.replace("- 方案 C：微观漫游\n", "").replace("| 音乐 | 弦乐 |\n", "")
                .replace("## 刻意静音与 J/L-cut", "## 声音留空规划").replace("- s06h J-cut 0.3 s\n", "")
                .replace("- l18 前刻意静音 0.7 s", "- l18 前停一下"))
    assert any("3 套" in p for p in bad) and any("声效" in p for p in bad) and any("静音" in p for p in bad)


def test_build_blocks_without_treatment(tmp_path):
    from kepu import cli
    ep = tmp_path / "ep"
    ep.mkdir()
    for f in ("00_brief.yaml", "01_facts.yaml", "02_script.yaml", "02b_onscreen.yaml", "05_storyboard.yaml"):
        shutil.copy(EP / f, ep / f)
    with pytest.raises(cli.GateFailure) as e:
        cli.build(ep, "lint", "preview", True, None)
    assert e.value.gate == "treatment" and e.value.code == 9
    (ep / "01.5_treatment.md").write_text(GOOD, encoding="utf-8")
    cli.build(ep, "lint", "preview", True, None)                                 # passes the gate
    assert json.loads((ep / "qa" / "treatment.json").read_text(encoding="utf-8"))["problems"] == []
    assert not (ep / ".build.lock").exists()


# ----------------------------------------------------------------------------- 7.2 storyboard draft
def test_storyboard_draft(tmp_path):
    from kepu import modeling_style
    from kepu.schemas import Storyboard, TIER_BY_TYPE, shot_engine
    from kepu.storyboard_draft import draft, write_draft
    ep = tmp_path / "ep"
    shutil.copytree(EP, ep, ignore=shutil.ignore_patterns(".cache", "07_render", "03_tts", "10_out", "qa", "variants"))
    before = (ep / "05_storyboard.yaml").read_text(encoding="utf-8")
    r = draft(ep)
    sb = Storyboard(**r["storyboard"])
    lines = [l for s in sb.shots for l in s.lines]
    assert lines == [l.id for l in Episode(ep).script.all_lines()]                  # every line once, in order
    assert any(TIER_BY_TYPE.get(s.type) == "macro" or s.scale_tier == "macro" for s in sb.shots)
    assert shot_engine(sb.shots[-1]) == "web" and sb.shots[-1].type == "END_CARD"
    assert any(s.type == "TITLE_CARD" and shot_engine(s) == "web" for s in sb.shots)
    style = modeling_style.resolve()
    for s in sb.shots:
        band = style["camera_post"]["focal_bands"].get(TIER_BY_TYPE.get(s.type, "medium"))
        if band and s.camera.start:
            assert band[0] <= s.camera.start.lens <= band[1], s.id
        for p in s.props:
            if p.kind in ("peg_doll", "panel", "gauge", "ice_block", "shoe"):
                assert p.place_on, (s.id, p.name)
        for o in s.overlays:
            assert o.copy_ and not ({"text", "value", "name"} & set(o.data))         # text stays with the writer
    assert any(s.audio_lead > 0 for s in sb.shots)                                   # J-cut into the macro shot
    out, rep = write_draft(ep)
    assert out.name == "05_storyboard.draft.yaml" and rep.exists()
    assert (ep / "05_storyboard.yaml").read_text(encoding="utf-8") == before        # never overwritten
