"""Phase 1 regression tests (UPGRADE_PLAN.md §3.10): strict anchors, fact binding, SFX dedupe, sampler, mastering,
ASR comparison, reading time, keepout, probes, black detection, deliverable names. No network, no Blender.
Tests that need the sample library or ffmpeg skip themselves when it is missing."""
import copy
import json
import shutil
import struct
import wave
from pathlib import Path

import numpy as np
import pytest

from kepu.episode import Episode, lint_script
from kepu.timeexpr import TimeExprError, resolve

EP = Path(__file__).resolve().parents[1] / "episodes" / "ice-slippery"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None


def _tl(text, words, t0=10.0):
    return dict(fps=30, lines=[dict(id="l1", text=text, t0=t0, t1=t0 + 3.0)], words={"l1": words})


# ----------------------------------------------------------------------------- 3.1 strict anchors + fact binding
def test_word_anchor_missing_raises():
    tl = _tl("冰面很滑", [dict(w="冰面", t0=10.2, t1=10.6), dict(w="很滑", t0=10.6, t1=11.0)])
    with pytest.raises(TimeExprError):
        resolve("word:l1:摔跤", dict(t0=9.0, t1=14.0), tl)       # before Phase 1 this fell back to the line start


def test_word_anchor_spanning_tts_words_and_mid_word():
    tl = _tl("熔点降低千分之三度", [dict(w="熔点", t0=10.0, t1=10.4), dict(w="降低", t0=10.4, t1=10.8),
                                    dict(w="千分", t0=10.8, t1=11.2), dict(w="之三", t0=11.2, t1=11.6), dict(w="度", t0=11.6, t1=11.8)])
    shot = dict(t0=9.0, t1=14.0)
    assert resolve("word:l1:千分之三", shot, tl) == pytest.approx(1.8)    # first char's word, not "no match"
    assert resolve("word:l1:之三", shot, tl) == pytest.approx(2.2)
    tl2 = _tl("这层准液态层", [dict(w="这", t0=10.0, t1=10.2), dict(w="层准", t0=10.2, t1=10.6), dict(w="液态层", t0=10.6, t1=11.2)])
    assert resolve("word:l1:准液态层", shot, tl2) == pytest.approx(1.4)  # half-way through "层准"


def test_lint_reports_bad_storyboard_anchor():
    ep = Episode(EP)
    s08 = next(s for s in ep.storyboard.shots if s.id == "s08")
    s08.sfx[0].at = "word:l14:晃动"                                       # the original bug: 晃动 is in l15
    errs = [i for i in lint_script(ep) if i["level"] == "error"]
    assert any("晃动" in i["msg"] and i["line"] == "s08" for i in errs), errs


def test_claim_lines_need_fact_refs():
    ep = Episode(EP)
    l09 = next(l for l in ep.script.all_lines() if l.id == "l09")         # "1850年 伦敦"
    l09.fact_refs = []
    errs = [i for i in lint_script(ep) if i["level"] == "error"]
    assert any(i["line"] == "l09" and "fact_refs" in i["msg"] for i in errs)


def test_estimate_needs_marker_on_screen():
    ep = Episode(EP)
    assert not [i for i in lint_script(ep) if i["level"] == "error"]
    s04 = next(s for s in ep.storyboard.shots if s.id == "s04")
    for o in s04.overlays:                                                # remove every "估算" shown in s04
        o.data = json.loads(json.dumps(o.data, ensure_ascii=False).replace("估算", ""))
    errs = [i for i in lint_script(ep) if i["level"] == "error"]
    assert any("estimate" in i["msg"] for i in errs), errs


def test_fact_kind_legacy_migration():
    from kepu.schemas import Fact
    f = Fact(id="x", claim="c", source="s", kind="history")
    assert (f.basis, f.kind) == ("history", "fact")
    g = Fact(id="y", claim="c", source="s", kind="calculation")
    assert (g.basis, g.kind) == ("calculation", "calculation")


# ----------------------------------------------------------------------------- 3.2 SFX
def test_auto_sfx_suppressed_near_explicit():
    from kepu.cache import Ledger
    from kepu.compose import overlay_specs
    from kepu.overlays import OverlayRenderer
    from kepu.qa import double_sfx
    ep = Episode(EP)
    tl = json.loads((EP / "04_timeline.json").read_text(encoding="utf-8"))
    ov = OverlayRenderer(EP / ".cache" / "overlays", Ledger())
    try:
        ev = overlay_specs(ep, tl, ov)["sfx_events"]
    finally:
        ov.close()
    sup = {(e["shot"], e["cue"]) for e in ev if e.get("suppressed")}
    assert ("s08", "pop_soft") in sup                                      # key card no longer double-pops
    explicit = [e for e in ev if e["origin"] == "explicit"]
    for e in ev:                                                          # every auto cue near a hand-placed one is muted
        if e["origin"] == "auto" and any(abs(e["t"] - x["t"]) <= 0.08 for x in explicit):
            assert e.get("suppressed"), e
    assert double_sfx(ev) == []
    assert double_sfx([dict(cue="pop_soft", t=1.0), dict(cue="pop_soft", t=1.05)])     # detector itself works


