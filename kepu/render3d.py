"""Host side of 3D rendering: shot spec + timing -> Blender job -> cached frame directory."""
from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path


from .cache import Ledger, Timer, code_version, h
from .overlays import OverlayRenderer
from .schemas import Shot
from .timeexpr import resolve_actions, resolve_camera

from .paths import blender as _blender      # KEPU_BLENDER > kepu.local.yaml > PATH > install dirs (V2 1.3)
KIT = Path(__file__).resolve().parent / "blender" / "kit.py"
SETS_DIR = KIT.parent / "sets"          # macro set builders (V2 module 3), loaded by kit.py
LIB = Path(__file__).resolve().parents[1] / "library"
QUALITY = {
    "style": dict(scale=0.5, samples=16),
    "preview": dict(scale=0.5, samples=12),
    "final": dict(scale=1.0, samples=40),
}


def kit_signature(set_name: str, prop_kinds: list[str]) -> str:
    """Granular code hash: module-level kit code + the dependency closure of the set builder and the prop builders
    this shot uses. Editing one builder (e.g. `glow_bar`) only invalidates shots that use it."""
    import ast
    src = KIT.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fnodes = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    funcs = {k: ast.get_source_segment(src, n) for k, n in fnodes.items()}
    names_in = lambda node: {x.id for x in ast.walk(node) if isinstance(x, ast.Name)} & funcs.keys()
    module_src, roots, prop_map = [], set(), {}
    for n in tree.body:
        if isinstance(n, ast.FunctionDef):
            continue
        tgt = n.targets[0].id if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) else None
        if tgt in ("SETS", "PROPS") and isinstance(n.value, ast.Call):
            if tgt == "PROPS":
                for kw in n.value.keywords:
                    prop_map[kw.arg] = names_in(kw.value)
            continue
        module_src.append(ast.get_source_segment(src, n))
        roots |= names_in(n)
    roots.add(f"set_{set_name}")
    ext = []
    if f"set_{set_name}" not in funcs:   # a set from the sets/ package: its sources + the kit helpers it calls (K.<name>)
        for f in sorted(SETS_DIR.glob("*.py")):
            t = f.read_text(encoding="utf-8")
            ext.append((f.name, t))
            roots |= {x.attr for x in ast.walk(ast.parse(t)) if isinstance(x, ast.Attribute)
                      and isinstance(x.value, ast.Name) and x.value.id == "K"} & funcs.keys()
    for k in prop_kinds:
        roots |= prop_map.get(k, set())
    seen, stack = set(), list(roots)
    while stack:
        f = stack.pop()
        if f in seen or f not in funcs:
            continue
        seen.add(f)
        stack.extend(names_in(fnodes[f]) - seen)
    return h(module_src, sorted((f, funcs[f]) for f in seen), ext) if ext else h(module_src, sorted((f, funcs[f]) for f in seen))


def load_style(name: str | None = None, overrides: dict | None = None) -> dict:
    """Resolved modeling style (V2 module 4); V1 preset names map through modeling_style.LEGACY."""
    from . import modeling_style
    return modeling_style.resolve(modeling_style.LEGACY.get(name, name) if name else None, overrides)


def resolve_cameras(shots: list[Shot]) -> list[dict]:
    """Continuous transitions inherit the previous shot's end pose as their start pose."""
    out, prev_end = [], None
    for sh in shots:
        c = sh.camera.model_dump()
        if c["start"] is None:
            if prev_end is None:
                raise ValueError(f"{sh.id}: camera.start missing and no previous shot")
            c["start"] = copy.deepcopy(prev_end)
        if sh.transition_in == "continuous" and prev_end is not None:
            c["start"] = copy.deepcopy(prev_end)
        if c["end"] is None:
            c["end"] = copy.deepcopy(c["start"])
        out.append(c)
        prev_end = c["end"]
    return out


def resolve_props(sh: Shot, ov: OverlayRenderer) -> list[dict]:
    props = []
    for p in sh.props:
        d = p.model_dump()
        prm = d["params"]
        for k, v in list(prm.items()):
            if isinstance(v, dict) and "tex" in v:   # {"tex": tpl, "data": {...}, "w":, "h":}
                prm[k] = ov.texture(v["tex"], v.get("data", {}), v.get("w", 1024), v.get("h", 1024))
        props.append(d)
    return props


def style_for_kit(style: dict) -> dict:
    """The part of a resolved style the Blender kit reads (and the 3D cache key sees): modeling_style.style_3d.
    Compose-only (post, typography) and QA-only keys stay out, so editing them never re-renders 3D."""
    from .modeling_style import style_3d
    if "lighting_atmosphere" not in style:      # a raw V1-style dict (tools, tests): pass the keys the kit reads
        return {k: style[k] for k in ("exposure", "world", "key_color", "rim_color", "curtain") if k in style}
    return style_3d(style)


