"""V2 Phase D tests (UPGRADE_V2_SPEC.md modules 5, 6.1, 6.2): engine routing and the web render pipeline, PID
locks, J/L-cut (audio_lead) and hush_before on the timeline and in the mix, music phrasing and the per-chapter
cache, LRA band, per-shot luma consistency, subtitle contrast + adaptive scrim, rights ledger and end-card credits,
and the real literature page template."""
import json
import os
import types
from pathlib import Path

import numpy as np
import pytest

from kepu.cache import Ledger
from kepu.schemas import Shot, shot_engine

ROOT = Path(__file__).resolve().parents[1]
EP = ROOT / "episodes" / "ice-slippery"
CAM = dict(start=dict(pos=[0, -1, 0], look_at=[0, 0, 0]))


def shot(**kw):
    base = dict(id="x", type="CHAR_STAGE", set="stage", lines=[], camera=CAM)
    return Shot(**{**base, **kw})


# ----------------------------------------------------------------------------- 5.1 engine routing + web engine
def test_engine_routing():
    assert shot_engine(shot(type="END_CARD")) == "web"
    assert shot_engine(shot(type="TITLE_CARD", props=[dict(kind="mascot_icecube", name="m")])) == "blender"   # 3D content
    assert shot_engine(shot(type="DOC_ON_DESK")) == "blender"                       # flat docs need a web template
    assert shot_engine(shot(type="DOC_ON_DESK", web=dict(tpl="doc_scan"))) == "web"
    assert shot_engine(shot(type="CHAR_STAGE", engine="web")) == "web"
    assert shot_engine(shot(type="END_CARD", engine="blender")) == "blender"


def test_web_engine_renders_frames_in_parallel(tmp_path):
    from kepu.modeling_style import resolve
    from kepu.render_web import render_web_shot, web_job
    sh = shot(type="END_CARD", web=dict(tpl="backdrop", data=dict(level=0.6, seed=3)))
    span = dict(id="x", t0=0, t1=0.4, f0=0, f1=12, frames=12)
    tl = dict(fps=30)
    st = resolve()
    L = Ledger()
    d = render_web_shot(sh, span, tl, st, "preview", tmp_path, L, workers=2)
    frames = sorted(d.glob("f_*.jpg"))
    assert len(frames) == 12 and (d / "DONE").exists()
    from PIL import Image
    a, b = (np.asarray(Image.open(f), dtype=float) for f in (frames[0], frames[-1]))
    assert a.shape == (540, 960, 3) and 5 < a.mean() < 200
    assert np.abs(a - b).mean() > 0.05                                       # animated (motes drift)
    again = render_web_shot(sh, span, tl, st, "preview", tmp_path, L, workers=2)
    assert again == d and L.events[-1]["hit"]                                # cached
    k2 = web_job(sh, span, tl, resolve("technical_cutaway_lab"), "preview")[1]
    assert k2 != web_job(sh, span, tl, st, "preview")[1]                     # style changes the frames


# ----------------------------------------------------------------------------- 5.1 PID locks
def test_pid_lock(tmp_path):
    from kepu.locks import LockError, PidLock, pid_alive
    assert pid_alive(os.getpid()) and not pid_alive(0)
    p = tmp_path / "ep" / ".build.lock"
    with PidLock(p):
        assert p.read_text().strip() == str(os.getpid())
    assert not p.exists()
    p.write_text(f"{os.getppid()}\n")                                         # a live process owns it
    with pytest.raises(LockError):
        PidLock(p).acquire()
    p.write_text("4000000\n")                                                 # stale: no such process
    with PidLock(p):
        assert p.read_text().strip() == str(os.getpid())


# ----------------------------------------------------------------------------- 6.2 timeline: J/L-cut and hush
def _tts(script):
    return {l.id: dict(dur=1.0, words=[], wav="x.wav", key="k") for l in script.all_lines()}


