"""Modeling-style board (V2 module 4.3): the same shots rendered in every modeling style, each with its own
typography composited on top -> qa/modeling_style_board.jpg (rows = styles, columns = shots).

    python -m kepu style-board episodes/<slug> [--styles a,b,c,d] [--shots s05,s06,s08,s04] [--at 0.62]

Frames come from the normal 3D render cache at `style` quality (one frame per shot and style), so re-running the
board after an unrelated edit is free, and a style that is already the episode's look reuses its style frames.
Needs 04_timeline.json (any earlier `kepu build` up to the timeline stage)."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from . import modeling_style
from .cache import Ledger
from .compose import overlay_specs
from .episode import Episode
from .overlays import OverlayRenderer
from .paths import pil_font
from .render3d import render_shot, resolve_cameras

DEFAULT_SHOTS = ["s04", "s05", "s06h", "s08"]   # data prop, character, macro hall, micro lattice
HEAD_W, HEAD_H = 300, 46


def composite(frame: Image.Image, specs: list[dict], film_t: float) -> Image.Image:
    """Overlays visible at film_t (full opacity: the board shows the typography, not the fades)."""
    im = frame.convert("RGBA")
    k = im.size[0] / 1920.0
    for s_ in specs:
        if s_["t0"] <= film_t <= s_["t1"]:
            ov = Image.open(s_["png"]).convert("RGBA")
            if k != 1.0:
                ov = ov.resize((max(1, round(ov.size[0] * k)), max(1, round(ov.size[1] * k))), Image.LANCZOS)
            im.alpha_composite(ov, (round(s_["x"] * k), round(s_["y"] * k)))
    return im.convert("RGB")


def style_frames(ep: Episode, tl: dict, style_id: str, shots: list[str], at: float, quality: str, L: Ledger) -> list[tuple[str, Image.Image]]:
    style, _ = modeling_style.for_episode(ep.brief, style_id)
    ov = OverlayRenderer(ep.root / ".cache" / "overlays", L, style["typography_2d"])
    try:
        specs = overlay_specs(ep, tl, ov)["specs"]
        cams = dict(zip([s.id for s in ep.storyboard.shots], resolve_cameras(ep.storyboard.shots)))
        spans = {s["id"]: s for s in tl["shots"]}
        out = []
        for sid in shots:
            sh = next(s for s in ep.storyboard.shots if s.id == sid)
            sp = spans[sid]
            f = max(1, min(sp["frames"], int(sp["frames"] * at)))
            d = render_shot(sh, cams[sid], sp, tl, style, quality, ep.root / "07_render", ov, L, only_frames=[f])
            film_t = sp["t0"] + (f - 1) / tl["fps"]
            out.append((f"{sid} · {sh.type}", composite(Image.open(d / f"f_{f:05d}.jpg"), specs, film_t)))
        return out
    finally:
        ov.close()


def build_board(ep_dir: Path, styles: list[str] | None = None, shots: list[str] | None = None, at: float = 0.62,
                quality: str = "style", out: Path | None = None) -> Path:
    ep = Episode(ep_dir)
    tlp = ep.root / "04_timeline.json"
    if not tlp.exists():
        raise SystemExit(f"{tlp} missing: run `python -m kepu build {ep_dir} --until timeline` first")
    tl = json.loads(tlp.read_text(encoding="utf-8"))
    styles = styles or modeling_style.available()
    shots = shots or [s for s in DEFAULT_SHOTS if any(x.id == s for x in ep.storyboard.shots)]
    L = Ledger()
    rows = []
    for sid in styles:
        print(f"== style {sid}")
        rows.append((modeling_style.load(sid), style_frames(ep, tl, sid, shots, at, quality, L)))
    cw, ch = rows[0][1][0][1].size
    board = Image.new("RGB", (HEAD_W + cw * len(shots), HEAD_H + ch * len(rows)), (16, 16, 18))
    d = ImageDraw.Draw(board)
    f_big, f_small = pil_font(30, "sans_bold"), pil_font(20)
    for c, (label, _) in enumerate(rows[0][1]):
        d.text((HEAD_W + c * cw + 14, 10), label, fill=(235, 235, 235), font=f_small)
    for r, (st, cells) in enumerate(rows):
        y = HEAD_H + r * ch
        d.text((16, y + 18), st.name, fill=(255, 214, 120), font=f_big)
        d.text((16, y + 62), st.id, fill=(190, 190, 190), font=f_small)
        for k, line in enumerate(_wrap(st.description, 13)):
            d.text((16, y + 100 + k * 28), line, fill=(150, 150, 150), font=f_small)
        for c, (_, im) in enumerate(cells):
            board.paste(im, (HEAD_W + c * cw, y))
    out = out or ep.path("qa", "modeling_style_board.jpg")
    board.save(out, quality=88)
    print(f"  -> {out}  ({len(rows)} styles x {len(shots)} shots, {L.summary().get(f'render.{quality}', {})})")
    return out


def _wrap(text: str, n: int) -> list[str]:
    return [text[i:i + n] for i in range(0, len(text), n)][:8]
