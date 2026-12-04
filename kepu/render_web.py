"""Web render engine (V2 module 5.1): 2D shots (title / end cards, archive frames, maps, flat documents and charts)
rendered as deterministic HTML/Canvas animations in headless Chromium instead of Blender.

Every template is a full page that exposes `window.render(t)` (t = shot-relative seconds) and draws a frame purely
from t, so any frame can be rendered alone and in any order. Frames are split into contiguous chunks rendered by
`workers` separate processes (each with its own browser) and written as out_dir/f_00001.jpg ... - the same frame
directory format as render3d, so compose/segment consume both engines alike. Output dirs live in
07_render/<quality>/<shot>_<key>/ next to the Blender ones and are keyed by template code + data + style + timing.

Templates read the modeling style through CSS variables (overlays.css_root + a palette block), so the 2D shots
switch look with `--style` like the 3D ones.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import paths
from .cache import Ledger, h
from .overlays import FONT_FACES, FONT_ORIGIN, css_root

QUALITY = {"style": dict(scale=0.5), "preview": dict(scale=0.5), "final": dict(scale=1.0)}
DEFAULT_WORKERS = 3


def _rgb(c) -> str:
    return "rgb(" + ",".join(str(int(max(0, min(1, v)) ** (1 / 2.2) * 255)) for v in c[:3]) + ")"


def palette_css(style: dict) -> str:
    """Style palette (linear RGB in style.yaml) -> sRGB CSS variables for the web templates."""
    pal = (style.get("material") or {}).get("palette") or {}
    keys = ("bg_deep", "surface_primary", "surface_secondary", "accent_warm", "accent_cool")
    v = {f"--pal-{k.replace('_', '-')}": _rgb(pal[k]) for k in keys if k in pal}
    return ":root{" + "".join(f"{k}:{x};" for k, x in v.items()) + "}"


# ----------------------------------------------------------------------------- templates
_BASE = """<html><head><meta charset='utf-8'><style>{faces} {root} {pal}
html,body{{margin:0;padding:0;background:#000;overflow:hidden}} body{{width:{W}px;height:{H}px;position:relative}}
canvas{{position:absolute;inset:0}}</style></head><body>{body}<script>{js}</script></body></html>"""


def t_backdrop(d: dict) -> tuple[str, str]:
    """Slow-moving atmospheric backdrop for title/end cards: a palette gradient, a soft key-light bloom drifting
    across, and a field of drifting ice motes (seeded, so every frame is reproducible). `level` sets the overall
    brightness (0..1); the end-card text itself is an overlay composited later."""
    body = "<canvas id='c'></canvas>"
    js = """
const C = document.getElementById('c'), X = C.getContext('2d');
C.width = innerWidth; C.height = innerHeight;
const W = C.width, H = C.height, D = %s;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim() || '#101418';
let s = D.seed || 7; const rnd = () => (s = (s * 16807) %% 2147483647) / 2147483647;
const motes = Array.from({length: D.motes || 90}, () => ({x: rnd(), y: rnd(), r: 0.6 + rnd() * 2.2, v: 0.01 + rnd() * 0.03, p: rnd() * 6.28}));
window.render = t => {
  const g = X.createLinearGradient(0, 0, 0, H);
  g.addColorStop(0, css('--pal-bg-deep')); g.addColorStop(1, css('--pal-surface-primary'));
  X.globalCompositeOperation = 'source-over'; X.globalAlpha = 1; X.fillStyle = g; X.fillRect(0, 0, W, H);
  X.fillStyle = 'rgba(0,0,0,' + (1 - (D.level ?? 0.55)) + ')'; X.fillRect(0, 0, W, H);
  X.globalCompositeOperation = 'lighter';
  const cx = W * (0.35 + 0.05 * Math.sin(t * 0.25)), cy = H * (0.42 + 0.03 * Math.cos(t * 0.2));
  const b = X.createRadialGradient(cx, cy, 0, cx, cy, W * 0.55);
  b.addColorStop(0, 'rgba(255,190,120,' + (0.20 * (D.glow ?? 1)) + ')'); b.addColorStop(1, 'rgba(255,190,120,0)');
  X.fillStyle = b; X.fillRect(0, 0, W, H);
  for (const m of motes) {
    const x = ((m.x + 0.01 * Math.sin(t * 0.7 + m.p)) %% 1) * W, y = ((m.y - m.v * t) %% 1 + 1) %% 1 * H;
    const a = 0.25 + 0.35 * (0.5 + 0.5 * Math.sin(t * 1.3 + m.p));
    X.fillStyle = 'rgba(210,235,255,' + a + ')'; X.beginPath(); X.arc(x, y, m.r * W / 1920, 0, 6.2832); X.fill();
  }
  X.globalCompositeOperation = 'source-over';
  const v = X.createRadialGradient(W / 2, H / 2, H * 0.35, W / 2, H / 2, W * 0.75);
  v.addColorStop(0, 'rgba(0,0,0,0)'); v.addColorStop(1, 'rgba(0,0,0,0.55)'); X.fillStyle = v; X.fillRect(0, 0, W, H);
};
""" % json.dumps(d)
    return body, js


def t_doc_scan(d: dict) -> tuple[str, str]:
    """A real document page (image file or typeset page from overlays.x_doc_page) on a dark ground with a slow
    push-in and a highlighter sweep over the box `hl` = [x0, y0, x1, y1] (0..1 page units) between t0 and t1."""
    body = f"<img id='p' src='{d['image_url']}' style='position:absolute;transform-origin:50% 40%'><div id='h' style='position:absolute;background:rgba(255,206,64,.55);mix-blend-mode:multiply'></div>"
    js = """
const D = %s, P = document.getElementById('p'), HL = document.getElementById('h');
window.render = t => {
  const W = innerWidth, H = innerHeight, ph = H * 0.92, pw = ph * D.aspect;
  const k = 1 + (D.push || 0.06) * Math.min(1, t / (D.dur || 4));
  P.style.width = pw + 'px'; P.style.left = (W - pw) / 2 + 'px'; P.style.top = H * 0.04 + 'px';
  P.style.transform = 'scale(' + k + ')';
  document.body.style.background = '#14110d';
  if (D.hl) {
    const u = Math.max(0, Math.min(1, (t - D.hl_t[0]) / (D.hl_t[1] - D.hl_t[0])));
    const x0 = (W - pw) / 2 + D.hl[0] * pw, y0 = H * 0.04 + D.hl[1] * ph;
    HL.style.left = x0 + 'px'; HL.style.top = y0 + 'px'; HL.style.height = (D.hl[3] - D.hl[1]) * ph + 'px';
    HL.style.width = u * (D.hl[2] - D.hl[0]) * pw + 'px';
  }
};
""" % json.dumps(d)
    return body, js


TEMPLATES = dict(backdrop=t_backdrop, doc_scan=t_doc_scan)


def page_html(tpl: str, data: dict, style: dict, W: int, H: int) -> str:
    data = dict(data)
    if data.get("image"):                        # local image -> data URI (a set_content page cannot read file://)
        import base64
        from PIL import Image
        f = Path(data["image"])
        with Image.open(f) as im:
            data.setdefault("aspect", im.size[0] / im.size[1])
        mime = "image/png" if f.suffix.lower() == ".png" else "image/jpeg"
        data["image_url"] = f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()
    body, js = TEMPLATES[tpl](data)
    return _BASE.format(faces=FONT_FACES, root=css_root(style.get("typography_2d")) if style.get("typography_2d") else "",
                        pal=palette_css(style), W=W, H=H, body=body, js=js)


def _code_sig() -> str:
    return h(Path(__file__).read_text(encoding="utf-8"))


def web_job(sh, span: dict, tl: dict, style: dict, quality: str, base_w=1920, base_h=1080, only_frames=None) -> tuple[dict, str]:
    q = QUALITY[quality]
    W, H = int(base_w * q["scale"]), int(base_h * q["scale"])
    web = dict(sh.web or {})
    tpl = web.get("tpl", "backdrop")
    data = dict(web.get("data", {}))
    data.setdefault("dur", span["frames"] / tl["fps"])
    if data.get("image"):
        from .cache import file_hash
        data["image_hash"] = file_hash(Path(data["image"]))
    job = dict(engine="web", tpl=tpl, data=data, W=W, H=H, fps=tl["fps"], frames=span["frames"],
               only_frames=list(only_frames or []), style=dict(palette=palette_css(style),
                                                                typo=css_root(style.get("typography_2d")) if style.get("typography_2d") else ""))
    return job, h(job, _code_sig())


# ----------------------------------------------------------------------------- rendering
def _render_chunk(args) -> float:
    """Worker process: one browser, frames [f0, f1] -> JPEGs. Skips frames that already exist (resumable)."""
    html, W, H, fps, frames, out = args
    from playwright.sync_api import sync_playwright
    t0 = time.time()
    out = Path(out)
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        pg = br.new_page(viewport=dict(width=W, height=H))

        def _font(route):
            role = route.request.url[len(FONT_ORIGIN):]
            route.fulfill(status=200, body=paths.font_file(role).read_bytes(), content_type="font/otf",
                          headers={"Access-Control-Allow-Origin": "*"})
        pg.route(FONT_ORIGIN + "**", _font)
        pg.set_content(html)
        pg.evaluate("document.fonts.ready")
        for f in frames:
            fp = out / f"f_{f:05d}.jpg"
            if fp.exists():
                continue
            pg.evaluate(f"window.render({(f - 1) / fps})")
            pg.screenshot(path=str(fp), type="jpeg", quality=93)
        br.close()
    return time.time() - t0


def render_web_shot(sh, span: dict, tl: dict, style: dict, quality: str, root: Path, ledger: Ledger,
                    workers: int = DEFAULT_WORKERS, base_w=1920, base_h=1080, only_frames=None) -> Path:
    job, key = web_job(sh, span, tl, style, quality, base_w, base_h, only_frames)
    out = Path(root) / quality / f"{sh.id}_{key}"
    if (out / "DONE").exists():
        ledger.log(f"render.{quality}", key, True, sh.id)
        return out
    out.mkdir(parents=True, exist_ok=True)
    (out / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    html = page_html(job["tpl"], {k: v for k, v in job["data"].items() if k != "image_hash"}, style, job["W"], job["H"])
    frames = job["only_frames"] or list(range(1, job["frames"] + 1))
    n = max(1, min(int(workers), len(frames)))
    size = -(-len(frames) // n)
    chunks = [frames[i:i + size] for i in range(0, len(frames), size)]
    t0 = time.time()
    if len(chunks) == 1:
        _render_chunk((html, job["W"], job["H"], job["fps"], chunks[0], str(out)))
    else:
        with ProcessPoolExecutor(max_workers=len(chunks)) as ex:
            list(ex.map(_render_chunk, [(html, job["W"], job["H"], job["fps"], c, str(out)) for c in chunks]))
    missing = [f for f in frames if not (out / f"f_{f:05d}.jpg").exists()]
    if missing:
        raise RuntimeError(f"web render of {sh.id} left {len(missing)} frame(s) missing")
    (out / "DONE").write_text("ok", encoding="utf-8")
    ledger.log(f"render.{quality}", key, False, sh.id + " (web)", time.time() - t0)
    return out