def _contentify(o):
    """Replace texture paths by their pixel hash so template-code edits that don't change pixels keep shots cached."""
    if isinstance(o, dict):
        return {k: _contentify(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_contentify(v) for v in o]
    if isinstance(o, str) and o.lower().endswith(".png") and Path(o).exists():
        from .cache import file_hash
        return "png:" + file_hash(Path(o))
    return o


PROBE_W, PROBE_H = 1920, 1080          # probes always run in design space; consumers scale to their frame size
PROBE_SKIP_KINDS = {"empty"}            # no geometry -> nothing to keep clear
COLLIDE_SKIP_KINDS = {"empty"}


def collision_config(sh: Shot) -> dict:
    """What the probe's collision gate checks: every prop with geometry (collide: true) against each other and
    against the set's support surfaces; Shot.allow_intersect lists the legal overlaps."""
    return dict(bodies=[p.name for p in sh.props if p.collide and p.kind not in COLLIDE_SKIP_KINDS],
                allow=list(sh.allow_intersect), every=3)


def keepout_objects(sh: Shot) -> list[str]:
    """Objects designed overlays must stay clear of: 'auto' = every prop of the shot (main characters and all
    foreground props), 'none' = nothing, or an explicit list."""
    if sh.keepout == "none":
        return []
    if sh.keepout == "auto":
        return [p.name for p in sh.props if p.kind not in PROBE_SKIP_KINDS]
    return list(sh.keepout)


def _scene(sh: Shot, cam: dict, span: dict, tl: dict, style: dict, ov: OverlayRenderer, style_override=None) -> dict:
    """What the shot looks like and how it moves (shared by render and probe jobs)."""
    cam = resolve_camera(cam, span, tl)
    st = style_override if style_override is not None else style_for_kit(style)
    return dict(fps=tl["fps"], frames=span["frames"], set=sh.set, set_params=sh.set_params, props=resolve_props(sh, ov),
                actions=resolve_actions([a.model_dump() for a in sh.actions], span, tl), camera=cam,
                seed=int(h(sh.id), 16) % 1000, style=st)


def shot_job(sh: Shot, cam: dict, span: dict, tl: dict, style: dict, quality: str, ov: OverlayRenderer,
             base_w=1920, base_h=1080, only_frames=None, style_override: dict | None = None) -> tuple[dict, str]:
    """Render job + cache key. Only 3D-relevant style keys enter the job, so compose-only settings never invalidate
    3D renders; anchors/keepout lists are NOT part of it (they live in the probe job), so QA-only edits never
    invalidate rendered frames either."""
    q = QUALITY[quality]
    job = dict(width=int(base_w * q["scale"]), height=int(base_h * q["scale"]), samples=q["samples"],
               only_frames=only_frames or [], **_scene(sh, cam, span, tl, style, ov, style_override))
    return job, h(_contentify(job), kit_signature(sh.set, [p.kind for p in sh.props]))


def probe_job(sh: Shot, cam: dict, span: dict, tl: dict, style: dict, ov: OverlayRenderer) -> tuple[dict, str]:
    """Probe job: pose every frame, render nothing, report anchor points + keepout boxes (design space)."""
    boxes = keepout_objects(sh) + [a for a in sh.anchors if a not in keepout_objects(sh)]   # anchors: for leader clipping
    job = dict(probe=True, width=PROBE_W, height=PROBE_H, samples=1, anchors=list(sh.anchors),
               keepout=boxes, collision=collision_config(sh), **_scene(sh, cam, span, tl, style, ov))
    return job, h(_contentify(job), kit_signature(sh.set, [p.kind for p in sh.props]), "probe")


def _run_blender(job: dict, out: Path, sid: str, what: str):
    from .locks import PidLock
    with PidLock(out.with_name(out.name + ".lock"), f"{what} of {sid}"):    # two builds never write one directory
        return _run_blender_locked(job, out, sid, what)


def _run_blender_locked(job: dict, out: Path, sid: str, what: str):
    out.mkdir(parents=True, exist_ok=True)
    job["out_dir"] = str(out)
    jp = out / "job.json"
    jp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    with Timer() as t, open(out / "blender.log", "w", encoding="utf-8", errors="replace") as log:
        r = subprocess.run([_blender(), "-b", "--factory-startup", "-P", str(KIT), "--", str(jp)],
                           stdout=log, stderr=subprocess.STDOUT)
    if r.returncode != 0 or not (out / "DONE").exists():
        tail = (out / "blender.log").read_text(encoding="utf-8", errors="replace")[-3000:]
        raise RuntimeError(f"blender {what} failed for {sid}: " + tail)
    return t.secs


def render_shot(sh: Shot, cam: dict, span: dict, tl: dict, style: dict, quality: str, root: Path,
                ov: OverlayRenderer, ledger: Ledger, base_w=1920, base_h=1080, only_frames=None) -> Path:
    job, key = shot_job(sh, cam, span, tl, style, quality, ov, base_w, base_h, only_frames)
    out = root / quality / f"{sh.id}_{key}"
    if (out / "DONE").exists():
        ledger.log(f"render.{quality}", key, True, sh.id)
        return out
    secs = _run_blender(job, out, sh.id, "render")
    ledger.log(f"render.{quality}", key, False, sh.id, secs)
    return out


def render_shots(items: list[tuple], tl: dict, style: dict, quality: str, root: Path, ov: OverlayRenderer,
                 ledger: Ledger, workers: int = 2, base_w=1920, base_h=1080) -> dict[str, Path]:
    """Blender renders of several shots, `workers` Blender processes at a time (V2 5.1 --render-workers).
    items = [(shot, camera, span, only_frames)]. Jobs are built here in the calling thread (prop textures need the
    one Playwright page), then only the Blender subprocesses run in parallel; each output dir is PID-locked."""
    from concurrent.futures import ThreadPoolExecutor
    todo, out = [], {}
    for sh, cam, span, only in items:
        job, key = shot_job(sh, cam, span, tl, style, quality, ov, base_w, base_h, only)
        d = Path(root) / quality / f"{sh.id}_{key}"
        out[sh.id] = d
        if (d / "DONE").exists():
            ledger.log(f"render.{quality}", key, True, sh.id)
        else:
            todo.append((sh.id, job, key, d))
    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), len(todo) or 1))) as ex:
        secs = list(ex.map(lambda x: _run_blender(x[1], x[3], x[0], "render"), todo))
    for (sid, _, key, _), s_ in zip(todo, secs):
        ledger.log(f"render.{quality}", key, False, sid, s_)
    return out


