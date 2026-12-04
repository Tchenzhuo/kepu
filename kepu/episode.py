"""Episode loading + script lint (gate G2 helper)."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .schemas import COPY_FIELDS, ESTIMATE_MARKERS, Brief, Facts, OnscreenCopy, Script, Storyboard, count_chars
from .timeexpr import TimeExprError, parse, spoken

ONSCREEN_FILE = "02b_onscreen.yaml"


class Episode:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        y = lambda n: yaml.safe_load((self.root / n).read_text(encoding="utf-8"))
        self.brief = Brief(**y("00_brief.yaml"))
        self.facts = Facts(**y("01_facts.yaml"))
        self.script = Script(**y("02_script.yaml"))
        osp = self.root / ONSCREEN_FILE
        self.onscreen = OnscreenCopy(**(y(ONSCREEN_FILE) or {})) if osp.exists() else OnscreenCopy()
        sb = self.root / "05_storyboard.yaml"
        self.storyboard = Storyboard(**y("05_storyboard.yaml")) if sb.exists() else None
        self.copy_errors: list[str] = []
        if self.storyboard:
            self._merge_copy()
        ap = self.root / "00_approvals.yaml"
        self.approvals = y("00_approvals.yaml") if ap.exists() else {}

    def _merge_copy(self):
        """Overlay text lives in 02b_onscreen.yaml (writer-owned); the storyboard references it with `copy:`.
        Merged into OverlayCue.data here, so every consumer (readcheck, overlays, lint) sees the full data."""
        self.dropped_overlays: list[str] = []
        for sh in self.storyboard.shots:
            keep = []
            for i, oc in enumerate(sh.overlays):
                if not oc.copy_:
                    keep.append(oc)
                    continue
                item = self.onscreen.items.get(oc.copy_)
                if item is None:
                    self.copy_errors.append(f"{sh.id}.overlays[{i}]: copy key '{oc.copy_}' not in {ONSCREEN_FILE}")
                    keep.append(oc)
                    continue
                if not item:                 # the writer emptied the item: the overlay is dropped
                    self.dropped_overlays.append(oc.copy_)
                    continue
                clash = [f for f in item if f in oc.data]
                if clash:
                    self.copy_errors.append(f"{sh.id}.overlays[{i}]: {clash} set both in the storyboard and in {ONSCREEN_FILE}")
                oc.data = {**item, **{k: v for k, v in oc.data.items() if k not in item}}
                keep.append(oc)
            sh.overlays = keep
            for pr in sh.props:                 # prop textures ({tex, copy, data}) take their text from the same file
                for k, v in pr.params.items():
                    if isinstance(v, dict) and "tex" in v and v.get("copy"):
                        item = self.onscreen.items.get(v["copy"])
                        if item is None:
                            self.copy_errors.append(f"{sh.id}.{pr.name}.{k}: copy key '{v['copy']}' not in {ONSCREEN_FILE}")
                            continue
                        clash = [f for f in item if f in v.get("data", {})]
                        if clash:
                            self.copy_errors.append(f"{sh.id}.{pr.name}.{k}: {clash} set both in the storyboard and in {ONSCREEN_FILE}")
                        v["data"] = {**item, **{a: b for a, b in v.get("data", {}).items() if a not in item}}

    variant: str | None = None            # `build --style <id>` test builds: reports and video under variants/<id>/
    VARIANT_DIRS = ("qa", "10_out")

    def path(self, *p) -> Path:
        if self.variant and p and p[0] in self.VARIANT_DIRS:
            p = ("variants", self.variant) + tuple(p)
        q = self.root.joinpath(*p)
        q.parent.mkdir(parents=True, exist_ok=True)
        return q

    def dir(self, name: str) -> Path:
        d = self.path(name, "_").parent
        d.mkdir(parents=True, exist_ok=True)
        return d


NUMBER_RE = re.compile(r"\d|[〇零两二三四五六七八九十百千万亿]")


def _strings(o):
    """All strings inside overlay data (for on-screen marker checks)."""
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            yield from _strings(v)


def storyboard_time_exprs(sh) -> list[tuple[str, object]]:
    """Every time expression a shot uses, with where it is used."""
    out = []
    for i, a in enumerate(sh.actions):
        out += [(f"actions[{i}].t0", a.t0), (f"actions[{i}].t1", a.t1)]
    if sh.camera.move:
        out += [(f"camera.move[{i}]", x) for i, x in enumerate(sh.camera.move)]
    for i, o in enumerate(sh.overlays):
        out += [(f"overlays[{i}].at", o.at), (f"overlays[{i}].until", o.until)]
    for i, c in enumerate(sh.sfx):
        out.append((f"sfx[{i}].at", c.at))
    for i, x in enumerate(sh.post.get("blackout", []) or []):
        out.append((f"post.blackout[{i}]", x))
    for i, st in enumerate(sh.strips):
        out.append((f"strips[{i}].at", st.get("at", 0.0)))
    return out


def lint_script(ep: Episode) -> list[dict]:
    issues = []
    facts = {f.id: f for f in ep.facts.facts}
    lines = {l.id: l for l in ep.script.all_lines()}
    for ch in ep.script.chapters:
        for ln in ch.lines:
            n = count_chars(ln.text)
            if n > ep.script.max_line_chars:
                issues.append(dict(level="error", line=ln.id, msg=f"{n} chars > {ep.script.max_line_chars}"))
            for r in ln.fact_refs:
                if r not in facts:
                    issues.append(dict(level="error", line=ln.id, msg=f"unknown fact {r}"))
            is_claim = ln.claim if ln.claim is not None else bool(NUMBER_RE.search(ln.text))
            if is_claim and not ln.fact_refs:
                issues.append(dict(level="error", line=ln.id,
                                   msg="states a number/claim but has no fact_refs (set claim: false if it is not a claim)"))
            if ln.text.endswith(" "):
                issues.append(dict(level="warn", line=ln.id, msg="trailing space"))
    if ep.storyboard:
        line_ids = [l.id for l in ep.script.all_lines()]
        used = [lid for s in ep.storyboard.shots for lid in s.lines]
        missing = [l for l in line_ids if l not in used]
        if missing:
            issues.append(dict(level="error", line=",".join(missing), msg="lines not covered by any shot"))
        if used != [l for l in line_ids if l in used]:
            issues.append(dict(level="error", line="-", msg="shots must cover lines in script order"))
        for sh in ep.storyboard.shots:
            # strict word anchors: the substring must be in the line it names (no silent fallback at render time)
            for where, e in storyboard_time_exprs(sh):
                try:
                    kind, lid, sub = parse(e)
                except TimeExprError as err:
                    issues.append(dict(level="error", line=sh.id, msg=f"{where}: {err}"))
                    continue
                if lid is None:
                    continue
                if lid not in lines:
                    issues.append(dict(level="error", line=sh.id, msg=f"{where}: {e!r} names unknown line {lid}"))
                    continue
                if kind == "word" and spoken(sub) not in spoken(lines[lid].spoken()):
                    issues.append(dict(level="error", line=sh.id,
                                       msg=f"{where}: word anchor '{sub}' is not in {lid} ({lines[lid].text})"))
                if lid not in sh.lines:
                    issues.append(dict(level="warn", line=sh.id, msg=f"{where}: anchors to {lid}, which belongs to another shot"))
            # lines resting on estimates/inferences must be marked on screen in the same shot
            shown = " ".join([lines[l].text for l in sh.lines] + [t for o in sh.overlays for t in _strings(o.data)])
            for lid in sh.lines:
                soft = [r for r in lines[lid].fact_refs if r in facts and facts[r].kind in ("estimate", "inference")]
                if soft and not any(m in shown for m in ESTIMATE_MARKERS):
                    issues.append(dict(level="error", line=lid,
                                       msg=f"rests on {facts[soft[0]].kind} {soft[0]} but shot {sh.id} shows none of {ESTIMATE_MARKERS}"))
        # on-screen copy lives in 02b_onscreen.yaml (writer-owned); the storyboard only references it
        for msg in ep.copy_errors:
            issues.append(dict(level="error", line="copy", msg=msg))
        referenced = {o.copy_ for s in ep.storyboard.shots for o in s.overlays if o.copy_} | set(ep.dropped_overlays)
        referenced |= {v["copy"] for s in ep.storyboard.shots for p in s.props for v in p.params.values()
                       if isinstance(v, dict) and "tex" in v and v.get("copy")}
        for k in ep.dropped_overlays:
            issues.append(dict(level="info", line="copy", msg=f"overlay '{k}' dropped: the writer emptied its on-screen copy"))
        for sh in ep.storyboard.shots:
            for i, o in enumerate(sh.overlays):
                if not o.copy_ and any(f in o.data for f in COPY_FIELDS):
                    issues.append(dict(level="warn", line=sh.id,
                                       msg=f"overlays[{i}] ({o.tpl}) has on-screen text inside the storyboard; "
                                           f"move it to {ONSCREEN_FILE} (writer-owned) and reference it with copy:"))
        for k in sorted(set(ep.onscreen.items) - referenced):
            issues.append(dict(level="warn", line="copy", msg=f"{ONSCREEN_FILE}: item '{k}' is not used by any overlay"))
        types = {s.type for s in ep.storyboard.shots}
        issues.append(dict(level="info", line="-", msg=f"{len(ep.storyboard.shots)} shots, {len(types)} types: {sorted(types)}"))
    return issues
