"""Antigravity (`agy`) script-writer sub-agent for kepu episodes.

POLICY (see WRITER_POLICY.md) — hard-coded here, not configurable:
  * Facts research (01_facts.yaml), the director's treatment (01.5_treatment.md), the Chinese narration
    (02_script.yaml: `text` subtitles + `say` readings) and EVERY copy revision are written by the local `agy` CLI
    on Gemini 4 Carbon, highest tier (--model gemini-4-carbon-high --effort high). Never by the Claude main
    controller, and never by an agy `claude-*` model.
  * If agy fails, this tool stops with an error. There is NO fallback to Claude writing, unless the user
    explicitly passes `--writer claude` (then the task file is prepared and nothing is called).
  * After agy writes and the files pass lint, gates G1 (facts) / G2 (script) are reset to `pending` and a change
    summary is written; the controller must show it to the user and wait for review.

Usage
  python tools/agy_scriptwriter.py episodes/<slug> [--targets facts,treatment,script]
         [--feedback "..." | --feedback-file notes.md] [--dry-run] [--no-sandbox] [--workspace DIR]
         targets: facts, treatment, script, onscreen (02b_onscreen.yaml: overlay text, with reading budgets)
  python tools/agy_scriptwriter.py episodes/<slug> --lint-only
  python tools/agy_scriptwriter.py episodes/<slug> --writer claude      # explicit user opt-in only

Exit codes: 0 ok · 2 lint still failing after the fix rounds · 3 agy failed (missing / non-zero / timeout)
            4 writer policy violation · 5 agy wrote nothing / a target file is missing
Files: <ep>/.cache/agy_script_task.md (task, UTF-8) · <ep>/qa/writer_agy.log (every call) ·
       <ep>/qa/writer_changes.md (change summary + diffs) · <ep>/.cache/writer_backup/<time>/ (pre-call copies) ·
       <ep>/.cache/writer_provenance.json (hash of what agy wrote)
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

# ----------------------------------------------------------------------------- policy (hard-coded)
def find_agy() -> Path:
    """KEPU_AGY env var > kepu.local.yaml `agy` > `agy` on PATH > the usual install locations (kepu/paths.py).
    Returns a path even if missing (the caller reports it; there is never a fallback to Claude writing)."""
    from kepu.paths import agy
    return agy()


AGY_EXE = find_agy()
MODEL = "gemini-4-carbon-high"          # Gemini 4 Carbon (High): the highest Carbon tier
EFFORT = "high"
MODE = "accept-edits"
TIMEOUT_MIN = int(os.environ.get("KEPU_AGY_TIMEOUT_MIN", "15"))   # research-heavy tasks (sources) need longer
PRINT_TIMEOUT = f"{TIMEOUT_MIN}m"
MAX_FIX_ROUNDS = 2
CALL_TIMEOUT_S = (TIMEOUT_MIN + 1) * 60
EXIT = dict(ok=0, lint=2, agy=3, policy=4, nothing=5)

TARGET_FILES = {"facts": "01_facts.yaml", "treatment": "01.5_treatment.md", "script": "02_script.yaml",
                "onscreen": "02b_onscreen.yaml", "sources": "SOURCES.jsonl"}
CONTEXT_FILES = ["00_brief.yaml", "01_facts.yaml", "01.5_treatment.md", "02_script.yaml", "02b_onscreen.yaml", "SOURCES.jsonl"]
OPEN_LICENSES = ("CC-BY", "CC BY", "CC0", "PUBLIC DOMAIN", "PD", "CC-BY-SA", "CC BY-SA")   # verbatim excerpts allowed
BANNED_PUNCT = "，。；：！"
COVERAGE_MIN = 0.85
TREATMENT_REQUIRED = {   # heading keyword -> what it is (the four the writer must always deliver)
    "候选叙事结构": "3 套候选叙事结构 + 最终选型理由",
    "开场": "6 步强勾留开场",
    "量级": "量级具象换算表（每个关键数字配生活类比）",
    "因果桥": "反常识因果桥（每个实验/反转一句话机制）",
}
TREATMENT_RECOMMENDED = {"逐镜": "逐镜构图理由", "节拍": "节拍表", "声效": "三层声效设计表"}


class PolicyError(RuntimeError):
    pass


def assert_writer_model(model: str):
    """The writer model is fixed; agy's claude-* models are forbidden for copy work."""
    if model != MODEL or model.lower().startswith("claude"):
        raise PolicyError(f"writer model must be {MODEL} (got {model}); claude-* models are not allowed for copy")


# ----------------------------------------------------------------------------- task file
def _read(p: Path) -> str | None:
    return p.read_text(encoding="utf-8") if p.exists() else None


def storyboard_notes(ep_dir: Path) -> str:
    """What the writer must know from the storyboard: holds that narration should cover, words the cuts sync to."""
    sb_p = ep_dir / "05_storyboard.yaml"
    if not sb_p.exists():
        return "（尚无分镜）"
    try:
        from kepu.schemas import Storyboard
        from kepu.episode import storyboard_time_exprs
        from kepu.timeexpr import parse
        sb = Storyboard(**yaml.safe_load(sb_p.read_text(encoding="utf-8")))
    except Exception as e:   # the storyboard is the controller's domain; never block the writer on it
        return f"（分镜暂时无法解析：{e}）"
    holds, anchors = [], {}
    for sh in sb.shots:
        if sh.min_dur and sh.lines:
            holds.append(f"- 镜头 {sh.id}（{', '.join(sh.lines)}）画面至少停留 {sh.min_dur:g} 秒")
        for _, e in storyboard_time_exprs(sh):
            try:
                kind, lid, sub = parse(e)
            except Exception:
                continue
            if kind == "word":
                anchors.setdefault(lid, set()).add(sub)
    out = ["画面停留（口播应尽量覆盖这些停留，否则字幕覆盖率不足）："] + (holds or ["- 无"])
    out.append("分镜卡点用词（改写时请尽量保留这些词；必须改动时在变更摘要里列出）：")
    out += [f"- {lid}: {'、'.join(sorted(v))}" for lid, v in sorted(anchors.items())] or ["- 无"]
    return "\n".join(out)


