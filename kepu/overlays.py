"""HTML/CSS overlay + prop-texture renderer (Playwright/Chromium).

Screen overlays are laid out in 1920x1080 CSS space, rendered with a transparent background, then cropped
to their opaque bbox; the bbox is kept for compositing and for collision QA. Prop textures (paper pages,
dial faces, scales) are rendered opaque at the requested size and mapped onto meshes in Blender.
Fonts, colours, card look and subtitle metrics come from the modeling style (typography_2d) as CSS variables (css_root).
"""
from __future__ import annotations

import html
import json
from pathlib import Path

import numpy as np
from PIL import Image

from .cache import Ledger, Timer, code_version, h

from . import paths

FONT_ORIGIN = "https://kepu.fonts/"     # virtual origin: requests are answered from library/fonts (see _ensure)


def _family(role: str) -> str:
    _, fam, w = paths.BUNDLED[role]
    return f"'{fam}',{paths.CSS_FALLBACK[role]};font-weight:{w}"


ROLES = ("title", "body", "strong", "numeric")     # typography_2d.font_<role> -> a bundled face (paths.BUNDLED)
SERIF_SMALL = "'Noto Serif SC','Songti SC','Kepu Serif SC',serif"   # small dial units (regular serif when installed)
CARD_TEX = dict(flat="none", glass="linear-gradient(180deg,rgba(255,255,255,.07),rgba(255,255,255,0) 60%)",
                paper="repeating-linear-gradient(115deg,rgba(255,255,255,.035) 0 2px,transparent 2px 5px)")


def F(role: str) -> str:
    """CSS font declaration for a typography role (resolved by the renderer's :root variables)."""
    return f"font-family:var(--f-{role});font-weight:var(--w-{role})"