def test_sfx_high_shelf():
    from kepu import audio
    x = np.random.default_rng(0).standard_normal(48000)
    y = audio.high_shelf(x, 4000, -6.0)
    X, Y = np.abs(np.fft.rfft(x)) ** 2, np.abs(np.fft.rfft(y)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / 48000)
    hi, lo = (f > 10000), (f < 1000)
    assert 10 * np.log10(Y[hi].sum() / X[hi].sum()) == pytest.approx(-6.0, abs=0.5)
    assert abs(10 * np.log10(Y[lo].sum() / X[lo].sum())) < 0.3


# ----------------------------------------------------------------------------- 3.3 sampler
def _sampler():
    from kepu.music import sampler
    try:
        idx = sampler.build_index()
    except Exception as e:
        pytest.skip(f"sample library unavailable: {e}")
    if not idx.get("instruments"):
        pytest.skip("sample library not installed")
    return sampler


def test_sampler_octave_naming_and_pitch_limit():
    sampler = _sampler()
    idx = sampler.build_index()
    for name, d in idx["instruments"].items():
        assert d["naming_error_cents"] < 40, (name, d["naming_error_cents"])   # measured, not guessed
    s = sampler.Sampler(1)
    with pytest.raises(sampler.SampleError):
        s.note("glock", 40, 0.5)                                           # far outside +-4 semitones of any sample


def test_round_robin_no_immediate_repeat():
    sampler = _sampler()
    s = sampler.Sampler(3)
    picks = [s._pick("bass_pizz", 40, 0.4)[0]["file"] for _ in range(6)]
    assert all(a != b for a, b in zip(picks, picks[1:])), picks


def test_long_note_extension_is_seamless():
    sampler = _sampler()
    s = sampler.Sampler(5)
    y = s.note("cello_sus", 52, 16.0, 0.5)                               # far longer than any recording
    m = y.mean(1)
    assert len(m) >= int(16.0 * 48000)
    d = np.abs(np.diff(m[48000: int(15.5 * 48000)]))
    assert d.max() < 8 * np.percentile(d, 99.9) + 1e-6                     # no click at any splice


def test_music_low_frequency_balance():
    _sampler()
    from kepu.music.arrange import render, ev, band_balance_db
    events = [ev(0.0, "bass_pizz", 40, 0.5, 0.5), ev(0.0, "cello_sus", 52, 3.0, 0.4), ev(0.5, "harp", 67, 1.0, 0.4)]
    bus, rep = render(events, 4.0)
    assert band_balance_db(bus) <= -3.0
    assert all(e["pitch"] >= 48 for e in events if e["inst"].endswith("_sus"))


# ----------------------------------------------------------------------------- 3.4 mastering
def test_wav_truncation_detected(tmp_path):
    from kepu.master import WavIntegrityError, check_wav
    p = tmp_path / "x.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes(np.zeros(4800, np.int16).tobytes())
    check_wav(p)
    p.write_bytes(p.read_bytes()[:-1000])                                  # truncated after the header was written
    with pytest.raises(WavIntegrityError):
        check_wav(p)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg missing")
def test_master_gates(tmp_path):
    import soundfile as sf
    from kepu import master
    rng = np.random.default_rng(0)
    t = np.arange(48000 * 20) / 48000
    x = rng.standard_normal(len(t)) * 0.05 * (1 + 0.3 * np.sin(2 * np.pi * 0.5 * t))
    x[::24001] += 0.9                                                     # sharp peaks: linear loudnorm needs a pre-limit
    sf.write(str(tmp_path / "mix.wav"), np.stack([x, x], 1).astype(np.float32), 48000, subtype="FLOAT")
    st = master.master_wav(tmp_path / "mix.wav", tmp_path / "m.wav", master.CEIL0_DB, tmp_path)
    m = master.ebur128(tmp_path / "m.wav")
    assert st["normalization"] == "linear"
    assert abs(m["I"] + 14) <= 0.4 and m["TP"] <= -1.5 and m["LRA"] <= 3.0, m


# ----------------------------------------------------------------------------- 3.5 ASR comparison (no model needed)
def test_cn_number_parse():
    from kepu.cnnum import numbers, same_numbers
    assert numbers("十九") == [19.0] and numbers("两千零二十六") == [2026.0]
    assert numbers("百分之三十") == numbers("30%") == [0.3]
    assert numbers("千分之三") == numbers("0.003") == [0.003]
    assert numbers("零下十五") == numbers("−15") == [-15.0]
    assert same_numbers("1850年", "一八五零年")[0]
    assert numbers("你一脚踩上结冰的路面") == []                           # bare 一 is not a number
    assert same_numbers("零下十几度", "零下10几度")[0]