def onscreen_budgets(ep_dir: Path) -> dict[str, dict]:
    """{copy key: {tpl, visible_s, status}} from the last readcheck (qa/readcheck.json): how long each on-screen
    item is fully visible with the current timing. The writer must fit the text into that time."""
    p = ep_dir / "qa" / "readcheck.json"
    if not p.exists():
        return {}
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for r in rows:
        if r.get("copy") and r.get("tpl") not in ("credit", "logo"):
            out[r["copy"]] = dict(tpl=r["tpl"], visible_s=float(r["visible_s"]), status=r["status"])
    return out


def onscreen_section(ep_dir: Path) -> str:
    from kepu.readcheck import CJK_CPS, MIN_S, PAD
    b = onscreen_budgets(ep_dir)
    rows = []
    for k, v in sorted(b.items()):
        vis = v["visible_s"]
        cap = int((vis - PAD) * CJK_CPS) if vis >= MIN_S else 0
        hint = (f"每块最多约 {cap} 个汉字（其他字符按 1/3 个汉字计）" if cap > 0
                else "可见时长不足 1.8 秒，任何文字都读不完：请设为 {}（删除该叠层），要点可并入其他条目")
        rows.append(f"| {k} | {v['tpl']} | {vis:.2f} | {'通过' if v['status'] in ('ok', 'pass') else '读不完'} | {hint} |")
    table = "\n".join(["| key | 模板 | 可见秒数 | 当前 | 预算 |", "|---|---|---|---|---|"] + rows) if rows else "（暂无预算数据）"
    return f"""## 屏显文字（02b_onscreen.yaml）规则
1. 只改文字字段（{", ".join(("text", "kicker", "src", "label", "value", "note", "name", "role", "title", "sub", "brand", "refs", "credits", "hl"))}；文献页条目 `*.doc_page` 另有 journal、author、meta、abstract、highlight、source_id、license）；**保留全部 key，不得新增 key**（分镜按 key 引用这些条目，版式坐标在分镜里，不在本文件）。
2. 阅读时长：同一条目里每个字段各算一块，所需秒数 = 汉字数/{CJK_CPS:g} + 其他非空白字符数/15 + {PAD:g}（至少 {MIN_S:g} 秒），必须 ≤ 下表的可见秒数。读不完时**优先精简文字**；确实放不下时把该条设为 `{{}}`（该叠层随之删除），并在变更摘要里说明。credit（角标出处）与 logo 不计阅读时长，但仍需简短。
3. 数字、单位与出处必须与 01_facts.yaml 一致；依赖估算的读数必须保留“估算”或“≈”。`hl`（高亮词）必须是同条 `text` 的子串。
4. 屏显文字与口播互补，不要整句复述口播（标题卡除外）。
5. **文献页（`*.doc_page`，贴在 3D 桌面上的论文首页）必须是真实文献**：title / author / journal（期刊名 · 年月）/ meta（卷期页码 · DOI）逐字取自原文；`abstract` 逐字摘录原文摘要（可截取连续的一段，≤ 900 字符，保持原文语言，不翻译、不改写）；`highlight` 是 abstract 里与本镜口播最相关的一句（必须是 abstract 的子串）；`source_id` 指向 SOURCES.jsonl 的条目；`license` 写一行版权说明（如 “© 作者 2018 · CC BY 4.0 · 版面据原文重排”）。因为要逐字展示摘要，**只能选开放许可（CC BY / CC BY-SA / CC0 / 公有领域）的文献**；若口播所指的文献不是开放许可，改选能支持同一论断的开放获取文献，并同步修改本镜 credit 角标与片尾 refs。

### 阅读预算（由主控按当前时间轴计算）
{table}
"""


def sources_section(ep_dir: Path) -> str:
    music = []
    tlp = ep_dir / "04_timeline.json"
    if tlp.exists():
        try:
            from kepu.compose import music_textures
            from kepu.episode import Episode
            from kepu.sources import music_used
            music = music_used(json.loads(tlp.read_text(encoding="utf-8")), music_textures(Episode(ep_dir)))
        except Exception:
            music = []
    libs = sorted({(m["source"], m["license"], m["url"]) for m in music})
    lib_rows = chr(10).join(f"- {s}（{l}）{u}" for s, l, u in libs) or "（未能读取，按 library/instruments.yaml 的 VSCO 2 Community Edition 处理）"
    return f"""## 版权台账（SOURCES.jsonl）规则
每行一个 JSON 对象（UTF-8，不要写成数组，不要加注释）：
`{{"id": "src-xxx", "type": "literature|voice|music|sfx|visual|font|data", "title": "...", "author": "...", "year": 2018, "url": "https://...", "license": "CC-BY-4.0", "credit_line": "片尾署名的一句中文"}}`
1. 01_facts.yaml 引用的每篇文献各一条（type: literature），作者、年份、url 必须核实；license 如实填写（未开放就写 "All rights reserved"）。
2. 文献页（02b 的 `*.doc_page`）展示的那篇必须在这里，`id` 与其 `source_id` 一致，license 必须是开放许可。
3. 非文献条目各一条：配音（type: voice，本片为 Edge-TTS zh-CN-YunxiNeural 合成语音）、音效（type: sfx，程序合成）、示意画面（type: visual，Blender 程序化 3D 重建）、字体（type: font，Noto Sans SC / Noto Serif SC，SIL OFL 1.1），以及本片配乐实际用到的采样库（type: music，url 写库的地址）：
{lib_rows}
4. 片尾卡的 credits 一行由管线按 voice → music → sfx → visual → font 的顺序把 credit_line 拼起来（只拼本片用到的音乐库），所以 credit_line 要短（每条 ≤ 24 个字），不要再写进 02b 的 `s10.endcard.credits`（那一项保留原样即可，构建时会被台账生成的内容替换）。
"""