def test_audio_lead_moves_only_the_cut():
    from kepu.episode import Episode
    from kepu.timeline import build_timeline
    ep = Episode(EP)
    sb = ep.storyboard.model_copy(deep=True)
    for sh in sb.shots:
        sh.audio_lead = 0.0
    base = build_timeline(ep.script, sb, _tts(ep.script), 30)
    i = next(k for k, s in enumerate(sb.shots) if s.id == "s07")
    sb.shots[i].audio_lead = 0.5
    jc = build_timeline(ep.script, sb, _tts(ep.script), 30)
    a, b = base["shots"][i], jc["shots"][i]
    assert b["f0"] - a["f0"] == 15                                            # J-cut: picture cuts 0.5 s later
    assert jc["shots"][i - 1]["f1"] == b["f0"]                                # previous shot carries the sound in
    assert [l["f0"] for l in base["lines"]] == [l["f0"] for l in jc["lines"]]  # audio untouched
    sb.shots[i].audio_lead = -0.3
    lc = build_timeline(ep.script, sb, _tts(ep.script), 30)
    assert a["f0"] - lc["shots"][i]["f0"] == 9                                # L-cut side: picture first


def test_hush_before_inserts_silence():
    from kepu.episode import Episode
    from kepu.timeline import build_timeline
    ep = Episode(EP)
    sc = ep.script.model_copy(deep=True)
    for ch in sc.chapters:
        for l in ch.lines:
            l.hush_before = 0.0
    base = build_timeline(sc, ep.storyboard, _tts(sc), 30)
    target = sc.chapters[-1].lines[-1]
    target.hush_before = 0.7
    tl = build_timeline(sc, ep.storyboard, _tts(sc), 30)
    lb = next(l for l in base["lines"] if l["id"] == target.id)
    lh = next(l for l in tl["lines"] if l["id"] == target.id)
    assert lh["f0"] - lb["f0"] == 21 and tl["hush"] == [[round(lh["t0"] - 0.7, 6), lh["t0"]]]
    assert base["hush"] == []


# ----------------------------------------------------------------------------- 6.2 mix dynamics
def test_hush_and_breath_in_ducking():
    from kepu.audio import BREATH_SWELL_DB, HUSH_DB, SR, duck_adaptive
    import kepu.audio as A
    assert not hasattr(A, "MIX_LEVELER_DB") and 2.5 <= BREATH_SWELL_DB <= 3.5
    n = 12 * SR
    rng = np.random.default_rng(1)
    voice = np.zeros(n, np.float32)
    lines = [dict(t0=1.0, t1=3.0), dict(t0=6.0, t1=8.0), dict(t0=10.0, t1=11.5)]
    for l in lines:
        voice[int(l["t0"] * SR):int(l["t1"] * SR)] = rng.normal(0, 0.1, int((l["t1"] - l["t0"]) * SR))
    music = rng.normal(0, 0.05, (n, 2)).astype(np.float32)
    g, G, _ = duck_adaptive(voice, music, lines, [[3.2, 5.0]], hush=[[8.8, 10.0]])
    db = 20 * np.log10(g) - G
    assert db[int(9.6 * SR)] < HUSH_DB + 4                                     # deep in the hush
    assert abs(db[int(4.6 * SR)] - BREATH_SWELL_DB) < 0.6                      # the breath swells
    assert db[int(11.4 * SR)] > -16                                           # music is back under the next line


def test_music_phrasing_and_chapter_cache(tmp_path):
    from kepu.music.arrange import BEAT, RING_S, arrange, render
    from kepu.music.sampler import SampleError
    tl = dict(chapters=[dict(id="c0", role="hook", t0=0.3, t1=6.0, breath=[6.0, 6.6]),
                        dict(id="c1", role="turn", t0=6.6, t1=12.0, breath=[12.0, 12.6])], hush=[[9.0, 9.7]])
    ev = arrange(tl, {"c0": "suspense", "c1": "curious"}, 13.0)
    assert {e["ch"] for e in ev} == {0, 1}
    c0 = [e for e in ev if e["ch"] == 0]
    pulses = [e for e in c0 if e["inst"] == "bass_pizz"]
    assert max(e["t"] for e in pulses) < 6.6 - BEAT + 1e-6                     # rhythm stops a beat before the end
    assert max(e["t"] + e["dur"] for e in c0) >= 6.6 + RING_S - 0.01         # the final chord rings into chapter 2
    assert any(e["ch"] == 1 and abs(e["t"] - 6.6) < 1e-6 and e["inst"] == "harp" for e in ev)   # turn accent
    assert any(abs(e["t"] - 9.7) < 1e-6 for e in ev)                         # the hushed line lands on a chord
    try:
        bus, rep = render(ev, 13.0, cache_dir=tmp_path)
    except SampleError:
        pytest.skip("sample library not installed")
    assert rep["chapter_cache"] == dict(hit=0, miss=2) and bus.shape[1] == 2
    bus2, rep2 = render(ev, 13.0, cache_dir=tmp_path)
    assert rep2["chapter_cache"] == dict(hit=2, miss=0) and np.allclose(bus, bus2)
    ev3 = arrange(tl, {"c0": "suspense", "c1": "clear"}, 13.0)               # only chapter 2 changes
    _, rep3 = render(ev3, 13.0, cache_dir=tmp_path)
    assert rep3["chapter_cache"] == dict(hit=1, miss=1)


