"""Render one still per macro set (V2 module 3) from its canonical camera and tile them into a board.

  python tools/set_board.py [--quality preview|final] [--out qa/macro_set_board.jpg] [--sets a,b]

Uses the normal render path (render3d.render_shot, cached in .cache/set_board/), so a board is also a smoke test
that every set builds in headless Blender."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from kepu.cache import Ledger  # noqa: E402
from kepu.overlays import OverlayRenderer  # noqa: E402
from kepu.paths import pil_font  # noqa: E402
from kepu.render3d import load_style, render_shot, resolve_cameras  # noqa: E402
from kepu.schemas import Shot  # noqa: E402

CANON = {   # set -> (shot type, camera)  canonical establishing views
    "winter_city_wide": ("ESTAB_WIDE", dict(start=dict(pos=[1.6, -9.5, 2.3], look_at=[0.0, 40.0, 5.0], lens=24), fstop=8.0)),
    "grand_library_lab": ("ARCH_HALL", dict(start=dict(pos=[0.3, -7.5, 2.6], look_at=[0.0, 10.0, 3.6], lens=20), fstop=8.0)),
    "nordic_ice_landscape": ("ESTAB_WIDE", dict(start=dict(pos=[0.0, -8.0, 1.7], look_at=[0.0, 80.0, 2.5], lens=24), fstop=11.0)),
    "museum_diorama_hall": ("ENV_AERIAL", dict(start=dict(pos=[0.0, -9.0, 5.5], look_at=[0.0, 10.0, 0.8], lens=26), fstop=8.0)),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quality", default="preview", choices=["style", "preview", "final"])
    ap.add_argument("--out", default=str(ROOT / "qa" / "macro_set_board.jpg"))
    ap.add_argument("--sets", default=",".join(CANON))
    ap.add_argument("--style", default=None, help="modeling style id (library/modeling_styles); default: none (raw sets)")
    a = ap.parse_args()
    names = [s for s in a.sets.split(",") if s]
    L = Ledger()
    style = load_style(a.style) if a.style else {}
    ov = OverlayRenderer(ROOT / ".cache" / "set_board" / "overlays", L)
    tiles = []
    try:
        for n in names:
            typ, cam = CANON[n]
            sh = Shot(id=f"board_{n}", type=typ, set=n, lines=[], camera=cam, min_dur=1.0)
            c = resolve_cameras([sh])[0]
            span = dict(id=sh.id, t0=0.0, t1=1.0, f0=0, f1=30, frames=30)
            tl = dict(fps=30, shots=[span], lines=[], words={})
            d = render_shot(sh, c, span, tl, style, a.quality, ROOT / ".cache" / "set_board", ov, L, only_frames=[1])
            tiles.append((n, typ, Image.open(d / "f_00001.jpg").convert("RGB")))
    finally:
        ov.close()
    w, h = tiles[0][2].size
    cols = 2
    rows = (len(tiles) + cols - 1) // cols
    board = Image.new("RGB", (cols * w, rows * h), (16, 16, 16))
    dr = ImageDraw.Draw(board)
    f = pil_font(max(14, h // 28), "sans_bold")
    for k, (n, typ, im) in enumerate(tiles):
        x, y = (k % cols) * w, (k // cols) * h
        board.paste(im, (x, y))
        dr.rectangle([x, y, x + int(w * 0.45), y + h // 18], fill=(0, 0, 0))
        dr.text((x + 8, y + 4), f"{n}  ·  {typ}", fill=(255, 220, 0), font=f)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    board.save(out, quality=90)
    print(out)


if __name__ == "__main__":
    main()