def build_task(ep_dir: Path, targets: list[str], feedback: str | None) -> str:
    ep_dir = ep_dir.resolve()
    max_chars = 22
    sp = ep_dir / "02_script.yaml"
    if sp.exists():
        try:
            max_chars = int((yaml.safe_load(sp.read_text(encoding="utf-8")) or {}).get("max_line_chars", 22))
        except Exception:
            pass
    tgt = "\n".join(f"- {t}: {ep_dir / TARGET_FILES[t]}" for t in targets)
    ctx = []
    for name in CONTEXT_FILES:
        txt = _read(ep_dir / name)
        lang = "markdown" if name.endswith(".md") else "yaml"
        ctx.append(f"### {name}\n" + (f"```{lang}\n{txt.rstrip()}\n```" if txt else "（不存在）"))
    fb = feedback.strip() if feedback and feedback.strip() else "（无。首次撰写或按规则全面核查改进。）"
    return f"""# kepu 文案任务单（agy 子代理 · {MODEL} · effort {EFFORT}）

你是中文科普纪录片的撰稿人兼事实核查员。本任务由 kepu 视频管线生成，请严格以 UTF-8 读写文件。
只修改下方「目标文件」，不要改动其他任何文件；完成后直接写入目标文件，最后只输出一段简短的变更摘要，不要寒暄。

## 目标文件
{tgt}

## 硬性规则（红线）
1. **事实先行**：联网检索权威来源（期刊论文、教科书、权威机构），01_facts.yaml 每条给出出处（作者、标题、期刊/机构、卷期、年份）和 url。
   不确定或推算的内容如实标注 `kind: estimate | inference`。严禁编造数据、引文和出处。所有新增或改动的条目一律 `status: draft`（等待人工 G1 审核），不得写 approved。
2. **6 步强勾留开场**：具体感官代入 → 反常识刺痛 → 悬念赌注（如“课本误区 + 百年争论”）→ 切入主线，逐拍写清。
3. **抽象数字具象化**：每个关键抽象数字配一个日常生活类比（如“25 mL ≈ 5 个小勺”）。
4. **反常识机制一句话讲透**：每个实验或反转都写清“为什么会这样”，严禁跳步。
5. **口播字幕格式**：`text` 是屏显字幕，禁用 `{BANNED_PUNCT}`（停顿用单个空格）；单行不超过 {max_chars} 字（按汉字、数字、字母计，空格和符号不计）；数字用阿拉伯数字。
6. **`text` 与 `say` 分离**：当 `text` 含阿拉伯数字、符号或英文时，给出 `say`（供 TTS 朗读的汉字读法），例如 `text: "熔点仅降 −0.003 ℃"` 对应 `say: "熔点仅降零下千分之三度"`。
7. **事实绑定**：每条含数字或事实论断的口播行必须有 `fact_refs`，且引用的 id 必须存在于 01_facts.yaml；依赖 estimate/inference 的行，屏幕上必须出现“≈”或“估算”。
8. **节奏与覆盖率**：预估字幕在屏覆盖率 ≥ {COVERAGE_MIN:.0%}。成片短于 120 秒时，章节呼吸 `breath_after` 取 0.55–0.80 秒；画面停留处要有口播覆盖（见下方分镜信息）。
9. **保持结构稳定**：保留已有口播行 id；新增行用新的唯一 id（接在现有最大编号之后），不要复用已删除的 id。删除或重排行时，在变更摘要中列出。

## 文件格式
01_facts.yaml：
```yaml
facts:
  - id: f001
    claim: 一句话事实
    source: 作者. "标题". 期刊/机构 卷(期):页 (年份)
    url: https://...
    basis: literature        # literature | calculation | history | common_knowledge
    kind: fact               # fact | calculation | estimate | inference
    note: 补充说明（可选）
    status: draft
```
01.5_treatment.md 必须包含以下章节（标题含这些关键词）：{"、".join(TREATMENT_REQUIRED.values())}；建议同时包含：{"、".join(TREATMENT_RECOMMENDED.values())}。

02_script.yaml：
```yaml
max_line_chars: {max_chars}
chapters:
  - id: c00
    role: hook               # hook | body | turn | ending
    breath_after: 0.6
    lines:
      - {{id: l01, text: 屏显字幕, say: 朗读读法（可选）, pause_after: line, fact_refs: [f001]}}
```

{onscreen_section(ep_dir) if "onscreen" in targets else ""}
{sources_section(ep_dir) if "sources" in targets else ""}
## 分镜信息（由主控提供，仅供参考，不要修改分镜文件）
{storyboard_notes(ep_dir)}

## 用户修改意见
{fb}

## 当前文件（上下文）
{chr(10).join(ctx)}
"""


