"""V2 Phase A tests (UPGRADE_V2_SPEC.md module 1): Line.say/rate/pitch/hush_before kept, on-screen copy file,
readcheck exemptions + narrative coverage, writer provenance, draft/polish CLI, portable paths, ASR forced
choice. No network, no Blender, no Whisper model (a fake transcriber stands in)."""
import json
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

from kepu import paths, provenance, readcheck
from kepu.episode import Episode, lint_script
from kepu.schemas import Line, OnscreenCopy, OverlayCue, Script

ROOT = Path(__file__).resolve().parents[1]
EP = ROOT / "episodes" / "ice-slippery"
sys.path.insert(0, str(ROOT / "tools"))
import agy_scriptwriter as W  # noqa: E402


def _copy_ep(tmp_path) -> Path:
    d = tmp_path / "ep"
    d.mkdir()
    for n in ("00_brief.yaml", "01_facts.yaml", "02_script.yaml", "02b_onscreen.yaml", "05_storyboard.yaml"):
        shutil.copy2(EP / n, d / n)
    return d


# ----------------------------------------------------------------------------- 1.1 Line fields
def test_line_say_rate_pitch_hush_are_kept():
    ln = Line(id="l1", text="熔点仅降 0.003 ℃", say="熔点仅降千分之三度", rate="-12%", pitch="-2Hz", hush_before=0.8)
    assert ln.say == "熔点仅降千分之三度" and ln.spoken() == "熔点仅降千分之三度"
    assert (ln.rate, ln.pitch, ln.hush_before) == ("-12%", "-2Hz", 0.8)
    s = Script(chapters=[dict(id="c0", lines=[dict(id="l1", text="一 二", say="一和二")])])
    assert s.all_lines()[0].say == "一和二"                 # before V2 pydantic silently dropped `say`


def test_line_unknown_field_is_an_error():
    with pytest.raises(Exception):
        Line(id="l1", text="冰", sya="typo")                  # a misspelt field no longer vanishes silently


def test_tts_reads_say_and_applies_line_rate(tmp_path, monkeypatch):
    import kepu.tts as T
    from kepu.cache import Ledger
    from kepu.schemas import Voice
    seen = []

    async def fake_edge(text, v):
        seen.append((text, v.rate, v.pitch))
        return b"", []
    monkeypatch.setattr(T, "_edge", fake_edge)
    monkeypatch.setattr(T, "_decode", lambda mp3: np.zeros(4800, np.float32) + 0.1)
    lines = [Line(id="a", text="降 0.003 ℃", say="降千分之三度", rate="-12%"), Line(id="b", text="冰面")]
    T.synth_lines(lines, Voice(rate="-8%"), tmp_path, Ledger(), overrides={"b": dict(pitch="+3Hz")})
    assert seen == [("降千分之三度", "-12%", "+0Hz"), ("冰面", "-8%", "+3Hz")]


# ----------------------------------------------------------------------------- on-screen copy (writer-owned)
def test_onscreen_copy_merges_into_overlays():
    ep = Episode(EP)
    s04 = next(s for s in ep.storyboard.shots if s.id == "s04")
    ro = next(o for o in s04.overlays if o.tpl == "readout")
    assert ro.copy_ == "s04.readout" and ro.data["label"] and ro.data["x"] == 130   # copy + layout
    assert not ep.copy_errors


def test_onscreen_schema_rejects_layout_fields():
    with pytest.raises(Exception):
        OnscreenCopy(items={"s01.title": {"text": "冰", "x": 100}})


def test_onscreen_missing_key_and_dropped_item(tmp_path):
    d = _copy_ep(tmp_path)
    oc = yaml.safe_load((d / "02b_onscreen.yaml").read_text(encoding="utf-8"))
    oc["items"]["s07.keycard"] = {}                          # writer drops the overlay
    del oc["items"]["s03.stamp"]                             # broken reference
    (d / "02b_onscreen.yaml").write_text(yaml.safe_dump(oc, allow_unicode=True), encoding="utf-8")
    ep = Episode(d)
    s07 = next(s for s in ep.storyboard.shots if s.id == "s07")
    assert all(o.tpl != "keycard" for o in s07.overlays) and "s07.keycard" in ep.dropped_overlays
    issues = lint_script(ep)
    assert any(i["level"] == "error" and "s03.stamp" in i["msg"] for i in issues)
    assert not any("s07.keycard" in i["msg"] and i["level"] == "warn" for i in issues)