def test_lra_gate_band():
    from kepu.qa import LRA_RANGE, MASTER_CHECKS
    assert LRA_RANGE == (2.5, 6.5) and "lra_in_2.5_to_6.5" in MASTER_CHECKS and "lra_le_3" not in MASTER_CHECKS


# ----------------------------------------------------------------------------- 6.1 luma consistency, contrast, scrim
def test_luma_consistency(monkeypatch):
    import kepu.qa as Q
    shots = [types.SimpleNamespace(id=i, type=t) for i, t in (("a", "POV_CLOSE"), ("b", "TITLE_CARD"), ("c", "BLACKOUT"),
                                                              ("d", "DATA_PROP"), ("e", "END_CARD"))]
    ep = types.SimpleNamespace(storyboard=types.SimpleNamespace(shots=shots))
    qt = dict(per_shot_luma_min_max=[16, 75], max_adjacent_luma_jump=22)
    monkeypatch.setattr(Q, "shot_luma", lambda *a: dict(a=20.0, b=30.0, c=0.5, d=35.0, e=36.0))
    assert not Q.luma_consistency(ep, {}, None, qt, [])["problems"]          # the BLACKOUT shot is exempt
    monkeypatch.setattr(Q, "shot_luma", lambda *a: dict(a=20.0, b=12.0, c=None, d=45.0, e=5.3))
    probs = Q.luma_consistency(ep, {}, None, qt, [])["problems"]
    assert {(p["shot"], p["issue"]) for p in probs} == {("b", "L* outside band"), ("e", "L* outside band"),
                                                         ("e", "luma cliff")}


def _subtitle_png(tmp_path):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (400, 60), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle([40, 15, 360, 45], fill=(244, 241, 234, 255))
    p = tmp_path / "sub.png"
    im.save(p)
    return str(p)


def test_subtitle_background_and_scrim(tmp_path):
    import cv2
    from kepu.compose import add_scrims, hex_luminance, subtitle_background
    from kepu.modeling_style import resolve
    png = _subtitle_png(tmp_path)
    box = [760, 950, 400, 60]
    bright = np.full((1080, 1920, 3), 230, np.uint8)
    dark = np.full((1080, 1920, 3), 25, np.uint8)
    lt = hex_luminance("#f4f1ea")
    assert (lt + 0.05) / (subtitle_background(bright, box, png) + 0.05) < 1.5
    assert (lt + 0.05) / (subtitle_background(dark, box, png) + 0.05) > 10
    for name, img in (("bright", bright), ("dark", dark)):
        d = tmp_path / name
        d.mkdir()
        for f in range(1, 31):
            cv2.imwrite(str(d / f"f_{f:05d}.jpg"), img)
    tl = dict(fps=30, shots=[dict(id="s1", t0=0.0, t1=1.0, frames=30), dict(id="s2", t0=1.0, t1=2.0, frames=30)])
    sub = lambda t0, t1: dict(tpl="subtitle", t0=t0, t1=t1, s0=(0, t0), s1=(0, t1), box=box, png=png, fin=0.1, fout=0.1,
                              png_hash="x", x=760, y=950, shot=None, anchor=None)
    specs = [sub(0.05, 0.95), sub(1.05, 1.95)]

    class OV:
        def screen(self, tpl, data):
            return dict(png=png, x=0, y=900, w=1920, h=150)
    out, lay = add_scrims(specs, tl, dict(s1=str(tmp_path / "bright"), s2=str(tmp_path / "dark")), resolve(), OV())
    scr = [s for s in out if s["tpl"] == "scrim"]
    assert len(scr) == 1 and scr[0]["t0"] == 0.05 and scr[0]["data"]["a"] >= 0.5          # only the bright shot
    assert scr[0]["t1"] == 0.95                                       # groups never cross a cut: the dark shot stays clear
    assert out.index(scr[0]) == out.index(specs[0]) - 1                                     # drawn under its subtitle
    assert lay[0]["tpl"] == "scrim"