def append_fix_list(task_md: Path, issues: list[dict], round_no: int):
    rows = "\n".join(f"- [{i['file']}{':' + str(i['line']) if i.get('line') else ''}] {i['msg']}" for i in issues)
    with task_md.open("a", encoding="utf-8") as f:
        f.write(f"\n\n## 待修复清单（第 {round_no} 轮）\n本轮只修复以下问题，并直接写回目标文件，其余内容保持不变：\n{rows}\n")


def build_command(task_md: Path, workspace: Path, fix_round: int = 0, sandbox: bool = False, agy_cmd=None) -> list[str]:
    assert_writer_model(MODEL)
    if fix_round:
        prompt = (f"请严格以 UTF-8 读取 {task_md} 末尾的「待修复清单（第 {fix_round} 轮）」，"
                  f"仅修复清单列出的问题并直接写回目标文件，不要改动其他内容，不要输出多余寒暄。")
    else:
        prompt = f"请严格以 UTF-8 读取并执行 {task_md} 中的全部联网核查与写作任务，完成后直接写入指定目标文件，不要输出多余寒暄。"
    exe = list(agy_cmd) if agy_cmd else [str(AGY_EXE)]
    cmd = exe + ["-p", prompt, "--model", MODEL, "--effort", EFFORT, "--mode", MODE, "--add-dir", str(workspace),
                 "--dangerously-skip-permissions", "--print-timeout", PRINT_TIMEOUT]
    if sandbox:
        cmd.append("--sandbox")
    return cmd


def run_agy(cmd: list[str], cwd: Path, log: Path) -> int:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, timeout=CALL_TIMEOUT_S)
        rc, out, err = r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    except FileNotFoundError as e:
        rc, out, err = 127, "", f"agy executable not found: {e}"
    except subprocess.TimeoutExpired as e:
        rc = 124
        out = (e.stdout or b"").decode("utf-8", "replace")
        err = (e.stderr or b"").decode("utf-8", "replace") + f"\n[timeout after {CALL_TIMEOUT_S}s]"
    secs = time.time() - t0
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(f"\n===== {_dt.datetime.now().isoformat(timespec='seconds')} =====\n")
        f.write("cmd: " + json.dumps(cmd, ensure_ascii=False) + "\n")
        f.write(f"cwd: {cwd}\nseconds: {secs:.1f}\nexit: {rc}\n--- stdout ---\n{out}\n--- stderr ---\n{err}\n")
    print(f"  agy exit {rc} in {secs:.0f}s (log: {log})")
    return rc


# ----------------------------------------------------------------------------- lint (copy rules only)
def _line_no(raw: str, needle: str) -> int | None:
    for i, l in enumerate(raw.splitlines(), 1):
        if needle in l:
            return i
    return None


def measured_cps(ep_dir: Path) -> float | None:
    from kepu.schemas import count_chars
    chars = dur = 0.0
    for p in (ep_dir / "03_tts").glob("*.json"):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
            chars += count_chars(m.get("text", ""))
            dur += float(m.get("dur", 0))
        except Exception:
            continue
    return chars / dur if dur > 1 else None


def estimate_coverage(ep_dir: Path, script_raw: dict, script) -> dict:
    """Estimated share of the narrated span (film start -> end card) that has a subtitle (title card counts).
    Uses the real timeline builder with durations estimated from text length when the storyboard still matches
    the script's line ids, else a script-only estimate."""
    from kepu.schemas import Storyboard, count_chars
    from kepu.timeline import LEAD_IN, PAUSE, build_timeline
    from kepu.compose import SUB_HOLD, subtitle_windows
    cps = measured_cps(ep_dir) or 5.1
    say = {l.get("id"): l.get("say") for ch in script_raw.get("chapters", []) for l in ch.get("lines", [])}
    lines = script.all_lines()
    durs = {l.id: max(0.4, count_chars(say.get(l.id) or l.text) / cps) for l in lines}
    sb = None
    sb_p = ep_dir / "05_storyboard.yaml"
    if sb_p.exists():
        try:
            sb = Storyboard(**yaml.safe_load(sb_p.read_text(encoding="utf-8")))
        except Exception:
            sb = None
    if sb and [lid for s in sb.shots for lid in s.lines] == [l.id for l in lines]:
        fake = {lid: dict(dur=d, words=[], wav="", key="") for lid, d in durs.items()}
        tl = build_timeline(script, sb, fake, 30)
        end = next((s["t0"] for sh, s in zip(sb.shots, tl["shots"]) if sh.type == "END_CARD"), tl["duration"])
        cov = sum(max(0.0, min(b, end) - max(a, 0.0)) for a, b in subtitle_windows(tl["lines"]))
        return dict(coverage=round(cov / end, 3), span_s=round(end, 1), method="timeline", cps=round(cps, 2))
    span = LEAD_IN
    cov = 0.0
    last = {ch.lines[-1].id: ch.breath_after for ch in script.chapters if ch.lines}
    for l in lines:
        gap = last.get(l.id, PAUSE.get(l.pause_after, PAUSE["line"]))
        span += durs[l.id] + gap
        cov += durs[l.id] + min(gap, SUB_HOLD)
    return dict(coverage=round(cov / span, 3), span_s=round(span, 1), method="script-only (storyboard out of sync)",
                cps=round(cps, 2))