def test_storyboard_text_without_copy_key_is_flagged(tmp_path):
    d = _copy_ep(tmp_path)
    sb = (d / "05_storyboard.yaml").read_text(encoding="utf-8")
    sb = sb.replace("{tpl: stamp, copy: s03.stamp,", "{tpl: stamp,").replace("data: {x: 1240, y: 220}", "data: {text: 流传说法, x: 1240, y: 220}")
    (d / "05_storyboard.yaml").write_text(sb, encoding="utf-8")
    issues = lint_script(Episode(d))
    assert any(i["level"] == "warn" and "on-screen text inside the storyboard" in i["msg"] for i in issues)


# ----------------------------------------------------------------------------- 1.2 readcheck exemptions
def _spec(tpl, data, t0=1.0, t1=2.0, box=(100, 100, 300, 60), **kw):
    return dict(tpl=tpl, data=data, t0=t0, t1=t1, fin=0.3, fout=0.3, box=list(box), shot="s1", **kw)


def test_credit_logo_are_crop_only():
    rows = readcheck.check([_spec("credit", {"text": "很长很长很长很长很长的出处说明文字很长很长"}, 1.0, 1.4),
                            _spec("logo", {"name": "小知识工坊"}, 0.0, 0.5),
                            _spec("credit", {"text": "出界"}, 1.0, 9.0, box=(1800, 1000, 300, 30))], 30, 600)
    assert [r["status"] for r in rows] == ["ok", "ok", "bad"]


def test_endcard_small_print_and_title_kicker_exempt():
    long_refs = ["参考：" + "某某 " * 40]
    rows = readcheck.check([_spec("endcard", {"brand": "小知识工坊", "title": "冰", "refs": long_refs, "credits": "旁白" * 30}, 0.0, 3.4),
                            _spec("title", {"text": "冰 为什么这么滑？", "kicker": "生活里的物理 · 第 1 期 系列名很长很长"}, 0.0, 1.9)],
                           30, 300, narration=[(0.2, 1.6, "冰 为什么这么滑？")])
    assert [r["status"] for r in rows] == ["ok", "ok"]
    rows = readcheck.check([_spec("title", {"text": "冰 为什么这么滑？"}, 0.0, 1.9)], 30, 300, narration=[])
    assert rows[0]["status"] == "bad"                      # not spoken -> must be readable on its own


def test_narrative_coverage_excludes_breaths_and_counts_title():
    from types import SimpleNamespace
    from kepu.qa import narrative_coverage
    ep = SimpleNamespace(storyboard=SimpleNamespace(shots=[SimpleNamespace(type="TITLE_CARD", lines=["t"])]))
    tl = dict(lines=[dict(id="a", t0=1.0, t1=3.0, f0=30, f1=90), dict(id="t", t0=3.0, t1=4.0, f0=90, f1=120),
                     dict(id="b", t0=6.0, t1=9.0, f0=180, f1=270)],
              chapters=[dict(breath=[4.0, 6.0])])
    present = np.zeros(110, bool)
    present[10:30] = True      # a: 1.0-3.0 s
    present[60:90] = True      # b: 6.0-9.0 s
    c = narrative_coverage(present, 10, tl, ep, end_t0=10.0)
    assert c["measured"] == pytest.approx((20 + 10 + 30) / 70, abs=0.02)   # 9-10 s uncovered, 4-6 s excluded


def test_target_duration_from_brief_or_estimate():
    from types import SimpleNamespace
    from kepu.qa import target_duration
    ep = Episode(EP)
    lo, hi, src = target_duration(ep)
    assert src.startswith("script estimate") and lo < 53.3 < hi
    ep2 = SimpleNamespace(brief=SimpleNamespace(target_duration=[300, 900]), script=ep.script)
    assert target_duration(ep2)[:2] == (300.0, 900.0)       # long films are allowed (no 30-75 s cap)