def test_scrim_is_exempt_from_layout_checks():
    from kepu.qa import KEEPOUT_EXEMPT, overlay_collisions, safe_area
    lay = [dict(tpl="scrim", t0=0, t1=2, box=[0, 900, 1920, 150]), dict(tpl="credit", t0=0, t1=2, box=[1500, 1020, 400, 30])]
    assert not overlay_collisions(lay) and not safe_area(lay) and "scrim" in KEEPOUT_EXEMPT


# ----------------------------------------------------------------------------- 6.1 rights ledger + literature page
def _ledger(tmp_path, lines):
    (tmp_path / "SOURCES.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")


def test_sources_credits_and_check(tmp_path):
    from kepu import sources
    VS = "https://github.com/sgossner/VSCO-2-CE"
    _ledger(tmp_path, [
        dict(id="lit", type="literature", title="Paper", year=2018, url="https://doi.org/x", license="CC-BY-4.0", credit_line="文献"),
        dict(id="v", type="voice", title="Edge-TTS", license="service terms", credit_line="旁白：合成语音"),
        dict(id="m1", type="music", title="VSCO 2 CE", url=VS + "/", license="CC0-1.0", credit_line="采样：VSCO 2 CE（CC0）"),
        dict(id="m2", type="music", title="Other lib", url="https://example.org/lib", license="CC0-1.0", credit_line="采样：Other"),
        dict(id="s", type="sfx", title="synth", license="n/a", credit_line="音效：程序合成"),
    ])
    led = sources.load(tmp_path)
    used = [dict(instrument="harp", source="VSCO 2 Community Edition (Versilian Studios)", license="CC0-1.0", url=VS)]
    assert sources.endcard_credits(led, used) == "旁白：合成语音 · 采样：VSCO 2 CE（CC0） · 音效：程序合成"   # unused lib dropped
    rep = dict(music=dict(instruments=used + [dict(instrument="pluck", source="Karplus-Strong (kepu)", license="n/a")]))
    assert sources.check(led, rep, ["lit"]) == []
    rep["music"]["instruments"].append(dict(instrument="x", source="Mystery", license="CC0-1.0", url="https://mystery"))
    probs = sources.check(led, rep, ["nope"])
    assert any("Mystery" in p for p in probs) and any("nope" in p for p in probs)
    assert sources.check(None, rep, []) == ["SOURCES.jsonl missing"]


def test_real_literature_page_has_no_placeholders():
    from kepu.overlays import x_doc_page
    d = dict(journal="J. Phys. Chem. Lett. · 2018", title="Molecular Insight", author="B. Weber et al.",
             meta="9 (11), 2838-2842 · doi:10.1021/x", abstract="First sentence. The key finding is here.",
             highlight="The key finding is here.", license="CC BY 4.0", source_id="lit")
    html = x_doc_page(d, 1240, 1754)
    assert "rgba(40,34,26,.5)" not in html and "display:inline-block;width" not in html    # no grey bars
    assert "Molecular Insight" in html and "ABSTRACT" in html and "rgba(255,214,64" in html and "CC BY 4.0" in html
    empty = x_doc_page(dict(title="T"), 1240, 1754)
    assert "ABSTRACT" not in empty


def test_doc_page_text_is_writer_copy():
    from kepu.episode import Episode
    ep = Episode(EP)
    s07 = next(s for s in ep.storyboard.shots if s.id == "s07")
    img = next(p for p in s07.props if p.name == "paper").params["image"]
    assert img["copy"] == "s07.doc_page" and img["data"]["title"] == ep.onscreen.items["s07.doc_page"]["title"]