def writer_lint(ep_dir: Path, targets: list[str], before: dict[str, str | None] | None = None) -> tuple[list[dict], dict]:
    """Copy-rule issues as [{level, file, line, msg}] + info (coverage). Storyboard issues are NOT the writer's job
    and are reported separately by `storyboard_sync`."""
    from kepu.episode import NUMBER_RE
    from kepu.schemas import Facts, Script, count_chars
    issues, info = [], {}
    raw = {t: _read(ep_dir / TARGET_FILES[t]) for t in TARGET_FILES}
    for t in targets:
        if raw[t] is None:
            issues.append(dict(level="error", file=TARGET_FILES[t], line=None, msg="目标文件不存在（agy 未写出）"))
    data = {}
    for t in ("facts", "script"):
        if raw[t] is None:
            continue
        try:
            data[t] = yaml.safe_load(raw[t]) or {}
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            issues.append(dict(level="error", file=TARGET_FILES[t], line=mark.line + 1 if mark else None,
                               msg=f"YAML 语法错误：{getattr(e, 'problem', e)}"))
    facts = script = None
    if "facts" in data:
        try:
            facts = Facts(**data["facts"])
        except Exception as e:
            issues.append(dict(level="error", file=TARGET_FILES["facts"], line=None, msg=f"事实表结构不符：{e}"))
    if "script" in data and "script" in targets:
        sd = data["script"]
        max_chars = int(sd.get("max_line_chars", 22))
        # check line by line (so every problem is reported, not just the first schema error)
        for ch in sd.get("chapters", []) or []:
            for l in ch.get("lines", []) or []:
                lid, text = str(l.get("id", "?")), str(l.get("text", ""))
                ln = _line_no(raw["script"], f"id: {lid}")
                bad = sorted({c for c in text if c in BANNED_PUNCT})
                if bad:
                    issues.append(dict(level="error", file=TARGET_FILES["script"], line=ln,
                                       msg=f"{lid} 字幕含违禁标点 {''.join(bad)}（改用单个空格）：{text}"))
                n = count_chars(text)
                if n > max_chars:
                    issues.append(dict(level="error", file=TARGET_FILES["script"], line=ln,
                                       msg=f"{lid} 字幕 {n} 字，超过 {max_chars} 字上限：{text}"))
                if re.search(r"\d|[−%℃‰]|[A-Za-z]", text) and not l.get("say"):
                    issues.append(dict(level="warn", file=TARGET_FILES["script"], line=ln,
                                       msg=f"{lid} 字幕含数字/符号/英文，建议给出 say 读法：{text}"))
    if "script" in data:
        try:
            script = Script(**data["script"])
        except Exception as e:
            if "script" in targets and not any(i["level"] == "error" for i in issues):
                issues.append(dict(level="error", file=TARGET_FILES["script"], line=None, msg=f"口播稿结构不符：{e}"))
    fact_ids = {f.id for f in facts.facts} if facts else None
    if fact_ids is None and (ep_dir / TARGET_FILES["facts"]).exists() and "facts" not in targets:
        try:
            fact_ids = {f.id for f in Facts(**yaml.safe_load(_read(ep_dir / TARGET_FILES["facts"]))).facts}
        except Exception:
            fact_ids = None
    if script is not None:
        for l in script.all_lines():
            ln = _line_no(raw["script"], f"id: {l.id}")
            if fact_ids is not None:
                for r in l.fact_refs:
                    if r not in fact_ids:
                        issues.append(dict(level="error", file=TARGET_FILES["script"], line=ln,
                                           msg=f"{l.id} 引用了不存在的事实 {r}"))
            is_claim = l.claim if l.claim is not None else bool(NUMBER_RE.search(l.text))
            if is_claim and not l.fact_refs and "script" in targets:
                issues.append(dict(level="error", file=TARGET_FILES["script"], line=ln,
                                   msg=f"{l.id} 含数字或论断但没有 fact_refs：{l.text}"))
        cov = estimate_coverage(ep_dir, data["script"], script)
        info["coverage"] = cov
        if cov["coverage"] < COVERAGE_MIN and "script" in targets:
            issues.append(dict(level="error", file=TARGET_FILES["script"], line=None,
                               msg=f"预估字幕覆盖率 {cov['coverage']:.0%} < {COVERAGE_MIN:.0%}（{cov['method']}）："
                                   f"缩短章节呼吸、让口播覆盖画面停留，或补足口播"))
    if facts is not None:
        old = {}
        if before and before.get("facts"):
            try:
                old = {f["id"]: f for f in (yaml.safe_load(before["facts"]) or {}).get("facts", [])}
            except Exception:
                old = {}
        for f in (data.get("facts") or {}).get("facts", []) or []:
            fid = f.get("id")
            if f.get("status") == "approved" and old.get(fid) != f:
                issues.append(dict(level="error", file=TARGET_FILES["facts"], line=_line_no(raw["facts"], f"id: {fid}"),
                                   msg=f"{fid} 被新增或改动却标为 approved：只有人工 G1 审核才能批准，请改为 draft"))
            if not f.get("source") or not str(f.get("source")).strip():
                issues.append(dict(level="error", file=TARGET_FILES["facts"], line=_line_no(raw["facts"], f"id: {fid}"),
                                   msg=f"{fid} 缺少出处 source"))
    if "onscreen" in targets and raw["onscreen"] is not None:
        issues += onscreen_lint(ep_dir, raw["onscreen"], (before or {}).get("onscreen"), script)
    if "sources" in targets and raw["sources"] is not None:
        issues += sources_lint(ep_dir, raw["sources"], raw.get("onscreen"))
    if "treatment" in targets and raw["treatment"] is not None:
        heads = "\n".join(l for l in raw["treatment"].splitlines() if l.lstrip().startswith("#"))
        for kw, what in TREATMENT_REQUIRED.items():
            if kw not in heads:
                issues.append(dict(level="error", file=TARGET_FILES["treatment"], line=None, msg=f"缺少章节：{what}"))
        if "选型" not in raw["treatment"]:
            issues.append(dict(level="error", file=TARGET_FILES["treatment"], line=None, msg="缺少最终选型理由"))
        for kw, what in TREATMENT_RECOMMENDED.items():
            if kw not in heads:
                issues.append(dict(level="warn", file=TARGET_FILES["treatment"], line=None, msg=f"建议补充章节：{what}"))
    return issues, info