# ----------------------------------------------------------------------------- provenance
def test_provenance_fingerprint_ignores_timing_and_migration(tmp_path):
    d = _copy_ep(tmp_path)
    (d / ".cache").mkdir()
    rec = {n: dict(copy_fingerprint=provenance.fingerprint(d / n), writer="agy") for n in ("01_facts.yaml", "02_script.yaml")}
    (d / ".cache" / "writer_provenance.json").write_text(json.dumps(rec), encoding="utf-8")
    sp = d / "02_script.yaml"
    sp.write_text(sp.read_text(encoding="utf-8").replace("{id: l17, text: 下次脚下一滑}", "{id: l17, text: 下次脚下一滑, pause_after: group}"), encoding="utf-8")
    fp = d / "01_facts.yaml"   # legacy spelling of the same facts (kind used as basis) keeps the fingerprint
    facts = yaml.safe_load(fp.read_text(encoding="utf-8"))
    for f in facts["facts"]:
        if f.get("basis") == "literature" and f.get("kind") == "fact":
            f["kind"] = f.pop("basis")
    fp.write_text(yaml.safe_dump(facts, allow_unicode=True), encoding="utf-8")
    rep = provenance.check(d)
    assert rep["01_facts.yaml"]["status"] == "signed" and rep["02_script.yaml"]["status"] == "signed"
    assert rep["02b_onscreen.yaml"]["status"] == "unsigned"
    sp.write_text(sp.read_text(encoding="utf-8").replace("下次脚下一滑", "下回脚下一滑"), encoding="utf-8")
    assert provenance.check(d)["02_script.yaml"]["status"] == "drift"


def test_build_records_provenance_warning(tmp_path, capsys):
    from kepu.cli import provenance_report
    d = _copy_ep(tmp_path)
    out = provenance_report(Episode(d), allow_manual=False)
    assert "02_script.yaml: unsigned" in out["problems"] and not out["acknowledged"]
    assert "WARNING" in capsys.readouterr().out
    assert provenance_report(Episode(d), allow_manual=True)["acknowledged"]
    assert json.loads((d / "qa" / "provenance.json").read_text(encoding="utf-8"))["acknowledged"]


# ----------------------------------------------------------------------------- draft / polish CLI
def test_polish_requires_feedback_and_sandbox_is_default(monkeypatch):
    from kepu import cli
    with pytest.raises(SystemExit):
        cli.main(["polish", str(EP)])
    got = {}
    monkeypatch.setattr(cli, "run_writer", lambda a: got.update(vars(a)) or 0)
    with pytest.raises(SystemExit) as e:
        cli.main(["polish", str(EP), "--feedback", "开场改短"])
    assert e.value.code == 0 and got["targets"] == "script,onscreen" and not got["no_sandbox"]
    assert "--sandbox" in W.build_command(Path("t.md"), Path("ws"), sandbox=True)


def test_onscreen_lint_budgets_keys_and_markers(tmp_path):
    d = _copy_ep(tmp_path)
    (d / "qa").mkdir()
    (d / "qa" / "readcheck.json").write_text(json.dumps([
        dict(copy="s08.keycard", tpl="keycard", visible_s=4.17, status="bad"),
        dict(copy="s04.readout", tpl="readout", visible_s=4.33, status="ok")]), encoding="utf-8")
    before = (d / "02b_onscreen.yaml").read_text(encoding="utf-8")
    oc = yaml.safe_load(before)
    oc["items"]["s99.new"] = {"text": "新"}
    del oc["items"]["s03.stamp"]
    oc["items"]["s04.readout"]["note"] = "70 kg · 单脚"            # estimate marker removed
    oc["items"]["s08.keycard"]["hl"] = ["不存在"]
    oc["items"]["s08.keycard"]["src"] = "厚度以纳米计 随温度变化 · Slater & Michaelides 2019"
    msgs = [i["msg"] for i in W.onscreen_lint(d, yaml.safe_dump(oc, allow_unicode=True), before, Episode(d).script)]
    assert any("新增了 key s99.new" in m for m in msgs) and any("删除了 key s03.stamp" in m for m in msgs)
    assert any("估算" in m and "s04.readout" in m for m in msgs)
    assert any("s08.keycard" in m and "秒读完" in m for m in msgs)   # src line too long for 4.17 s
    assert any("高亮词" in m for m in msgs)


