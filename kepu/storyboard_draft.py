"""Storyboard draft (V2 module 7.2): python -m kepu storyboard-draft episodes/<slug>

Reads 00_brief.yaml (modeling style), 01.5_treatment.md (checked, cited in the report), 02_script.yaml,
01_facts.yaml, 04_timeline.json (line lengths; estimated from the text when missing), the style's STYLE.md and
the sets / props the Blender kit offers, and writes 05_storyboard.draft.yaml - a schema-valid first cut that the
director reviews and tunes instead of computing 3D coordinates by hand:
  * lines grouped into shots of ~3.5-8 s (chapter boundaries always cut, at most 3 lines per shot);
  * shot type from the line and its facts: title line -> TITLE_CARD, history -> ARCH_HALL establishing shot then a
    CHAR_STAGE scene, literature -> DOC_ON_DESK, numbers / calculations -> DATA_PROP, molecular wording ->
    MICRO_VIEW, hook / ending -> POV_CLOSE, otherwise PROP_METAPHOR; END_CARD last;
  * at least one macro establishing shot (ESTAB_WIDE / ARCH_HALL / ENV_AERIAL) with a J-cut into it;
  * every prop grounded with place_on, camera lens in the style's focal band for the shot's scale tier,
    engine left on auto (title and end cards go to the web engine), overlays at safe coordinates;
  * overlay and texture text referenced by `copy:` keys only - the text itself is the agy writer's job
    (WRITER_POLICY.md); the report lists the keys 02b_onscreen.yaml needs.
It never overwrites 05_storyboard.yaml.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import yaml

from . import modeling_style
from .episode import Episode
from .schemas import TIER_BY_TYPE, Storyboard, count_chars
from .treatment import check_episode

KIT = Path(__file__).resolve().parent / "blender" / "kit.py"
SETS_DIR = KIT.parent / "sets"
MICRO = re.compile(r"(分子|原子|晶格|微观|电子|氢键|纳米)")
DOCWORD = re.compile(r"(研究|论文|实验|发现|证实|支持|测量)")
NUM = re.compile(r"(\d|[零一二两三四五六七八九十百千万]+(度|倍|分之|摄氏|米|秒|年))")
SUPPORT_OF = {"dark_desk": "desk", "night_street": "ground", "stage": "floor", "room": "floor", "grand_library_lab": "floor",
              "museum_diorama_hall": "floor", "winter_city_wide": "ground", "nordic_ice_landscape": "ground"}


def available_sets_props() -> tuple[set, set]:
    """Set and prop builders the kit offers (parsed, Blender not needed)."""
    tree = ast.parse(KIT.read_text(encoding="utf-8"))
    sets = {n.name[4:] for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("set_")}
    props = set()
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "PROPS":
            props = {kw.arg for kw in n.value.keywords}
    for f in SETS_DIR.glob("*.py"):
        t = ast.parse(f.read_text(encoding="utf-8"))
        sets |= {n.name[4:] for n in t.body if isinstance(n, ast.FunctionDef) and n.name.startswith("set_")}
    return sets, props


def _norm(s: str) -> str:
    return re.sub(r"[\s？?！!，,。.]", "", s)


def line_seconds(ep, tl: dict | None) -> dict[str, float]:
    if tl:
        return {l["id"]: l["t1"] - l["t0"] for l in tl["lines"]}
    return {l.id: count_chars(l.spoken()) / 5.1 for l in ep.script.all_lines()}


def classify(line, facts: dict, title: str) -> str:
    if title and _norm(line.text) == _norm(title):
        return "TITLE_CARD"
    basis = {facts[f].basis for f in line.fact_refs if f in facts}
    kinds = {facts[f].kind for f in line.fact_refs if f in facts}
    if MICRO.search(line.text):
        return "MICRO_VIEW"
    if "history" in basis:
        return "HISTORY"
    if "literature" in basis and DOCWORD.search(line.text):
        return "DOC_ON_DESK"
    if kinds & {"calculation", "estimate"} or ("literature" in basis and NUM.search(line.text)):
        return "DATA_PROP"
    return "PLAIN"


def group_lines(ep, secs: dict, facts: dict) -> list[dict]:
    """[{chapter, role, lines, kind}] in script order."""
    groups = []
    for ch in ep.script.chapters:
        cur = None
        for ln in ch.lines:
            k = classify(ln, facts, ep.brief.title)
            if k == "PLAIN" and cur and cur["kind"] not in ("TITLE_CARD", "PLAIN") and set(ln.fact_refs) & cur["facts"]:
                k = cur["kind"]                    # same evidence as the running shot: stay with its picture
            new = (cur is None or k != cur["kind"] or len(cur["lines"]) >= 3 or cur["dur"] >= 8.0
                   or (k == "PLAIN" and cur["dur"] >= 3.5) or k == "TITLE_CARD" or cur["kind"] == "TITLE_CARD")
            if new:
                cur = dict(chapter=ch.id, role=ch.role, lines=[], kind=k, dur=0.0, facts=set())
                groups.append(cur)
            cur["facts"] |= set(ln.fact_refs)
            cur["lines"].append(ln.id)
            cur["dur"] += secs.get(ln.id, 1.5)
    return groups


def pick_macro_set(text: str, sets: set) -> str:
    for pat, name in ((r"冰|雪|湖|冬", "nordic_ice_landscape"), (r"城|街|路|楼", "winter_city_wide"),
                      (r"历史|讲堂|实验室|年", "grand_library_lab"), (r".", "museum_diorama_hall")):
        if re.search(pat, text) and name in sets:
            return name
    return "dark_desk"


def lens_for(style: dict, typ: str) -> float:
    band = style["camera_post"]["focal_bands"].get(TIER_BY_TYPE.get(typ, "medium"), [35, 50])
    return round((band[0] + band[1]) / 2)


def make_shot(sid: str, typ: str, g: dict, style: dict, sets: set, props_ok: set, text: str) -> tuple[dict, list[str], str]:
    """-> (shot dict, copy keys it references, reason)."""
    L = lens_for(style, typ)
    first, last = (g["lines"][0], g["lines"][-1]) if g["lines"] else (None, None)
    sh = dict(id=sid, type=typ, lines=list(g["lines"]))
    keys, why = [], ""

    def setname(name):
        return name if name in sets else "dark_desk"

    def prop(kind, name, at, support=None, **params):
        if kind not in props_ok:
            return None
        d = dict(kind=kind, name=name, at=at, params=params)
        if support:
            d["place_on"] = support
        return d

    if typ == "TITLE_CARD":
        sh.update(set="stage", camera=dict(start=dict(pos=[0, -2.8, 0.9], look_at=[0, 0.4, 0.4], lens=L)),
                  web=dict(tpl="backdrop", data=dict(level=0.8, seed=5)),
                  overlays=[dict(tpl="title", copy=f"{sid}.title", at=0.15, data=dict(x=150, y=330))])
        keys.append(f"{sid}.title"); why = "片名句 → 标题卡（web 引擎）"
    elif typ == "END_CARD":
        sh.update(set="stage", lines=[], min_dur=4.2, transition_in="fade_black",
                  camera=dict(start=dict(pos=[0, -2.8, 0.9], look_at=[0, 0.4, 0.4], lens=L)),
                  web=dict(tpl="backdrop", data=dict(level=0.85, seed=11)),
                  overlays=[dict(tpl="endcard", copy=f"{sid}.endcard", at=0.3)])
        keys.append(f"{sid}.endcard"); why = "片尾卡（web 引擎；credits 由 SOURCES.jsonl 生成）"
    elif typ in ("ESTAB_WIDE", "ARCH_HALL", "ENV_AERIAL"):
        name = "grand_library_lab" if typ == "ARCH_HALL" else pick_macro_set(text, sets)
        name = setname(name)
        cams = {"grand_library_lab": ([0.4, -7.5, 2.7], [0.0, 10.0, 3.4], [0.15, -2.0, 1.95], [0.0, 7.2, 1.3]),
                "nordic_ice_landscape": ([0.0, -8.0, 1.7], [0.0, 80.0, 2.5], [0.0, -5.5, 1.5], [0.0, 60.0, 2.0]),
                "winter_city_wide": ([1.6, -9.5, 2.3], [0.0, 40.0, 5.0], [1.2, -6.5, 2.0], [0.0, 30.0, 4.0]),
                "museum_diorama_hall": ([0.0, -9.0, 5.5], [0.0, 10.0, 0.8], [0.0, -6.0, 4.2], [0.0, 8.0, 0.6])}
        p0, a0, p1, a1 = cams.get(name, ([0, -2, 1], [0, 0, 0], [0, -1.6, 0.9], [0, 0, 0]))
        sh.update(set=name, transition_in="fade_black", audio_lead=0.3, scale_tier="macro",
                  camera=dict(start=dict(pos=p0, look_at=a0, lens=L), end=dict(pos=p1, look_at=a1, lens=L + 4), ease="out"))
        why = f"宏观建立镜头（{name}，雾气纵深），J-cut：台词先于画面 0.3 s"
    elif typ == "CHAR_STAGE":
        sup = SUPPORT_OF["stage"]
        pr = [prop("peg_doll", "person", [0.0, 0.4, 0.0], sup, height=0.32, hat="top", hair="sides")]
        sh.update(set="stage", camera=dict(start=dict(pos=[0.0, -2.2, 0.75], look_at=[0.0, 0.4, 0.35], lens=L)),
                  props=[p for p in pr if p],
                  overlays=[dict(tpl="person_label", copy=f"{sid}.person_label", at=f"line:{first}", data=dict(x=1380, y=560))])
        keys.append(f"{sid}.person_label"); why = "史实人物 → 舞台人偶 + 人物标签"
    elif typ == "DOC_ON_DESK":
        pr = [prop("panel", "paper", [0.0, 0.03, 0.0], "desk", size=[0.21, 0.297], bend=0.004,
                   image=dict(tex="doc_page", copy=f"{sid}.doc_page", w=1240, h=1754))]
        sh.update(set=setname("dark_desk"), set_params=dict(pool_at=[0.0, 0.05], dust=True),
                  camera=dict(start=dict(pos=[0.1, -0.3, 0.62], look_at=[0.1, 0.06, 0.0], lens=L), focus="paper"),
                  props=[p for p in pr if p], overlays=[dict(tpl="credit", copy=f"{sid}.credit", at=0.2)])
        keys += [f"{sid}.doc_page", f"{sid}.credit"]; why = "文献依据 → 桌面真实论文首页（SOURCES.jsonl）"
    elif typ == "DATA_PROP":
        pr = [prop("gauge", "gauge", [0.0, 0.12, 0.0], "desk", radius=0.12, value=0.5,
                   face=dict(tex="dial_face", copy=f"{sid}.dial_face", w=1024, h=1024), tilt=[70, 0, 0])]
        sh.update(set=setname("dark_desk"), camera=dict(start=dict(pos=[0.25, -0.55, 0.32], look_at=[0.0, 0.12, 0.12], lens=L)),
                  props=[p for p in pr if p],
                  overlays=[dict(tpl="readout", copy=f"{sid}.readout", at=f"line:{last}", data=dict(x=180, y=170))])
        keys += [f"{sid}.dial_face", f"{sid}.readout"]; why = "数字/估算 → 表盘道具 + 读数"
    elif typ == "MICRO_VIEW":
        pr = [prop("lattice", "lattice", [0.0, 0.0, 0.0], None, n=[9, 6, 5], spacing=0.28, free_layers=2, value=0.6)]
        sh.update(set=setname("void_micro"), camera=dict(start=dict(pos=[0.2, -3.2, 1.6], look_at=[0.0, 0.0, 0.6], lens=L)),
                  props=[p for p in pr if p], transition_in="dissolve",
                  overlays=[dict(tpl="keycard", copy=f"{sid}.keycard", at=f"line:{last}", data=dict(x=1160, y=300))])
        keys.append(f"{sid}.keycard"); why = "分子尺度 → 微观晶格 + 要点卡"
    elif typ == "POV_CLOSE":
        pr = [prop("ice_patch", "ice", [0.08, 1.45, 0.0], None, radius=0.6, aspect=1.6, seed=5),
              prop("shoe", "shoeL", [-0.14, 0.15, 0.0], "ground", color=[0.55, 0.1, 0.07])]
        sh.update(set=setname("night_street"), camera=dict(start=dict(pos=[0.0, -0.6, 1.45], look_at=[0.0, 0.9, 0.0], lens=L)),
                  props=[p for p in pr if p], post=dict(pov=True))
        why = "开场/结尾的第一人称近景（感官代入）"
    else:                                              # PROP_METAPHOR
        pr = [prop("ice_block", "block", [0.0, 0.1, 0.0], "desk", size=[0.12, 0.12, 0.1])]
        sh.update(set=setname("dark_desk"), camera=dict(start=dict(pos=[0.3, -0.62, 0.3], look_at=[0.0, 0.1, 0.07], lens=L)),
                  props=[p for p in pr if p])
        why = "道具隐喻（桌面微缩）"
    return sh, keys, why


def draft(ep_dir: Path) -> dict:
    ep = Episode(ep_dir)
    style, _ = modeling_style.for_episode(ep.brief)
    tlp = ep.root / "04_timeline.json"
    tl = json.loads(tlp.read_text(encoding="utf-8")) if tlp.exists() else None
    secs = line_seconds(ep, tl)
    facts = {f.id: f for f in ep.facts.facts}
    sets, props_ok = available_sets_props()
    groups = group_lines(ep, secs, facts)
    text = {l.id: l.text for l in ep.script.all_lines()}
    plan = []                                          # (type, group)
    for i, g in enumerate(groups):
        k = g["kind"]
        if k == "TITLE_CARD":
            plan.append(("TITLE_CARD", g))
        elif k == "HISTORY":
            if not plan or plan[-1][0] not in ("ARCH_HALL", "CHAR_STAGE"):
                head = dict(g, lines=g["lines"][:1])
                plan.append(("ARCH_HALL", head))
                if g["lines"][1:]:
                    plan.append(("CHAR_STAGE", dict(g, lines=g["lines"][1:])))
            else:
                plan.append(("CHAR_STAGE", g))
        elif k in ("DOC_ON_DESK", "DATA_PROP", "MICRO_VIEW"):
            plan.append((k, g))
        elif g["role"] == "hook" and i == 0 or g["role"] == "ending" and i == len(groups) - 1:
            plan.append(("POV_CLOSE", g))
        else:
            plan.append(("PROP_METAPHOR", g))
    if not any(t in ("ESTAB_WIDE", "ARCH_HALL", "ENV_AERIAL") for t, _ in plan):   # >= 1 macro establishing shot
        j = next((n for n, (t, g) in enumerate(plan) if n > 0 and t == "PROP_METAPHOR"), min(1, len(plan) - 1))
        plan[j] = ("ESTAB_WIDE", plan[j][1])
    plan.append(("END_CARD", dict(chapter=None, role="ending", lines=[], kind="END")))
    shots, keys, rows = [], [], []
    for n, (typ, g) in enumerate(plan, 1):
        sid = f"s{n:02d}"
        sh, k, why = make_shot(sid, typ, g, style, sets, props_ok, " ".join(text[l] for l in g["lines"]))
        shots.append(sh)
        keys += k
        rows.append((sid, typ, TIER_BY_TYPE.get(typ, "medium") if typ not in ("ESTAB_WIDE",) else "macro",
                     ", ".join(g["lines"]) or "—", why))
    data = dict(shots=shots)
    Storyboard(**data)                                 # schema-valid or raise
    tr = check_episode(ep.root)
    return dict(storyboard=data, copy_keys=keys, rows=rows, style=style["id"], treatment=tr,
                style_md=f"library/modeling_styles/{style['id']}/STYLE.md")


def write_draft(ep_dir: Path) -> tuple[Path, Path]:
    r = draft(ep_dir)
    ep_dir = Path(ep_dir)
    out = ep_dir / "05_storyboard.draft.yaml"
    head = (f"# Storyboard DRAFT (python -m kepu storyboard-draft) - review, tune, then rename to 05_storyboard.yaml.\n"
            f"# modeling style: {r['style']} (art bible: {r['style_md']})\n"
            f"# overlay/texture text: copy keys only - ask the agy writer for: {', '.join(r['copy_keys'])}\n")
    out.write_text(head + yaml.safe_dump(r["storyboard"], allow_unicode=True, sort_keys=False, width=140), encoding="utf-8")
    rep = ep_dir / "qa" / "storyboard_draft.md"
    rep.parent.mkdir(exist_ok=True)
    lines = ["# 分镜草稿说明", "", f"风格：`{r['style']}`（{r['style_md']}）", "",
             "导演阐述检查：" + ("通过" if not r["treatment"] else "；".join(r["treatment"])), "",
             "| 镜头 | 类型 | 景别 | 台词 | 理由 |", "|---|---|---|---|---|"]
    lines += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in r["rows"]]
    lines += ["", "需要 agy 写入 02b_onscreen.yaml 的屏显文字 key：", ""] + [f"- `{k}`" for k in r["copy_keys"]]
    rep.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out, rep
