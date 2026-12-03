"""Reading-time gate (module 6.3): every piece of on-screen text a viewer is meant to read must stay fully
visible, continuously, for at least

    CJK chars / 4.5  +  other non-whitespace chars / 15  +  1.5 s      (and never less than 1.8 s)

* "Fully visible" = the overlay has finished fading in (alpha >= 0.9) and its box lies entirely inside the
  frame; text cropped by the frame edge never counts as visible.
* Exempt: subtitles (narration-synced: their hold is set by the voice, as in the reference readcheck) and
  overlays marked `pass: true` (decorative / passing text). Text baked into 3D textures (paper layout, dial
  numbers) is set dressing and not checked here.
* Runs on the overlay plan alone (no rendering), so it blocks a build before any 3D frame is made.
"""
from __future__ import annotations

import re

CJK_CPS, LATIN_CPS, PAD, MIN_S = 4.5, 15.0, 1.5, 1.8
VISIBLE_ALPHA = 0.9
EXEMPT_TPL = {"subtitle"}
READABLE = {   # template -> data fields that are separate text blocks for the reader
    "plate": ["title", "sub"],
    "person_label": ["name", "role"],
    "credit": ["text"],
    "keycard": ["kicker", "text", "src"],
    "readout": ["label", "value", "note"],
    "title": ["kicker", "text"],
    "stamp": ["text"],
    "logo": ["name"],
    "endcard": ["brand", "title", "refs", "credits"],
    "translation_card": ["text", "src"],
}
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def required_seconds(text: str) -> float:
    cjk = len(_CJK.findall(text))
    other = len(re.sub(r"\s", "", text)) - cjk
    return round(max(MIN_S, cjk / CJK_CPS + other / LATIN_CPS + PAD), 3)


def text_blocks(tpl: str, data: dict) -> list[str]:
    out = []
    for f in READABLE.get(tpl, ["text"]):
        v = data.get(f)
        if isinstance(v, (list, tuple)):
            out += [str(x) for x in v if str(x).strip()]
        elif v is not None and str(v).strip():
            out.append(str(v))
    return out


def visible_seconds(t0: float, t1: float, fin: float, fout: float, fps: int, total_frames: int) -> float:
    """Longest continuous run of rendered frames on which the layer's alpha is >= VISIBLE_ALPHA."""
    best = run = 0
    for g in range(max(0, int(t0 * fps) - 1), min(total_frames, int(t1 * fps) + 2)):
        t = g / fps
        a = 0.0 if t < t0 or t > t1 else min(1.0, (t - t0) / fin, (t1 - t) / fout)
        run = run + 1 if a >= VISIBLE_ALPHA else 0
        best = max(best, run)
    return best / fps


def inside_frame(box, W=1920, H=1080) -> bool:
    x, y, w, h = box
    return x >= 0 and y >= 0 and x + w <= W and y + h <= H


def check(specs: list[dict], fps: int, total_frames: int) -> list[dict]:
    """One row per overlay with readable text: required vs visible seconds and the verdict."""
    rows = []
    for i, s in enumerate(specs):
        if s["tpl"] in EXEMPT_TPL:
            continue
        blocks = text_blocks(s["tpl"], s.get("data", {}))
        if not blocks:
            continue
        need = max(required_seconds(b) for b in blocks)
        worst = max(blocks, key=required_seconds)
        vis = visible_seconds(s["t0"], s["t1"], s["fin"], s["fout"], fps, total_frames) if inside_frame(s["box"]) else 0.0
        status = "pass" if s.get("pass_") else ("ok" if vis + 1e-6 >= need else "bad")
        rows.append(dict(id=f"{s['shot'] or 'film'}:{s['tpl']}#{i}", tpl=s["tpl"], shot=s["shot"], status=status,
                         visible_s=round(vis, 2), required_s=need, short_by=round(max(0.0, need - vis), 2),
                         binding_text=worst, cropped=not inside_frame(s["box"]), t0=round(s["t0"], 2), t1=round(s["t1"], 2)))
    return rows


def failures(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["status"] == "bad"]