def onscreen_lint(ep_dir: Path, txt: str, before_txt: str | None, script=None) -> list[dict]:
    """On-screen copy rules: schema, stable keys, reading-time budgets, hl inside text, estimate markers kept."""
    from kepu.readcheck import narration_synced, required_seconds, text_blocks
    from kepu.schemas import ESTIMATE_MARKERS, OnscreenCopy
    name = TARGET_FILES["onscreen"]
    out = []
    try:
        items = OnscreenCopy(**(yaml.safe_load(txt) or {})).items
    except Exception as e:
        return [dict(level="error", file=name, line=None, msg=f"屏显文字结构不符：{e}")]
    old = {}
    if before_txt:
        try:
            old = (yaml.safe_load(before_txt) or {}).get("items", {}) or {}
        except Exception:
            old = {}
    if old:
        for k in sorted(set(old) - set(items)):
            out.append(dict(level="error", file=name, line=_line_no(txt, k), msg=f"删除了 key {k}（不得删除；要去掉叠层请设为 {{}}）"))
        for k in sorted(set(items) - set(old)):
            out.append(dict(level="error", file=name, line=_line_no(txt, k), msg=f"新增了 key {k}（分镜没有引用它；不得新增）"))
    narration = [(0.0, 1e9, l.text) for l in script.all_lines()] if script is not None else []
    budgets = onscreen_budgets(ep_dir)
    for k, item in items.items():
        if not item:
            continue
        ln = _line_no(txt, k)
        hl = item.get("hl") or []
        for w in hl:
            if str(w) not in str(item.get("text", "")):
                out.append(dict(level="error", file=name, line=ln, msg=f"{k} 高亮词 {w} 不在 text 里"))
        was = " ".join(str(v) for v in (old.get(k) or {}).values())
        now = " ".join(str(v) for v in item.values())
        if any(m in was for m in ESTIMATE_MARKERS) and not any(m in now for m in ESTIMATE_MARKERS):
            out.append(dict(level="error", file=name, line=ln, msg=f"{k} 原有“估算/≈”标记被删掉了（依赖估算的读数必须保留）"))
        b = budgets.get(k)
        if not b:
            continue
        for blk in text_blocks(b["tpl"], item, skip_chrome=True):
            if narration_synced(blk, 0.0, 1e9, narration):
                continue
            need = required_seconds(blk)
            if need > b["visible_s"] + 0.01:
                out.append(dict(level="error", file=name, line=ln,
                                msg=f"{k} 的「{blk}」需 {need:.2f} 秒读完，可见只有 {b['visible_s']:.2f} 秒：请精简，放不下就把该条设为 {{}}"))
    return out


def sources_lint(ep_dir: Path, txt: str, onscreen_txt: str | None) -> list[dict]:
    """SOURCES.jsonl rules: one valid object per line, unique ids, every music library in use credited, document
    pages point at an openly licensed entry and quote it verbatim (highlight inside the abstract)."""
    from kepu.sources import Source, check
    name = TARGET_FILES["sources"]
    out, srcs = [], []
    for k, line in enumerate(txt.splitlines(), 1):
        if not line.strip():
            continue
        try:
            srcs.append(Source(**json.loads(line)))
        except Exception as e:
            out.append(dict(level="error", file=name, line=k, msg=f"第 {k} 行不是合法条目：{e}"))
    ids = [s.id for s in srcs]
    for d in sorted({i for i in ids if ids.count(i) > 1}):
        out.append(dict(level="error", file=name, line=None, msg=f"id 重复：{d}"))
    for s in srcs:
        if len(s.credit_line) > 40:
            out.append(dict(level="warn", file=name, line=None, msg=f"{s.id} 的 credit_line 太长（{len(s.credit_line)} 字）"))
    music = []
    tlp = ep_dir / "04_timeline.json"
    if tlp.exists():
        try:
            from kepu.compose import music_textures
            from kepu.episode import Episode
            from kepu.sources import music_used
            music = music_used(json.loads(tlp.read_text(encoding="utf-8")), music_textures(Episode(ep_dir)))
        except Exception:
            music = []
    for p in check(srcs, dict(music=dict(instruments=music)), []):
        out.append(dict(level="error", file=name, line=None, msg=p))
    items = {}
    if onscreen_txt:
        try:
            items = (yaml.safe_load(onscreen_txt) or {}).get("items", {}) or {}
        except Exception:
            items = {}
    by_id = {s.id: s for s in srcs}
    for k, it in items.items():
        if not k.endswith(".doc_page") or not it:
            continue
        sid = it.get("source_id")
        src = by_id.get(sid)
        if src is None:
            out.append(dict(level="error", file=name, line=None, msg=f"{k}.source_id={sid!r} 不在 {name}"))
        elif src.type != "literature" or not any(src.license.upper().startswith(x) for x in OPEN_LICENSES):
            out.append(dict(level="error", file=name, line=None,
                            msg=f"{k} 逐字展示 {sid} 的摘要，但它的 license 是 {src.license!r}（只能用开放许可：CC BY / CC BY-SA / CC0 / 公有领域）"))
        ab, hl = str(it.get("abstract", "")), str(it.get("highlight", ""))
        if not ab.strip():
            out.append(dict(level="error", file=TARGET_FILES["onscreen"], line=None, msg=f"{k} 缺少 abstract（真实摘要原文）"))
        if len(ab) > 900:
            out.append(dict(level="error", file=TARGET_FILES["onscreen"], line=None, msg=f"{k}.abstract 超过 900 字符（{len(ab)}）"))
        if hl and hl not in ab:
            out.append(dict(level="error", file=TARGET_FILES["onscreen"], line=None, msg=f"{k}.highlight 不是 abstract 的子串"))
    return out


