"""agy script-writer sub-agent: fixed model/flags, UTF-8 task file, lint/fix loop, no fallback to Claude.
A fake `agy` (a tiny Python script) stands in for the real CLI; nothing here calls the network."""
import json
import re
import shutil
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import agy_scriptwriter as W  # noqa: E402

EP = Path(__file__).resolve().parents[1] / "episodes" / "ice-slippery"

GOOD = textwrap.dedent("""\
    max_line_chars: 22
    chapters:
      - id: c00
        role: hook
        breath_after: 0.6
        lines:
          - {id: l01, text: 你一脚踩上结冰的路面 还没站稳就滑了出去}
          - {id: l02, text: 冰面上明明没有水 为什么会这么滑}
          - {id: l03, text: 人站在冰上 熔点只降 0.003 ℃, say: 人站在冰上 熔点只降千分之三度, fact_refs: [f002]}
    """)
BAD = GOOD.replace("结冰的路面 还没站稳", "结冰的路面，还没站稳")

FAKE = textwrap.dedent(r'''
    import json, os, re, sys
    from pathlib import Path
    args = sys.argv[1:]
    prompt = args[args.index("-p") + 1]
    task = Path(re.search(r"读取(?:并执行)? (.+?agy_script_task\.md)", prompt).group(1))
    state = Path(os.environ["FAKE_AGY_STATE"])
    st = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {"calls": 0, "argv": []}
    st["calls"] += 1
    st["argv"].append(args)
    state.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    mode = os.environ["FAKE_AGY_MODE"]
    target = Path(re.search(r"- script: (.+)", task.read_text(encoding="utf-8")).group(1).strip())
    if mode == "fail":
        target.write_text("garbage: [", encoding="utf-8")
        sys.exit(1)
    if mode == "noop":
        sys.exit(0)
    bad = mode == "always_bad" or (mode == "bad_then_good" and st["calls"] == 1)
    target.write_text(os.environ["FAKE_BAD" if bad else "FAKE_GOOD"], encoding="utf-8")
    print("变更摘要：已写入目标文件")
''')


@pytest.fixture
def ep(tmp_path, monkeypatch):
    d = tmp_path / "ep"
    d.mkdir()
    for n in ("00_brief.yaml", "00_approvals.yaml", "01_facts.yaml", "02_script.yaml"):
        shutil.copy(EP / n, d / n)
    ap = d / "00_approvals.yaml"
    ap.write_text(re.sub(r"^(G2:\s*\{\s*status:\s*)\w+", r"\1approved", ap.read_text(encoding="utf-8"), flags=re.M),
                  encoding="utf-8")
    fake = tmp_path / "fake_agy.py"
    fake.write_text(FAKE, encoding="utf-8")
    state = tmp_path / "state.json"
    monkeypatch.setenv("FAKE_AGY_STATE", str(state))
    monkeypatch.setenv("FAKE_GOOD", GOOD)
    monkeypatch.setenv("FAKE_BAD", BAD)
    return SimpleNamespace(dir=d, fake_cmd=[sys.executable, str(fake)], state=state)


def calls(ep):
    return json.loads(ep.state.read_text(encoding="utf-8"))["calls"] if ep.state.exists() else 0


def test_command_is_fixed_to_carbon_high():
    cmd = W.build_command(Path("task.md"), Path("ws"))
    assert cmd[0].lower().endswith("agy.exe")
    for flag, val in (("--model", "gemini-4-carbon-high"), ("--effort", "high"), ("--mode", "accept-edits"),
                      ("--add-dir", "ws"), ("--print-timeout", "15m")):
        assert cmd[cmd.index(flag) + 1] == val
    assert "--dangerously-skip-permissions" in cmd and "-p" in cmd
    assert not any("claude" in c.lower() for c in cmd)
    assert "--sandbox" in W.build_command(Path("t.md"), Path("ws"), sandbox=True)


def test_writer_model_policy():
    W.assert_writer_model("gemini-4-carbon-high")
    for bad in ("claude-opus-5-5-high", "gemini-4-carbon-medium", "gemini-4-neon-high"):
        with pytest.raises(W.PolicyError):
            W.assert_writer_model(bad)


