"""Director's treatment precheck (V2 module 7.1): `kepu build` refuses to start until 01.5_treatment.md exists and
contains every required part. The treatment is copy (written by the agy writer, WRITER_POLICY.md); this module
only checks its structure, and the writer's own lint uses the same rules, so a treatment agy delivers always
passes the build check.

Required (heading keyword -> what the section must hold):
  候选      3 candidate narrative structures                       >= 3 candidates (A/B/C, 方案一.. or list items)
  选型      the final choice and why                               a heading or a "选型/最终选择" line
  开场      the 6-step opening                                     >= 6 numbered steps / list items
  量级      magnitude table: key number -> everyday analogy        a markdown table with >= 2 rows
  因果      counter-intuitive cause -> effect bridge               non-empty section
  逐镜      per-shot scale tier and composition rationale          non-empty section
  声效      three-layer sound design table                         a markdown table with >= 3 rows
  静音      >= 2 planned deliberate silences or J/L-cuts           >= 2 mentions of 静音 / hush / J-cut / L-cut
"""
from __future__ import annotations

import re
from pathlib import Path

TREATMENT_FILE = "01.5_treatment.md"
REQUIRED = {
    "候选": "3 套候选叙事结构",
    "选型": "最终选型理由",
    "开场": "6 步强勾留开场",
    "量级": "量级具象换算表（每个关键数字配生活类比）",
    "因果": "反常识因果桥（每个实验/反转一句话机制）",
    "逐镜": "逐镜尺度（宏/中/近/微）与构图理由",
    "声效": "三层声效设计表（环境 / 动作 / 音乐）",
    "静音": "至少 2 处刻意静音或 J/L-cut 规划",
}
_SILENCE = re.compile(r"(静音|留白|hush|J\s*[-/]?\s*cut|L\s*[-/]?\s*cut|J/L|声先画后|画先声后)", re.I)


def sections(md: str) -> list[tuple[str, str]]:
    """(heading, body) for every markdown heading (any level)."""
    out, head, buf = [], "", []
    for line in md.splitlines():
        m = re.match(r"\s{0,3}#{1,6}\s+(.*)", line)
        if m:
            if head or buf:
                out.append((head, "\n".join(buf)))
            head, buf = m.group(1).strip(), []
        else:
            buf.append(line)
    out.append((head, "\n".join(buf)))
    return out


def _find(secs, kw: str) -> str | None:
    hits = [b for h, b in secs if kw in h]
    return "\n".join(hits) if hits else None


def _table_rows(body: str) -> int:
    rows = [l for l in body.splitlines() if l.strip().startswith("|") and l.strip().endswith("|")]
    rows = [r for r in rows if not re.fullmatch(r"\|[\s:\-|]+\|", r.strip())]
    return max(0, len(rows) - 1)                     # minus the header row


def _items(body: str) -> int:
    return len([l for l in body.splitlines() if re.match(r"\s*(\d+[.)、]|[-*+]\s|[（(]?\d+[）)]|第[一二三四五六七八九十\d]+步|步骤\s*\d)", l)])


def check(md: str | None) -> list[str]:
    """Missing or incomplete parts (empty list = the treatment passes)."""
    if md is None or not md.strip():
        return [f"{TREATMENT_FILE} 不存在或为空（导演阐述须由 agy 撰写：python -m kepu draft <episode> --targets treatment）"]
    secs = sections(md)
    probs = []
    cand = _find(secs, "候选")
    if cand is None:
        probs.append(f"缺少章节：{REQUIRED['候选']}")
    else:
        n = max(_items(cand), len(re.findall(r"(方案|候选|结构)\s*[A-CＡ-Ｃ一二三123]", cand)),
                sum(1 for h, _ in secs if re.search(r"(方案|候选|结构)\s*[A-CＡ-Ｃ一二三123]", h)))
        if n < 3:
            probs.append(f"候选叙事结构不足 3 套（找到 {n}）")
    if _find(secs, "选型") is None and not re.search(r"(选型|最终选择|最终方案)", md):
        probs.append(f"缺少：{REQUIRED['选型']}")
    op = _find(secs, "开场")
    if op is None:
        probs.append(f"缺少章节：{REQUIRED['开场']}")
    elif _items(op) < 6 and _table_rows(op) < 6:
        probs.append(f"开场不足 6 步（找到 {max(_items(op), _table_rows(op))}）")
    mg = _find(secs, "量级")
    if mg is None:
        probs.append(f"缺少章节：{REQUIRED['量级']}")
    elif _table_rows(mg) < 2:
        probs.append("量级换算表至少要有 2 行（markdown 表格）")
    for kw in ("因果", "逐镜"):
        b = _find(secs, kw)
        if b is None or not b.strip():
            probs.append(f"缺少章节：{REQUIRED[kw]}")
    snd = _find(secs, "声效")
    if snd is None:
        probs.append(f"缺少章节：{REQUIRED['声效']}")
    elif _table_rows(snd) < 3:
        probs.append("三层声效表至少要有 3 行（markdown 表格）")
    if len(_SILENCE.findall(md)) < 2:
        probs.append(f"缺少：{REQUIRED['静音']}（找到 {len(_SILENCE.findall(md))} 处）")
    return probs


def check_episode(ep_root: Path) -> list[str]:
    f = Path(ep_root) / TREATMENT_FILE
    return check(f.read_text(encoding="utf-8") if f.exists() else None)