def storyboard_sync(ep_dir: Path) -> list[str]:
    """Storyboard problems caused by copy changes (controller's job to fix, never sent to agy)."""
    try:
        from kepu.episode import Episode, lint_script
        return [f"{i['line']}: {i['msg']}" for i in lint_script(Episode(ep_dir)) if i["level"] == "error"]
    except Exception as e:
        return [f"storyboard check could not run: {e}"]


# ----------------------------------------------------------------------------- backups, diffs, gates, provenance
def snapshot(ep_dir: Path) -> tuple[Path, dict[str, str | None]]:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    d = ep_dir / ".cache" / "writer_backup" / stamp
    d.mkdir(parents=True, exist_ok=True)
    before = {}
    for t, name in TARGET_FILES.items():
        p = ep_dir / name
        before[t] = _read(p)
        if p.exists():
            shutil.copy2(p, d / name)
    return d, before


def restore(ep_dir: Path, before: dict[str, str | None]):
    for t, name in TARGET_FILES.items():
        p = ep_dir / name
        if before[t] is None:
            if p.exists():
                p.unlink()
        else:
            p.write_text(before[t], encoding="utf-8")


def change_summary(ep_dir: Path, before: dict[str, str | None]) -> tuple[str, set[str]]:
    changed, parts = set(), []
    for t, name in TARGET_FILES.items():
        new = _read(ep_dir / name)
        if new == before[t]:
            continue
        changed.add(t)
        diff = difflib.unified_diff((before[t] or "").splitlines(), (new or "").splitlines(),
                                    f"a/{name}", f"b/{name}", lineterm="")
        parts.append(f"### {name}\n```diff\n" + "\n".join(diff) + "\n```")
    head = [f"# 文案变更摘要（agy · {MODEL}）", f"时间：{_dt.datetime.now().isoformat(timespec='seconds')}",
            f"改动的文件：{', '.join(TARGET_FILES[t] for t in sorted(changed)) or '无'}", ""]
    for t in ("script", "facts", "onscreen"):
        if t not in changed:
            continue
        try:
            key = {"script": "chapters", "facts": "facts", "onscreen": "items"}[t]
            def items(txt):
                d = yaml.safe_load(txt or "") or {}
                if t == "script":
                    return {l["id"]: l.get("text", "") for ch in d.get(key, []) for l in ch.get("lines", [])}
                if t == "onscreen":
                    return {k: (" / ".join(str(x) for x in v.values()) if v else "（删除）") for k, v in (d.get(key) or {}).items()}
                return {f["id"]: f.get("claim", "") for f in d.get(key, [])}
            a, b = items(before[t]), items(_read(ep_dir / TARGET_FILES[t]))
            add = [k for k in b if k not in a]
            rem = [k for k in a if k not in b]
            mod = [k for k in b if k in a and a[k] != b[k]]
            head.append(f"**{TARGET_FILES[t]}**：新增 {len(add)}，删除 {len(rem)}，改动 {len(mod)}")
            head += [f"- 新增 {k}：{b[k]}" for k in add] + [f"- 删除 {k}：{a[k]}" for k in rem]
            head += [f"- 改动 {k}：{a[k]} → {b[k]}" for k in mod]
            head.append("")
        except Exception as e:
            head.append(f"（{TARGET_FILES[t]} 摘要生成失败：{e}）")
    return "\n".join(head + parts) + "\n", changed


def reset_gates(ep_dir: Path, changed: set[str]) -> list[str]:
    p = ep_dir / "00_approvals.yaml"
    if not p.exists():
        return []
    txt, reset = p.read_text(encoding="utf-8"), []
    for g, ts in (("G1", ("facts", "sources")), ("G2", ("script", "onscreen"))):
        if set(ts) & changed:
            txt = re.sub(rf"^({g}:\s*\{{\s*status:\s*)\w+", r"\1pending", txt, count=1, flags=re.M)
            reset.append(g)
    p.write_text(txt, encoding="utf-8")
    return reset


def write_provenance(ep_dir: Path, changed: set[str], task_md: Path):
    p = ep_dir / ".cache" / "writer_provenance.json"
    prov = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    for t in changed:
        f = ep_dir / TARGET_FILES[t]
        if f.exists():
            from kepu.provenance import fingerprint
            prov[TARGET_FILES[t]] = dict(sha256=hashlib.sha256(f.read_bytes()).hexdigest(),
                                         copy_fingerprint=fingerprint(f), writer="agy", model=MODEL,
                                         effort=EFFORT, time=_dt.datetime.now().isoformat(timespec="seconds"),
                                         task=str(task_md))
    p.write_text(json.dumps(prov, ensure_ascii=False, indent=1), encoding="utf-8")


def provenance_drift(ep_dir: Path) -> list[str]:
    """Copy files whose content differs from what agy last wrote (edited by someone else since)."""
    from kepu.provenance import check
    return [name for name, r in check(ep_dir).items() if r["status"] == "drift"]