def run_probes(shots: list[Shot], cams: list[dict], spans: dict, tl: dict, style: dict, root: Path,
               ov: OverlayRenderer, ledger: Ledger, workers: int = 4) -> dict[str, Path]:
    """Probe every Blender shot (cached; missing ones in parallel Blender processes). Web-engine shots have no
    3D scene and are not probed. -> {shot_id: probe dir}."""
    from concurrent.futures import ThreadPoolExecutor
    from .schemas import shot_engine
    todo, out = [], {}
    for sh, cam in zip(shots, cams):
        if shot_engine(sh) == "web":
            continue
        job, key = probe_job(sh, cam, spans[sh.id], tl, style, ov)
        d = Path(root) / f"{sh.id}_{key}"
        out[sh.id] = d
        if (d / "DONE").exists():
            ledger.log("probe", key, True, sh.id)
        else:
            todo.append((sh.id, job, key, d))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo) or 1))) as ex:
        secs = list(ex.map(lambda x: _run_blender(x[1], x[3], x[0], "probe"), todo))
    for (sid, _, key, _), s_ in zip(todo, secs):
        ledger.log("probe", key, False, sid, s_)
    return out


def load_probe(d: Path) -> dict:
    return json.loads((Path(d) / "probe.json").read_text(encoding="utf-8"))


def collision_report(probes: dict[str, Path], shots: list[Shot], tl: dict) -> dict:
    """{shots: {id: {pairs, placed, checked_frames}}, clips: [...]} with film times, for qa/collision.json."""
    spans = {s["id"]: s for s in tl["shots"]}
    out, clips = {}, []
    for sh in shots:
        if sh.id not in probes:
            continue
        c = load_probe(probes[sh.id]).get("collision")
        if not c:
            continue
        out[sh.id] = dict(checked_frames=c["checked_frames"], placed=c["placed"], pairs=c["pairs"])
        for k in c["clips"]:
            clips.append(dict(shot=sh.id, film_t=round(spans[sh.id]["t0"] + k["t"], 3), **k))
    return dict(shots=out, clips=clips)


def keepout_boxes_1080(probes: dict[str, Path], shots: list[Shot]) -> dict:
    """{shot: {obj: [[x0,y0,x1,y1] | None per frame]}} in 1920x1080 pixels, for the keepout objects only."""
    out = {}
    for sh in shots:
        if sh.id not in probes:
            continue
        pr = load_probe(probes[sh.id])
        k = 1920.0 / pr["size"][0]
        want = set(keepout_objects(sh))
        boxes = {n: [[round(v * k, 1) for v in b] if b else None for b in bx] for n, bx in pr["keepout"].items() if n in want}
        if boxes:
            out[sh.id] = boxes
    return out