def test_task_file_is_utf8_and_carries_the_rules(ep):
    md = ep.dir / ".cache" / "agy_script_task.md"
    md.parent.mkdir(parents=True)
    md.write_text(W.build_task(ep.dir, ["script"], "开场改成第一人称"), encoding="utf-8")
    txt = md.read_bytes().decode("utf-8")
    for must in ("，。；：！", "22", "fact_refs", "say", "6 步", "具象", "gemini-4-carbon-high",
                 str(ep.dir / "02_script.yaml"), "开场改成第一人称", "status: draft"):
        assert must in txt, must


def test_lint_fix_loop_repairs_on_the_second_call(ep, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_MODE", "bad_then_good")
    rc = W.main([str(ep.dir), "--targets", "script"], agy_cmd=ep.fake_cmd)
    assert rc == W.EXIT["ok"] and calls(ep) == 2
    task = (ep.dir / ".cache" / "agy_script_task.md").read_text(encoding="utf-8")
    assert "待修复清单（第 1 轮）" in task and "违禁标点" in task
    argv = json.loads(ep.state.read_text(encoding="utf-8"))["argv"]
    assert all(a[a.index("--model") + 1] == "gemini-4-carbon-high" for a in argv)
    assert "末尾的「待修复清单（第 1 轮）」" in argv[1][argv[1].index("-p") + 1]
    assert (ep.dir / "02_script.yaml").read_text(encoding="utf-8") == GOOD
    assert (ep.dir / "qa" / "writer_changes.md").exists() and (ep.dir / "qa" / "writer_agy.log").exists()
    assert re.search(r"^G2:\s*\{\s*status:\s*pending", (ep.dir / "00_approvals.yaml").read_text(encoding="utf-8"), re.M)
    prov = json.loads((ep.dir / ".cache" / "writer_provenance.json").read_text(encoding="utf-8"))
    assert prov["02_script.yaml"]["model"] == "gemini-4-carbon-high"
    assert W.provenance_drift(ep.dir) == []


def test_gives_up_after_two_fix_rounds(ep, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_MODE", "always_bad")
    assert W.main([str(ep.dir), "--targets", "script"], agy_cmd=ep.fake_cmd) == W.EXIT["lint"]
    assert calls(ep) == 1 + W.MAX_FIX_ROUNDS


def test_agy_failure_restores_files_and_never_falls_back(ep, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_MODE", "fail")
    orig = (ep.dir / "02_script.yaml").read_text(encoding="utf-8")
    assert W.main([str(ep.dir), "--targets", "script"], agy_cmd=ep.fake_cmd) == W.EXIT["agy"]
    assert (ep.dir / "02_script.yaml").read_text(encoding="utf-8") == orig
    assert calls(ep) == 1


def test_noop_is_reported(ep, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_MODE", "noop")
    assert W.main([str(ep.dir), "--targets", "script"], agy_cmd=ep.fake_cmd) == W.EXIT["nothing"]


def test_writer_claude_only_on_explicit_request(ep, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_MODE", "bad_then_good")
    assert W.main([str(ep.dir), "--writer", "claude"], agy_cmd=ep.fake_cmd) == W.EXIT["ok"]
    assert calls(ep) == 0
    assert "explicit user opt-in" in (ep.dir / "qa" / "writer_agy.log").read_text(encoding="utf-8")


def test_lint_reports_line_numbers(ep):
    (ep.dir / "02_script.yaml").write_text(BAD.replace("为什么会这么滑", "为什么会这么滑而且滑得让人完全站不住脚跟"), encoding="utf-8")
    issues, _ = W.writer_lint(ep.dir, ["script"])
    errs = [i for i in issues if i["level"] == "error"]
    assert any("违禁标点" in i["msg"] and i["line"] == 7 for i in errs)
    assert any("超过" in i["msg"] and i["line"] == 8 for i in errs)


def test_coverage_uses_the_real_timeline_when_the_storyboard_matches():
    from kepu.schemas import Script
    import yaml
    raw = yaml.safe_load((EP / "02_script.yaml").read_text(encoding="utf-8"))
    cov = W.estimate_coverage(EP, raw, Script(**raw))
    assert cov["method"] == "timeline" and 0 < cov["coverage"] < 1