# ----------------------------------------------------------------------------- main
def _print_issues(issues: list[dict]):
    for i in issues:
        loc = f"{i['file']}:{i['line']}" if i.get("line") else i["file"]
        print(f"  {i['level'].upper():5s} {loc}  {i['msg']}")


def main(argv=None, agy_cmd=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser("agy_scriptwriter")
    ap.add_argument("episode")
    ap.add_argument("--targets", default="facts,treatment,script")
    ap.add_argument("--feedback", default=None, help="user's revision notes (verbatim)")
    ap.add_argument("--feedback-file", default=None)
    ap.add_argument("--writer", choices=["agy", "claude"], default="agy",
                    help="claude = explicit user opt-in to let the Claude controller write; never automatic")
    ap.add_argument("--workspace", default=None, help="directory agy may edit (default: the episode directory)")
    ap.add_argument("--sandbox", dest="sandbox", action="store_true", default=True,
                    help="pass agy --sandbox (terminal restrictions); on by default")
    ap.add_argument("--no-sandbox", dest="sandbox", action="store_false", help="run agy without its sandbox")
    ap.add_argument("--dry-run", action="store_true", help="write the task file and print the command only")
    ap.add_argument("--lint-only", action="store_true", help="only run the copy lint on the current files")
    a = ap.parse_args(argv)

    ep_dir = Path(a.episode).resolve()
    targets = [t.strip() for t in a.targets.split(",") if t.strip()]
    unknown = [t for t in targets if t not in TARGET_FILES]
    if unknown:
        print(f"unknown targets {unknown}; choose from {list(TARGET_FILES)}")
        return EXIT["policy"]
    log = ep_dir / "qa" / "writer_agy.log"

    if a.lint_only:
        issues, info = writer_lint(ep_dir, targets)
        _print_issues(issues)
        if "coverage" in info:
            c = info["coverage"]
            print(f"  estimated subtitle coverage {c['coverage']:.0%} over {c['span_s']} s ({c['method']}, {c['cps']} chars/s)")
        return EXIT["lint"] if any(i["level"] == "error" for i in issues) else EXIT["ok"]

    feedback = a.feedback
    if a.feedback_file:
        feedback = ((feedback or "") + "\n" + Path(a.feedback_file).read_text(encoding="utf-8")).strip()
    task_md = ep_dir / ".cache" / "agy_script_task.md"
    task_md.parent.mkdir(parents=True, exist_ok=True)
    task_md.write_text(build_task(ep_dir, targets, feedback), encoding="utf-8")
    workspace = Path(a.workspace).resolve() if a.workspace else ep_dir
    print(f"== task file: {task_md}")

    if a.writer == "claude":   # explicit opt-in only: prepare the task, call nothing
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(f"\n===== {_dt.datetime.now().isoformat(timespec='seconds')} =====\n"
                    f"writer=claude (explicit user opt-in); agy not called; task {task_md}\n")
        print("writer=claude was explicitly requested: the task file is ready for the controller; agy was not called.")
        return EXIT["ok"]

    cmd = build_command(task_md, workspace, 0, a.sandbox, agy_cmd)
    if a.dry_run:
        print("== dry run, command:")
        print("  " + json.dumps(cmd, ensure_ascii=False))
        return EXIT["ok"]
    if not agy_cmd and not AGY_EXE.exists():
        print(f"agy not found at {AGY_EXE}: stopping (no fallback to Claude writing)")
        return EXIT["agy"]

    backup, before = snapshot(ep_dir)
    print(f"== backup: {backup}")
    issues: list[dict] = []
    for round_no in range(0, MAX_FIX_ROUNDS + 1):
        print(f"== agy {'writing' if round_no == 0 else f'fix round {round_no}'} ({MODEL}, effort {EFFORT})")
        rc = run_agy(build_command(task_md, workspace, round_no, a.sandbox, agy_cmd), ep_dir, log)
        if rc != 0:
            restore(ep_dir, before)
            print(f"agy failed (exit {rc}); files restored from {backup}. No fallback to Claude writing.")
            return EXIT["agy"]
        issues, info = writer_lint(ep_dir, targets, before)
        _print_issues(issues)
        errors = [i for i in issues if i["level"] == "error"]
        if not errors:
            break
        if round_no == MAX_FIX_ROUNDS:
            print(f"lint still failing after {MAX_FIX_ROUNDS} fix rounds; agy's files are kept for inspection, "
                  f"originals in {backup}; gates stay blocked.")
            reset_gates(ep_dir, {"facts", "script"} & set(targets))
            return EXIT["lint"]
        append_fix_list(task_md, errors, round_no + 1)

    summary, changed = change_summary(ep_dir, before)
    if not changed:
        print("agy finished but changed none of the target files.")
        return EXIT["nothing"]
    out = ep_dir / "qa" / "writer_changes.md"
    out.write_text(summary, encoding="utf-8")
    reset = reset_gates(ep_dir, changed)
    write_provenance(ep_dir, changed, task_md)
    print(summary.split("### ")[0])
    if "coverage" in info:
        c = info["coverage"]
        print(f"estimated subtitle coverage {c['coverage']:.0%} ({c['method']})")
    sync = storyboard_sync(ep_dir)
    if sync:
        print("storyboard needs the controller's attention (not sent to agy):")
        for s in sync:
            print(f"  - {s}")
    print(f"gates reset to pending: {reset or 'none'} -> show {out} to the user and wait for review")
    return EXIT["ok"]


if __name__ == "__main__":
    sys.exit(main())