def _rgba(hex_: str, a: float, k: float = 1.0) -> str:
    x = hex_.lstrip("#")
    r, g, b = (int(x[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({round(r * k)},{round(g * k)},{round(b * k)},{a})"


def css_root(typo: dict | None = None) -> str:
    """modeling_style typography_2d -> one `:root{...}` block of CSS custom properties. Every template reads
    fonts, colours, card look and subtitle metrics from these variables (V2 4.2: no hard-coded tokens)."""
    if typo is None:
        from . import modeling_style
        typo = modeling_style.resolve()["typography_2d"]
    v = {}
    for role in ROLES:
        face = typo[f"font_{role}"]
        _, fam, w = paths.BUNDLED[face]
        v[f"f-{role}"], v[f"w-{role}"] = f"'{fam}',{paths.CSS_FALLBACK[face]}", w
    v["f-serif"] = SERIF_SMALL
    c = typo["colors"]
    v.update({"gold": c["gold"], "amber": c["amber"], "ink": c["white"], "grey": c["grey"], "stamp": _rgba(c["stamp"], 0.95),
              "stamp-line": _rgba(c["stamp"], 0.9, 0.93), "amber-glow": _rgba(c["amber"], 0.35)})
    card = typo["card"]
    v.update({"card-bg": card["bg"], "card-border": c.get(card["border"], card["border"]),
              "card-radius": f"{card['radius']}px", "card-tex": CARD_TEX.get(card.get("texture", "flat"), "none")})
    sub = typo["subtitle"]
    v.update({"sub-px": f"{sub['size_px']}px", "sub-top": f"{sub['center_y'] - 34}px"})
    return ":root{" + "".join(f"--{k}:{x};" for k, x in v.items()) + "}"


LAYOUT = dict(plate_x=96, credit_right=26, credit_y=1040)   # positions are layout, not style (QA keeps them fixed)
FONT_FACES = "".join(f"@font-face {{ font-family:'{fam}'; src:url('{FONT_ORIGIN}{role}'); font-weight:{w}; }} "
                     for role, (_, fam, w) in paths.BUNDLED.items())
FONTS_CSS = FONT_FACES + """
html,body { margin:0; padding:0; background: transparent; }
* { box-sizing: border-box; }
"""
E = html.escape


def _page(body: str, w=1920, hgt=1080, bg="transparent") -> str:
    return f"<html><head><meta charset='utf-8'><style>{FONTS_CSS} body{{width:{w}px;height:{hgt}px;background:{bg};position:relative;overflow:hidden}}</style></head><body>{body}</body></html>"


def _hl(text: str, words: list[str], color: str) -> str:
    t = E(text)
    for w in words or []:
        t = t.replace(E(w), f"<span style='color:{color}'>{E(w)}</span>")
    return t


# ----------------------------------------------------------------------------- screen templates
def t_subtitle(d):
    return _page(f"""<div style="position:absolute;left:0;width:1920px;top:var(--sub-top);height:68px;
      display:flex;align-items:center;justify-content:center;{F('strong')};font-size:var(--sub-px);
      color:var(--ink);letter-spacing:1px;white-space:nowrap;
      text-shadow:0 0 10px rgba(0,0,0,.85),0 0 22px rgba(0,0,0,.6),0 2px 3px rgba(0,0,0,.8)">{E(d['text'])}</div>""")


def t_scrim(d):
    """Soft dark band under the subtitles (V2 6.1): opacity `a` is chosen per subtitle group by compose from the
    rendered frame behind the text, so bright backgrounds get just enough darkening and dark ones none."""
    w, a = d["w"], d["a"]
    # a flat band at full opacity across the whole text box, feathered over SCRIM_FEATHER px on every side
    f = SCRIM_FEATHER
    return _page(f"""<div style="position:absolute;left:{960 - w // 2}px;top:calc(var(--sub-top) - 41px);width:{w}px;height:150px;
      background:linear-gradient(to right, rgba(0,0,0,0) 0px, rgba(0,0,0,{a}) {f}px, rgba(0,0,0,{a}) calc(100% - {f}px), rgba(0,0,0,0) 100%);
      -webkit-mask-image:linear-gradient(to bottom, transparent 0px, #000 28px, #000 122px, transparent 150px);
      mask-image:linear-gradient(to bottom, transparent 0px, #000 28px, #000 122px, transparent 150px)"></div>""")


SCRIM_FEATHER = 140          # px of horizontal fade; compose makes the band 2 x (feather + 20) wider than the text


def t_plate(d):
    box = "background:rgba(10,12,16,.55);border-radius:6px;padding:14px 22px 14px 22px;" if d.get("box") else ""
    return _page(f"""<div style="position:absolute;left:{LAYOUT['plate_x'] - (22 if d.get('box') else 0)}px;bottom:{d.get('bottom', 214)}px;{box}">
      <div style="{F('title')};font-size:54px;color:var(--ink);line-height:1.1;
        text-shadow:0 0 14px rgba(0,0,0,.7)">{E(d['title'])}</div>
      <div style="width:150px;height:2px;background:var(--gold);margin:12px 0 10px 0;opacity:.9"></div>
      <div style="{F('strong')};font-size:20px;letter-spacing:4px;color:var(--grey);
        text-shadow:0 0 8px rgba(0,0,0,.8)">{E(d.get('sub', ''))}</div></div>""")


def t_person_label(d):
    x, y = d.get("x", 1200), d.get("y", 560)
    return _page(f"""<div style="position:absolute;left:{x}px;top:{y}px;background:var(--card-bg);background-image:var(--card-tex);
      border-left:4px solid var(--card-border);padding:10px 18px 10px 14px;border-radius:var(--card-radius)">
      <div style="{F('strong')};font-size:30px;color:var(--ink)">{E(d['name'])}</div>
      <div style="{F('body')};font-size:18px;color:var(--grey);margin-top:2px">{E(d.get('role', ''))}</div></div>""")


def t_credit(d):
    return _page(f"""<div style="position:absolute;right:{LAYOUT['credit_right']}px;top:{LAYOUT['credit_y'] - 11}px;
      {F('body')};font-size:16px;color:var(--grey);opacity:.85;white-space:nowrap;
      text-shadow:0 0 6px rgba(0,0,0,.9)">{E(d['text'])}</div>""")


def t_keycard(d):
    x, y, w = d.get("x", 1160), d.get("y", 300), d.get("w", 600)
    return _page(f"""<div style="position:absolute;left:{x}px;top:{y}px;width:{w}px;background:var(--card-bg);background-image:var(--card-tex);
      border-left:4px solid var(--card-border);padding:16px 22px;border-radius:var(--card-radius)">
      <div style="{F('strong')};font-size:15px;letter-spacing:3px;color:var(--gold);margin-bottom:8px">{E(d.get('kicker', '要点'))}</div>
      <div style="{F('strong')};font-size:30px;line-height:1.45;color:var(--ink)">{_hl(d['text'], d.get('hl', []), 'var(--amber)')}</div>
      <div style="{F('body')};font-size:16px;color:var(--grey);margin-top:10px">{E(d.get('src', ''))}</div></div>""")


def t_readout(d):
    x, y = d.get("x", 1180), d.get("y", 360)
    return _page(f"""<div style="position:absolute;left:{x}px;top:{y}px;text-align:left">
      <div style="{F('strong')};font-size:20px;letter-spacing:4px;color:var(--grey);
        text-shadow:0 0 8px #000">{E(d.get('label', ''))}</div>
      <div style="{F('numeric')};font-size:{d.get('size', 112)}px;color:var(--amber);line-height:1.05;
        text-shadow:0 0 26px var(--amber-glow),0 0 8px rgba(0,0,0,.9)">{E(d['value'])}</div>
      <div style="{F('body')};font-size:19px;color:var(--grey);margin-top:6px;text-shadow:0 0 6px #000">{E(d.get('note', ''))}</div></div>""")


def t_title(d):
    return _page(f"""<div style="position:absolute;left:{d.get('x', 150)}px;top:{d.get('y', 300)}px">
      <div style="{F('strong')};font-size:26px;letter-spacing:4px;color:var(--grey);margin-bottom:18px">
        <span style="display:inline-block;width:46px;height:2px;background:var(--grey);vertical-align:middle;margin-right:14px"></span>{E(d.get('kicker', ''))}</div>
      <div style="{F('title')};font-size:{d.get('size', 128)}px;line-height:1.12;color:var(--ink);
        text-shadow:0 4px 24px rgba(0,0,0,.6)">{_hl(d['text'], d.get('hl', []), 'var(--amber)')}</div></div>""")


def t_stamp(d):
    x, y = d.get("x", 1250), d.get("y", 250)
    return _page(f"""<div style="position:absolute;left:{x}px;top:{y}px;transform:rotate({d.get('rot', -8)}deg);
      border:5px solid var(--stamp-line);color:var(--stamp);{F('title')};font-size:{d.get('size', 64)}px;
      padding:6px 24px;letter-spacing:6px;border-radius:8px;text-shadow:0 0 10px rgba(0,0,0,.5)">{E(d['text'])}</div>""")


def t_logo(d):
    return _page(f"""<div style="position:absolute;left:34px;top:30px;display:flex;align-items:center;opacity:.9">
      <div style="width:30px;height:30px;border-radius:8px;background:linear-gradient(135deg,#bfe6ff,#6fb6e8);
        box-shadow:0 0 10px rgba(120,190,255,.5);margin-right:10px"></div>
      <div style="{F('strong')};font-size:22px;color:var(--ink);text-shadow:0 0 8px #000">{E(d['name'])}</div></div>""")


def t_endcard(d):
    refs = "".join(f"<div>{E(r)}</div>" for r in d.get("refs", []))
    return _page(f"""<div style="position:absolute;inset:0;background:radial-gradient(ellipse 70% 60% at 50% 45%, rgba(4,6,9,.42), rgba(4,6,9,.18))"></div>
      <div style="position:absolute;left:0;width:1920px;top:300px;text-align:center">
        <div style="{F('title')};font-size:84px;color:var(--ink)">{E(d['brand'])}</div>
        <div style="{F('strong')};font-size:32px;color:var(--gold);margin-top:14px;letter-spacing:3px">{E(d['title'])}</div>
        <div style="{F('body')};font-size:17px;color:var(--grey);margin-top:56px;line-height:1.7">{refs}</div>
        <div style="{F('body')};font-size:17px;color:var(--grey);margin-top:26px">{E(d.get('credits', ''))}</div></div>""")


SCREEN = dict(subtitle=t_subtitle, scrim=t_scrim, plate=t_plate, person_label=t_person_label, credit=t_credit, keycard=t_keycard,
              readout=t_readout, title=t_title, stamp=t_stamp, logo=t_logo, endcard=t_endcard)


# ----------------------------------------------------------------------------- prop textures (opaque)
def x_doc_page(d, w, hgt):
    """First page of a real paper (V2 6.1), typeset from writer-supplied bibliographic data and a verbatim excerpt
    of an openly licensed source (SOURCES.jsonl `source_id`): journal line, title, authors, citation/DOI line,
    abstract with the cited sentence marked in highlighter, licence footer. No placeholder text: fields that are
    missing are simply not drawn."""
    abstract = E(d.get("abstract", ""))
    hl = d.get("highlight", "")
    if hl and E(hl) in abstract:
        abstract = abstract.replace(E(hl), "<span style='background:linear-gradient(transparent 12%,rgba(255,214,64,.78) 12%,"
                                    f"rgba(255,206,64,.72) 88%,transparent 88%);padding:0 2px'>{E(hl)}</span>", 1)
    paras = "".join(f"<p style='margin:0 0 22px 0'>{x}</p>" for x in abstract.splitlines() if x.strip())
    abstract_html = (f"""<div style="font-size:21px;letter-spacing:4px;color:#6b5f4c;margin:6px 0 14px 0">ABSTRACT</div>
      <div style="font-size:31px;line-height:1.52;text-align:justify;hyphens:auto;color:#2a241c">{paras}</div>""" if paras else "")
    meta = f"<div style='font-size:24px;color:#5b5040;margin-bottom:30px'>{E(d['meta'])}</div>" if d.get("meta") else ""
    lic = (f"<div style='position:absolute;left:84px;right:84px;bottom:64px;border-top:1.5px solid #b3a281;padding-top:14px;"
           f"font-size:19px;color:#7a6c55'>{E(d['license'])}</div>") if d.get("license") else ""
    return _page(f"""<div style="position:absolute;inset:0;background:radial-gradient(ellipse at 40% 30%, #f6eedb, #e6d9bc 72%, #d3c29f);
      padding:76px 84px;font-family:Georgia,'Times New Roman',var(--f-serif),serif;color:#2a241c">
      <div style="display:flex;justify-content:space-between;font-size:22px;letter-spacing:3px;color:#6b5f4c;border-bottom:3px solid #8a7a60;padding-bottom:14px">
        <span>{E(d.get('journal', ''))}</span></div>
      <div style="font-size:66px;font-weight:bold;margin:40px 0 18px 0;line-height:1.12">{E(d.get('title', ''))}</div>
      <div style="font-size:30px;font-style:italic;color:#4a4034;margin-bottom:12px">{E(d.get('author', ''))}</div>
      {meta}
      <div style="height:2px;background:#8a7a60;margin-bottom:26px"></div>
      {abstract_html}{lic}</div>""", w, hgt, bg="#e8dcc0")


def x_dial_face(d, w, hgt):
    import math
    ticks, labels = [], []
    a0, a1 = -135, 135
    n = d.get("ticks", 40)
    for i in range(n + 1):
        a = a0 + (a1 - a0) * i / n
        major = i % 10 == 0
        L = 46 if major else 24
        ticks.append(f"<div style='position:absolute;left:{w/2-1.5}px;top:{hgt*0.07}px;width:{4 if major else 2}px;height:{L}px;background:#2b2118;transform-origin:50% {hgt*0.43}px;transform:rotate({a}deg)'></div>")
    for i, lab in enumerate(d.get("labels", [])):
        a = math.radians(a0 + (a1 - a0) * i / max(1, len(d["labels"]) - 1))
        r = hgt * 0.30
        x = w / 2 + r * math.sin(a); y = hgt / 2 - r * math.cos(a)
        labels.append(f"<div style='position:absolute;left:{x-60}px;top:{y-22}px;width:120px;text-align:center;{F('numeric')};font-size:34px;color:#2b2118'>{E(lab)}</div>")
    arc_div = ""
    if d.get("arc"):   # optional coloured band [from, to] in value units 0..1 (off by default: next to the needle it read as a tick mark)
        u0, u1 = d["arc"]
        arc_div = f"""<div style="position:absolute;left:{w*0.09}px;top:{hgt*0.09}px;width:{w*0.82}px;height:{hgt*0.82}px;border-radius:50%;
        background:conic-gradient(from {a0 + 360}deg, transparent 0deg {(a1 - a0) * u0}deg, {d.get('arc_color', '#b8322a')} {(a1 - a0) * u0}deg {(a1 - a0) * u1}deg, transparent {(a1 - a0) * u1}deg 360deg);
        -webkit-mask:radial-gradient(circle, transparent 62%, #000 63%, #000 70%, transparent 71%)"></div>"""
    return _page(f"""<div style="position:absolute;inset:0;border-radius:50%;background:radial-gradient(circle at 45% 40%, #f6edd8, #e3d2ad 70%, #c9b386)"></div>
      {arc_div}
      {''.join(ticks)}{''.join(labels)}
      <div style="position:absolute;left:0;width:{w}px;top:{hgt*0.62}px;text-align:center;{F('strong')};font-size:30px;color:#3b2f22">{E(d.get('caption', ''))}</div>
      <div style="position:absolute;left:0;width:{w}px;top:{hgt*0.70}px;text-align:center;font-family:var(--f-serif);font-size:22px;color:#6b5a44">{E(d.get('unit', ''))}</div>""",
                 w, hgt, bg="transparent")


def x_thermo_scale(d, w, hgt):
    lo, hi, step = d.get("lo", -30), d.get("hi", 10), d.get("step", 10)
    rows = []
    n = (hi - lo)
    for v in range(lo, hi + 1):
        y = hgt * 0.92 - (v - lo) / n * hgt * 0.80
        major = v % step == 0
        rows.append(f"<div style='position:absolute;left:{w*0.55}px;top:{y}px;width:{w*0.2 if major else w*0.1}px;height:{3 if major else 1.5}px;background:#2b2118'></div>")
        if major:
            rows.append(f"<div style='position:absolute;left:{w*0.05}px;top:{y-18}px;width:{w*0.45}px;text-align:right;{F('numeric')};font-size:30px;color:#2b2118'>{v}</div>")
    return _page(f"""<div style="position:absolute;inset:0;border-radius:18px;background:linear-gradient(90deg,#efe5cf,#dccaa4)"></div>{''.join(rows)}
      <div style="position:absolute;left:0;width:{w}px;top:{hgt*0.02}px;text-align:center;{F('strong')};font-size:30px;color:#3b2f22">℃</div>""",
                 w, hgt, bg="#dccaa4")


TEXTURES = dict(doc_page=x_doc_page, dial_face=x_dial_face, thermo_scale=x_thermo_scale)
ALPHA_TEXTURES = {"dial_face"}


# ----------------------------------------------------------------------------- renderer
class OverlayRenderer:
    def __init__(self, cache_dir: Path, ledger: Ledger, typography: dict | None = None):
        """typography: the modeling style's typography_2d (None = the default style). Its CSS variables are part of
        every overlay/texture cache key, so switching style re-renders text, while other episodes' entries stay."""
        self.dir = Path(cache_dir); self.dir.mkdir(parents=True, exist_ok=True)
        self.ledger = ledger
        self.ver = code_version("overlays.py")
        self.root_css = css_root(typography)
        self._pw = self._browser = self._page = None

    def html(self, doc: str) -> str:
        return doc.replace("<style>", "<style>" + self.root_css, 1)

    def _ensure(self):
        if self._page is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch()
            self._page = self._browser.new_page(viewport=dict(width=1920, height=1080))

            def _font(route):          # bundled fonts on a virtual origin: works from set_content pages, any OS
                role = route.request.url[len(FONT_ORIGIN):]
                route.fulfill(status=200, body=paths.font_file(role).read_bytes(), content_type="font/otf",
                              headers={"Access-Control-Allow-Origin": "*"})
            self._page.route(FONT_ORIGIN + "**", _font)

    def close(self):
        if self._browser:
            self._browser.close(); self._pw.stop()

    def screen(self, tpl: str, data: dict) -> dict:
        """-> {png, x, y, w, h} (crop placed at x,y in 1920x1080)."""
        key = h("screen", tpl, data, self.ver, self.root_css)
        png, meta = self.dir / f"s_{tpl}_{key}.png", self.dir / f"s_{tpl}_{key}.json"
        if not (png.exists() and meta.exists()):
            self._ensure()
            with Timer() as t:
                self._page.set_viewport_size(dict(width=1920, height=1080))
                self._page.set_content(self.html(SCREEN[tpl](data)))
                self._page.evaluate("document.fonts.ready")
                self._page.screenshot(path=str(png), omit_background=True)
                im = Image.open(png).convert("RGBA")
                bb = im.getchannel("A").point(lambda a: 255 if a > 3 else 0).getbbox() or (0, 0, 1, 1)
                im.crop(bb).save(png)
                meta.write_text(json.dumps(dict(x=bb[0], y=bb[1], w=bb[2] - bb[0], h=bb[3] - bb[1])), encoding="utf-8")
            self.ledger.log("overlay", key, False, f"{tpl}", t.secs)
        m = json.loads(meta.read_text(encoding="utf-8"))
        m["png"] = str(png); m["tpl"] = tpl
        return m

    def texture(self, tpl: str, data: dict, w: int, hgt: int) -> str:
        key = h("tex", tpl, data, w, hgt, self.ver, self.root_css)
        png = self.dir / f"t_{tpl}_{key}.png"
        if not png.exists():
            self._ensure()
            with Timer() as t:
                self._page.set_viewport_size(dict(width=w, height=hgt))
                self._page.set_content(self.html(TEXTURES[tpl](data, w, hgt)))
                self._page.evaluate("document.fonts.ready")
                self._page.screenshot(path=str(png), omit_background=tpl in ALPHA_TEXTURES)
            self.ledger.log("texture", key, False, tpl, t.secs)
        return str(png)
