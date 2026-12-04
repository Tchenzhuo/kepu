"""kepu CLI.

  python -m kepu build episodes/<slug> [--until lint|tts|timeline|style|render|compose|qa] [--quality preview|final]
                                       [--allow-draft] [--only s03,s04] [--soft-gates] [--allow-manual-copy]
                                       [--style <modeling style id>]
  python -m kepu style-board episodes/<slug> [--styles a,b,c,d] [--shots s05,s06,s08,s04] [--at 0.62]
  python -m kepu styles                     list the modeling styles in library/modeling_styles
  python -m kepu storyboard-draft episodes/<slug>      -> 05_storyboard.draft.yaml (never overwrites the storyboard)
  python -m kepu setup-asr [--download] [--mirror] [--model-dir DIR]   check / fetch the Whisper listen-back model
  python -m kepu draft  episodes/<slug> [--targets facts,treatment,script] [--feedback ...] [--no-sandbox] [--dry-run]
  python -m kepu polish episodes/<slug> --feedback "<the user's words>" [--targets script,onscreen] [--no-sandbox]
Stages are cached by content hash; re-running after an edit only redoes what changed.
draft / polish hand ALL copy work to the agy writer (tools/agy_scriptwriter.py, WRITER_POLICY.md); agy runs in
its --sandbox unless --no-sandbox is given.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .paths import pil_font
from PIL import Image, ImageDraw, ImageFont

from .cache import Ledger
from .episode import Episode, lint_script
from .overlays import OverlayRenderer
from . import modeling_style
from .render3d import resolve_cameras
from .timeline import build_timeline
from .tts import synth_lines

STAGES = ["lint", "tts", "timeline", "style", "probe", "render", "compose", "qa"]
# tool contract: exit codes (a gate that could not run is NOT a pass)
EXIT = dict(ok=0, build=1, lint=2, asr=3, readcheck=4, master=5, qa=6, nocheck=7, collision=8, treatment=9)


class GateFailure(Exception):
    def __init__(self, gate: str, msg: str):
        super().__init__(f"[{gate}] {msg}")
        self.gate, self.code = gate, EXIT.get(gate, EXIT["qa"])


def gate(name: str, ok: bool, msg: str, soft: bool, record: dict):
    """Blocks the build (GateFailure -> exit code) unless --soft-gates, in which case the failure is recorded."""
    record[name] = dict(ok=bool(ok), msg=msg)
    if ok:
        return
    if soft:
        print(f"  !! GATE {name} FAILED (soft): {msg}")
        return
    raise GateFailure(name, msg)
GATES = {"preview": ["G1", "G2"], "final": ["G1", "G2", "G3", "G4"]}


def check_gates(ep: Episode, quality: str, allow_draft: bool) -> list[str]:
    missing = [g for g in GATES.get(quality, []) if ep.approvals.get(g, {}).get("status") != "approved"]
    if missing and not allow_draft:
        sys.exit(f"gate(s) not approved for {quality}: {missing} -> edit 00_approvals.yaml or pass --allow-draft")
    return missing


def _nudge_rate(rate: str, delta: int) -> str:
    v = int(str(rate).rstrip("%") or 0) + delta
    return f"{v:+d}%"


def asr_gate(ep: Episode, tts: dict, L: Ledger, soft: bool, gates: dict) -> dict:
    """Listen back to every TTS clip (faster-whisper). Failing lines get one automatic re-synthesis with the rate
    slowed by 4 %; still failing -> exit 3. No local model -> 'cannot check' (exit 7, not a pass)."""
    from .asr_check import AsrUnavailable, check_lines
    print("== asr")
    lines = ep.script.all_lines()
    cache = ep.root / ".cache" / "asr"
    try:
        res = check_lines(lines, tts, cache, L)
        bad = [r["id"] for r in res if not r["ok"]]
        retried = {}
        if bad:
            retried = {lid: dict(rate=_nudge_rate(ep.brief.voice.rate, -4)) for lid in bad}
            print(f"  re-synthesising {bad} at {retried[bad[0]]['rate']}")
            tts2 = synth_lines(lines, ep.brief.voice, ep.root / "03_tts", L, overrides=retried)
            res2 = {r["id"]: r for r in check_lines([l for l in lines if l.id in retried], tts2, cache, L)}
            for lid in bad:
                if res2[lid]["ok"]:
                    tts[lid] = tts2[lid]
            res = [res2.get(r["id"], r) if r["id"] in retried else r for r in res]
            bad = [r["id"] for r in res if not r["ok"]]
        for r in res:
            print(f"  {'OK ' if r['ok'] else 'BAD'} {r['id']} sim {r['similarity']:.3f} {'; '.join(r['reasons'])}")
        ep.path("qa", "asr.json").write_text(json.dumps(dict(results=res, resynthesised=retried), ensure_ascii=False, indent=1),
                                             encoding="utf-8")
        gate("asr", not bad, f"{len(bad)} line(s) do not sound like the script: {bad}", soft, gates)
    except AsrUnavailable as e:
        ep.path("qa", "asr.json").write_text(json.dumps(dict(unavailable=str(e)), ensure_ascii=False, indent=1), encoding="utf-8")
        gate("nocheck", False, f"ASR listen-back could not run: {e}", soft, gates)
    return tts


def style_sheet(paths: list[tuple[str, str, Path]], out: Path):
    ims = [(sid, typ, Image.open(p)) for sid, typ, p in paths]
    w, hgt = ims[0][2].size
    cols = 4 if len(ims) > 6 else 3
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * w, rows * hgt), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    f = pil_font(18)
    for k, (sid, typ, im) in enumerate(ims):
        x, y = (k % cols) * w, (k // cols) * hgt
        sheet.paste(im, (x, y))
        d.rectangle([x, y, x + 260, y + 24], fill=(0, 0, 0))
        d.text((x + 4, y + 2), f"{sid}  {typ}", fill=(255, 220, 0), font=f)
    sheet.save(out, quality=90)


def provenance_report(ep: Episode, allow_manual: bool) -> dict:
    """Is the copy on disk what the agy writer wrote? Warnings only (recorded in qa/provenance.json and the QA
    report); --allow-manual-copy acknowledges drift/unsigned files."""
    from .provenance import check, problems
    rep = check(ep.root)
    bad = problems(rep)
    out = dict(files=rep, problems=bad, acknowledged=bool(allow_manual and bad))
    ep.path("qa", "provenance.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("== writer provenance")
    for name, r in rep.items():
        print(f"  {r['status']:8s} {name}")
    if bad and not allow_manual:
        print("  !! WARNING copy not signed by the agy writer: " + "; ".join(bad) +
              " -> revise through `python -m kepu polish`, or pass --allow-manual-copy to acknowledge")
    return out


def build(ep_dir: Path, until: str, quality: str, allow_draft: bool, only: list[str] | None, style_at=(0.62,),
          soft_gates: bool = False, allow_manual_copy: bool = False, style_override: str | None = None,
          render_workers: int = 2, web_workers: int = 3):
    """One build per episode at a time: `<episode>/.build.lock` holds the PID (V2 5.1)."""
    from .locks import PidLock
    with PidLock(Path(ep_dir).resolve() / ".build.lock", f"episode {Path(ep_dir).name}"):
        return _build(ep_dir, until, quality, allow_draft, only, style_at, soft_gates, allow_manual_copy, style_override,
                      render_workers, web_workers)


def _build(ep_dir: Path, until: str, quality: str, allow_draft: bool, only: list[str] | None, style_at=(0.62,),
           soft_gates: bool = False, allow_manual_copy: bool = False, style_override: str | None = None,
           render_workers: int = 2, web_workers: int = 3):
    t_start = time.time()
    ep = Episode(ep_dir)
    L = Ledger()
    gates: dict = {}
    style, ep.variant = modeling_style.for_episode(ep.brief, style_override)   # V2 module 4
    print(f"== modeling style {style['id']} ({style['name']}, {style['hash'][:10]})"
          + (f"  -> test build, outputs in variants/{ep.variant}/" if ep.variant else ""))
    print(f"== lint")
    issues = lint_script(ep)
    for i in issues:
        print(f"  {i['level']:5s} {i['line']}: {i['msg']}")
    errs = [i for i in issues if i["level"] == "error"]
    ep.path("qa", "lint.json").write_text(json.dumps(issues, ensure_ascii=False, indent=1), encoding="utf-8")
    gate("lint", not errs, f"{len(errs)} lint error(s)", False, gates)      # lint is never soft
    provenance_report(ep, allow_manual_copy)
    from .treatment import check_episode                                   # V2 7.1: director's treatment first
    tprob = check_episode(ep.root)
    print("== treatment " + ("ok" if not tprob else "INCOMPLETE"))
    for p_ in tprob:
        print(f"  !! {p_}")
    ep.path("qa", "treatment.json").write_text(json.dumps(dict(problems=tprob), ensure_ascii=False, indent=1), encoding="utf-8")
    gate("treatment", not tprob, f"01.5_treatment.md incomplete: {tprob}", soft_gates, gates)
    if until == "lint":
        return
    draft = check_gates(ep, quality, allow_draft)
    if draft:
        print(f"  !! rendering with UNAPPROVED gates {draft} (--allow-draft)")
    print("== tts")
    tts = synth_lines(ep.script.all_lines(), ep.brief.voice, ep.root / "03_tts", L)
    if until == "tts":
        return
    tts = asr_gate(ep, tts, L, soft_gates, gates)
    print("== timeline")
    tl = build_timeline(ep.script, ep.storyboard, tts, ep.brief.fps)
    (ep.root / "04_timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
    for s in tl["shots"]:
        print(f"  {s['id']}: {s['t0']:6.2f} -> {s['t1']:6.2f}  ({s['frames']} f)  {s['lines']}")
    print(f"  duration {tl['duration']} s")
    ov = OverlayRenderer(ep.root / ".cache" / "overlays", L, style["typography_2d"])
    cams = resolve_cameras(ep.storyboard.shots)
    spans = {s["id"]: s for s in tl["shots"]}
    rroot = ep.root / "07_render"
    try:
        # ---- text gates on the overlay plan: no 3D render needed, so they block before anything is rendered
        print("== readcheck")
        from .compose import overlay_specs
        from . import readcheck
        plan_o = overlay_specs(ep, tl, ov)
        narr = [(l["t0"], l["t1"], l["text"]) for l in tl["lines"]]
        rows = readcheck.check(plan_o["specs"], tl["fps"], sum(s["frames"] for s in tl["shots"]), narr)
        ep.path("qa", "readcheck.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        for r in rows:
            print(f"  {r['status'].upper():4s} {r['id']:26s} visible {r['visible_s']:5.2f}s / needs {r['required_s']:5.2f}s  {r['binding_text'][:36]}")
        bad = readcheck.failures(rows)
        gate("readcheck", not bad, f"{len(bad)} text block(s) not readable long enough: {[r['id'] for r in bad]}", soft_gates, gates)
        if until == "timeline":
            return
        if until == "style":
            print("== style frames (G3)")
            from .render3d import render_shots
            from .render_web import render_web_shot
            from .schemas import shot_engine
            items, fsel = [], {}
            for sh, cam in zip(ep.storyboard.shots, cams):
                if only and sh.id not in only:
                    continue
                sp = spans[sh.id]
                fsel[sh.id] = [max(1, min(sp["frames"], int(sp["frames"] * u))) for u in style_at]
                if shot_engine(sh) == "blender":
                    items.append((sh, cam, sp, fsel[sh.id]))
            dirs_s = render_shots(items, tl, style, "style", rroot, ov, L, render_workers)
            outs = []
            for sh in ep.storyboard.shots:
                if sh.id not in fsel:
                    continue
                d = dirs_s.get(sh.id) or render_web_shot(sh, spans[sh.id], tl, style, "style", rroot, L, web_workers,
                                                         only_frames=fsel[sh.id])
                outs += [(f"{sh.id}@{u:.2f}", sh.type, d / f"f_{f:05d}.jpg") for u, f in zip(style_at, fsel[sh.id])]
            sheet = ep.path("qa", "style_frames.jpg")
            style_sheet(outs, sheet)
            print(f"  -> {sheet}")
            return
        # ---- probes: pose every frame without rendering -> anchor points + keepout boxes; keepout gate before render
        print("== probe")
        from .qa import overlay_keepout
        from .render3d import keepout_boxes_1080, run_probes
        probes = run_probes(ep.storyboard.shots, cams, spans, tl, style, ep.root / ".cache" / "probe", ov, L)
        boxes = keepout_boxes_1080(probes, ep.storyboard.shots)
        ko = overlay_keepout(plan_o["layout"], boxes, tl["shots"], tl["fps"])
        ep.path("qa", "keepout.json").write_text(json.dumps(dict(objects={k: sorted(v) for k, v in boxes.items()}, hits=ko),
                                                            ensure_ascii=False, indent=1), encoding="utf-8")
        for k_ in ko:
            print(f"  HIT {k_['shot']} {k_['tpl']} covers {k_['obj']} ({k_['overlap']:.0%} of the overlay at {k_['t']} s)")
        print(f"  {sum(len(v) for v in boxes.values())} protected objects in {len(boxes)} shots, {len(ko)} hit(s)")
        gate("keepout", not ko, f"{len(ko)} overlay(s) cover protected 3D objects", soft_gates, gates)
        from .render3d import collision_report
        coll = collision_report(probes, ep.storyboard.shots, tl)
        ep.path("qa", "collision.json").write_text(json.dumps(coll, ensure_ascii=False, indent=1), encoding="utf-8")
        npairs = 0
        for sid, r in coll["shots"].items():
            for pair, v in r["pairs"].items():
                npairs += 1
                print(f"  CLIP {sid} {pair}: {v['frames']} frame(s) {v['first_t']:.2f}-{v['last_t']:.2f} s, "
                      f"{v['max_penetration_mm']} mm, {v['max_faces']} faces -> {v['fix']}")
        nplaced = sum(len(r["placed"]) for r in coll["shots"].values())
        print(f"  collision: {sum(r['checked_frames'] for r in coll['shots'].values())} frames checked, "
              f"{nplaced} prop(s) placed, {npairs} clipping pair(s)")
        gate("collision", not coll["clips"], f"{npairs} 3D clipping pair(s), see qa/collision.json", soft_gates, gates)
        if until == "probe":
            return
        from .render3d import render_shots
        from .render_web import render_web_shot
        from .schemas import shot_engine
        eng = {sh.id: shot_engine(sh) for sh in ep.storyboard.shots}
        print(f"== render ({quality}; blender x{render_workers}, web x{web_workers}): "
              + ", ".join(f"{k}={v}" for k, v in eng.items()))
        sel = [(sh, cam) for sh, cam in zip(ep.storyboard.shots, cams) if not only or sh.id in only]
        dirs = render_shots([(sh, cam, spans[sh.id], None) for sh, cam in sel if eng[sh.id] == "blender"], tl, style,
                            quality, rroot, ov, L, render_workers)
        for sh, _ in sel:
            if eng[sh.id] == "web":
                dirs[sh.id] = render_web_shot(sh, spans[sh.id], tl, style, quality, rroot, L, web_workers)
        dirs = {sh.id: dirs[sh.id] for sh, _ in sel}             # storyboard order
        if until == "render" or only:
            return
        from .compose import compose
        print("== compose")
        out = compose(ep, tl, dirs, style, ov, L, quality, probes)
        if until == "compose":
            return
        from .qa import run_qa
        print("== qa")
        rep = run_qa(ep, tl, out, quality, style)
        from .qa import MASTER_CHECKS
        failed = [k for k, v in rep["summary"]["checks"].items() if not v]
        rep["build"] = dict(cache=L.summary(), wall_s=round(time.time() - t_start, 1), draft_gates=draft, gates=gates)
        ep.path("qa", f"qa_report_{quality}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(rep["summary"], ensure_ascii=False, indent=1))
        m_fail = [k for k in failed if k in MASTER_CHECKS]
        gate("master", not m_fail, f"mastering gates failed: {m_fail}", soft_gates, gates)
        q_fail = [k for k in failed if k not in MASTER_CHECKS]
        gate("qa", not q_fail, f"QA checks failed: {q_fail}", soft_gates, gates)
        rep["build"]["gates"] = gates
        ep.path("qa", f"qa_report_{quality}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        ov.close()
        ep.path("qa", "last_build_ledger.json").write_text(json.dumps(dict(events=L.events, summary=L.summary()), ensure_ascii=False, indent=1), encoding="utf-8")


def run_writer(a) -> int:
    """`kepu draft` / `kepu polish` -> tools/agy_scriptwriter.py (the only path by which copy is written)."""
    import importlib.util
    tool = Path(__file__).resolve().parents[1] / "tools" / "agy_scriptwriter.py"
    spec = importlib.util.spec_from_file_location("agy_scriptwriter", tool)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    argv = [a.episode, "--targets", a.targets]
    for flag, val in (("--feedback", a.feedback), ("--feedback-file", a.feedback_file), ("--workspace", a.workspace)):
        if val:
            argv += [flag, val]
    argv += ["--no-sandbox"] if a.no_sandbox else ["--sandbox"]
    if a.dry_run:
        argv.append("--dry-run")
    return mod.main(argv)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):      # logs are UTF-8 even when redirected on a GBK console (e.g. "cm²")
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser("kepu")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("episode")
    b.add_argument("--until", choices=STAGES, default="qa")
    b.add_argument("--quality", choices=["preview", "final"], default="preview")
    b.add_argument("--allow-draft", action="store_true")
    b.add_argument("--only", default="")
    b.add_argument("--soft-gates", action="store_true", help="record gate failures instead of stopping (development only)")
    b.add_argument("--style-at", default="0.62", help="G3 style frames: comma list of positions within each shot (0..1)")
    b.add_argument("--allow-manual-copy", action="store_true",
                   help="acknowledge copy files that were not written by the agy writer (recorded in the QA report)")
    b.add_argument("--style", default=None, help="swap the modeling style for a test build (outputs in variants/<id>/)")
    b.add_argument("--render-workers", type=int, default=2, help="Blender shots rendered in parallel (V2 5.1)")
    b.add_argument("--web-workers", type=int, default=3, help="browser processes per web-engine shot (3..6)")
    sb = sub.add_parser("style-board", help="render the same shots in every modeling style -> qa/modeling_style_board.jpg")
    sb.add_argument("episode")
    sb.add_argument("--styles", default="")
    sb.add_argument("--shots", default="")
    sb.add_argument("--at", type=float, default=0.62)
    sub.add_parser("styles", help="list the modeling styles")
    sd = sub.add_parser("storyboard-draft", help="draft 05_storyboard.draft.yaml from brief, treatment, script, timeline and style")
    sd.add_argument("episode")
    sa = sub.add_parser("setup-asr", help="check (and with --download fetch) the faster-whisper listen-back model")
    sa.add_argument("--download", action="store_true", help="download the model if it is missing (about 480 MB)")
    sa.add_argument("--mirror", action="store_true", help="download through https://hf-mirror.com")
    sa.add_argument("--model-dir", default=None, help="use / download into this folder instead of the HF cache")
    for name, targets, help_ in (("draft", "facts,treatment,script", "first draft of facts, treatment and narration by agy"),
                                 ("polish", "script,onscreen", "revise copy by agy from the user's feedback")):
        w = sub.add_parser(name, help=help_)
        w.add_argument("episode")
        w.add_argument("--targets", default=targets)
        w.add_argument("--feedback", default=None)
        w.add_argument("--feedback-file", default=None)
        w.add_argument("--no-sandbox", action="store_true", help="run agy without its --sandbox (not recommended)")
        w.add_argument("--dry-run", action="store_true")
        w.add_argument("--workspace", default=None)
    a = ap.parse_args(argv)
    if a.cmd in ("draft", "polish"):
        if a.cmd == "polish" and not (a.feedback or a.feedback_file):
            ap.error("polish needs the user's feedback: --feedback or --feedback-file")
        sys.exit(run_writer(a))
    if a.cmd == "styles":
        for sid in modeling_style.available():
            st = modeling_style.load(sid)
            print(f"{sid:26s} {st.name}  -  {st.description}")
        return
    if a.cmd == "storyboard-draft":
        from .storyboard_draft import write_draft
        out, rep = write_draft(Path(a.episode))
        print(f"-> {out}")
        print(f"-> {rep}")
        return
    if a.cmd == "setup-asr":
        from .asr_check import setup_asr
        sys.exit(setup_asr(a.download, a.mirror, a.model_dir))
    if a.cmd == "style-board":
        from .style_board import build_board
        build_board(Path(a.episode), [s for s in a.styles.split(",") if s] or None, [s for s in a.shots.split(",") if s] or None, a.at)
        return
    if a.cmd == "build":
        if a.style and a.style not in modeling_style.available() and a.style not in modeling_style.LEGACY:
            ap.error(f"--style: unknown modeling style '{a.style}' (have {modeling_style.available()})")
        try:
            build(Path(a.episode), a.until, a.quality, a.allow_draft, [s for s in a.only.split(",") if s] or None,
                  tuple(float(x) for x in a.style_at.split(",")), a.soft_gates, a.allow_manual_copy, a.style,
                  max(1, a.render_workers), max(1, min(6, a.web_workers)))
        except GateFailure as e:
            print("BUILD BLOCKED " + str(e), file=sys.stderr)
            sys.exit(e.code)
        except Exception as e:
            from .locks import LockError
            if isinstance(e, LockError):
                print("BUILD BLOCKED [lock] " + str(e), file=sys.stderr)
                sys.exit(EXIT["build"])
            raise


if __name__ == "__main__":
    main()