def test_asr_compare_numbers_and_spelling():
    from kepu.asr_check import compare
    assert compare("熔点只会降低大约千分之三度", "熔點只會降低大約千分之三度")["ok"]    # traditional output
    assert compare("1850年 伦敦", "一八五零年，伦敦")["ok"]                          # numbers spelled out
    bad = compare("熔点只会降低大约千分之三度", "熔点只会降低大约千分之二度")
    assert not bad["ok"] and "numbers" in bad["reasons"][0]                         # misread number fails
    assert not compare("可是算一算", "可是算了算吗")["ok"]


# ----------------------------------------------------------------------------- 3.6 reading time
def test_readcheck_rules():
    from kepu import readcheck as rc
    assert rc.required_seconds("冰面温度") == pytest.approx(4 / 4.5 + 1.5, abs=1e-3)
    assert rc.required_seconds("ok") == 1.8                                # floor
    spec = dict(tpl="readout", shot="s1", data=dict(label="冰面温度"), box=[100, 100, 300, 120], fin=0.2, fout=0.2)
    rows = rc.check([dict(spec, t0=0.0, t1=1.5)], 30, 300)
    assert rows[0]["status"] == "bad"
    rows = rc.check([dict(spec, t0=0.0, t1=3.0)], 30, 300)
    assert rows[0]["status"] == "ok"
    rows = rc.check([dict(spec, t0=0.0, t1=1.0, pass_=True)], 30, 300)
    assert rows[0]["status"] == "pass"
    rows = rc.check([dict(spec, t0=0.0, t1=9.0, box=[1800, 100, 300, 120])], 30, 300)
    assert rows[0]["status"] == "bad" and rows[0]["cropped"]               # cut by the frame edge
    assert rc.check([dict(spec, tpl="subtitle", data=dict(text="很长的字幕" * 4), t0=0, t1=0.5)], 30, 300) == []


# ----------------------------------------------------------------------------- 3.7 keepout + probes
def test_keepout_auto_covers_all_props_and_allow_over():
    from kepu.qa import overlay_keepout
    from kepu.render3d import keepout_objects
    ep = Episode(EP)
    s04 = next(s for s in ep.storyboard.shots if s.id == "s04")
    assert set(keepout_objects(s04)) == {p.name for p in s04.props if p.kind != "empty"}
    spans = [dict(id="s1", t0=0.0, t1=2.0)]
    keep = {"s1": {"lattice": [[0, 0, 1920, 1080]] * 60}}
    lay = [dict(tpl="person_label", t0=0.0, t1=2.0, box=[100, 100, 200, 80], shot="s1")]
    assert overlay_keepout(lay, keep, spans, 30)
    assert overlay_keepout([dict(lay[0], allow_over=["lattice"])], keep, spans, 30) == []


def test_render_key_excludes_probe_lists():
    from kepu.cache import Ledger
    from kepu.overlays import OverlayRenderer
    from kepu.render3d import load_style, probe_job, resolve_cameras, shot_job
    ep = Episode(EP)
    style = load_style(ep.brief.style_preset)
    tl = json.loads((EP / "04_timeline.json").read_text(encoding="utf-8"))
    sp = {s["id"]: s for s in tl["shots"]}
    cams = dict(zip([s.id for s in ep.storyboard.shots], resolve_cameras(ep.storyboard.shots)))
    sh = next(s for s in ep.storyboard.shots if s.id == "s03")
    ov = OverlayRenderer(EP / ".cache" / "overlays", Ledger())
    try:
        r1, p1 = shot_job(sh, cams["s03"], sp["s03"], tl, style, "final", ov)[1], probe_job(sh, cams["s03"], sp["s03"], tl, style, ov)[1]
        sh2 = copy.deepcopy(sh)
        sh2.keepout = ["block"]
        r2, p2 = shot_job(sh2, cams["s03"], sp["s03"], tl, style, "final", ov)[1], probe_job(sh2, cams["s03"], sp["s03"], tl, style, ov)[1]
    finally:
        ov.close()
    assert r1 == r2 and p1 != p2


# ----------------------------------------------------------------------------- 3.8 / 3.9 strips, black, deliverables
def test_blackdetect_whitelist():
    from kepu.strips import unexpected_black
    expected = [(0.0, 0.3), (3.9, 4.3), (25.0, 25.7)]
    assert unexpected_black([(0.0, 0.25), (3.95, 4.27), (25.05, 25.6)], expected) == []
    assert unexpected_black([(12.0, 12.4)], expected) == [(12.0, 12.4)]


def test_strip_windows_cover_the_slip():
    from kepu.strips import windows
    ep = Episode(EP)
    tl = json.loads((EP / "04_timeline.json").read_text(encoding="utf-8"))
    sp = {s["id"]: s for s in tl["shots"]}
    s01 = next(s for s in ep.storyboard.shots if s.id == "s01")
    w = windows(s01, sp["s01"], tl)
    assert any(a <= 3.3 <= b for a, b, _ in w)                             # the slip at "脚下" is in a strip
    assert all(b - a <= 3.0 + 1e-6 for a, b, _ in w)


def test_external_subtitles_not_named_like_video():
    from kepu.compose import subtitle_path
    p = subtitle_path(Path("out"), "final", "zh-CN-YunxiNeural")
    assert p.name == "subtitles_zh.srt" and p.stem != "final"