# ----------------------------------------------------------------------------- 1.3 portable paths
def test_tool_paths_env_and_local_config(tmp_path, monkeypatch):
    exe = tmp_path / "my-blender.exe"
    exe.write_text("")
    monkeypatch.setenv("KEPU_BLENDER", str(exe))
    assert paths.blender() == str(exe)
    monkeypatch.delenv("KEPU_BLENDER")
    cfg = tmp_path / "kepu.local.yaml"
    cfg.write_text(f"blender: '{exe}'\n", encoding="utf-8")
    monkeypatch.setattr(paths, "LOCAL_CFG", cfg)
    paths.local_config.cache_clear()
    try:
        assert paths.blender() == str(exe)
    finally:
        paths.local_config.cache_clear()


def test_bundled_fonts_first():
    for role in paths.BUNDLED:
        f = paths.font_file(role)
        assert f.parent == paths.FONTS_DIR and f.exists()
    assert (paths.FONTS_DIR / "OFL.txt").exists()
    from kepu.overlays import FONT_FACES, css_root
    assert "--f-strong:'Kepu Sans SC'" in css_root() and "kepu.fonts" in FONT_FACES


def test_no_machine_paths_in_code():
    import re
    bad = []
    for p in list((ROOT / "kepu").rglob("*.py")) + [ROOT / "tools" / "agy_scriptwriter.py"]:
        if p.name == "paths.py":
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"[A-Za-z]:[\\/](Windows|Users|blender)|\\Lenovo\\", line, re.I):
                bad.append(f"{p.name}:{i}")
    assert not bad, bad


# ----------------------------------------------------------------------------- ASR forced choice
class FakeTr:
    def __init__(self, heard, lp):
        self.heard, self.lp = heard, lp

    def load(self, wav):
        return np.zeros(16000, np.float32), 1.0

    def transcribe(self, audio, end):
        return self.heard

    def logp(self, audio, text):
        return self.lp[text]


def test_asr_forced_choice_accepts_homophones_rejects_misreads():
    from kepu.asr_check import FORCED_MAX_DELTA, judge
    exp = "冰面最外层的水分子 少了邻居的牵绊"
    ok = judge(exp, "x.wav", FakeTr("冰面最外层的水分子,少了邻居的千瓣。", {"冰面最外层的水分子,少了邻居的千瓣。": -5.0, exp: -5.8}))
    assert ok["ok"] and ok["method"] == "forced_choice" and ok["forced_delta"] == pytest.approx(0.8)
    bad = judge(exp, "x.wav", FakeTr("冰面最外层的水分子,多了邻居的千瓣。", {"冰面最外层的水分子,多了邻居的千瓣。": -4.9, exp: -18.8}))
    assert not bad["ok"] and bad["forced_delta"] > FORCED_MAX_DELTA
    same = judge(exp, "x.wav", FakeTr("冰面最外层的水分子 少了邻居的牵绊", {}))
    assert same["ok"] and same["method"] == "text"


def test_asr_tail_hallucination_dropped():
    from types import SimpleNamespace
    from kepu.asr_check import Transcriber
    tr = Transcriber.__new__(Transcriber)
    segs = [SimpleNamespace(start=0.6, text="下次脚下一滑", no_speech_prob=0.1),
            SimpleNamespace(start=2.9, text="谢谢观看", no_speech_prob=0.8)]
    tr.model = SimpleNamespace(transcribe=lambda *a, **k: (iter(segs), None))
    assert tr.transcribe(np.zeros(10, np.float32), speech_end=2.2) == "下次脚下一滑"
