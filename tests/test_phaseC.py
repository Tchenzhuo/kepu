"""V2 Phase C tests (UPGRADE_V2_SPEC.md module 4): modeling styles parse and switch, DNA locks, episode style
resolution and test-build variants, typography CSS variables in place of hard-coded tokens, the 3D cache key
(style-sensitive, compose-only keys excluded), and the Blender StyleContext on real headless renders."""
import json
from pathlib import Path

import pytest

from kepu import modeling_style as ms
from kepu import paths
from kepu.cache import Ledger
from kepu.episode import Episode
from kepu.render3d import _run_blender, probe_job, resolve_cameras, shot_job, style_for_kit

ROOT = Path(__file__).resolve().parents[1]
EP = ROOT / "episodes" / "ice-slippery"
STYLES = ["architectural_diorama", "stylized_lowpoly_craft", "tabletop_miniature_v2", "technical_cutaway_lab"]


def _have_blender():
    try:
        return Path(paths.blender()).exists()
    except paths.ToolNotFound:
        return False


blender = pytest.mark.skipif(not _have_blender(), reason="Blender not configured (KEPU_BLENDER / kepu.local.yaml)")


# ----------------------------------------------------------------------------- parsing and switching
def test_four_styles_parse_with_distinct_looks():
    assert set(STYLES) <= set(ms.available())
    res = {s: ms.resolve(s) for s in STYLES}
    assert len({r["hash"] for r in res.values()}) == 4
    for sid, r in res.items():
        assert r["id"] == sid
        for sec in ("geometry", "material", "lighting_atmosphere", "camera_post", "typography_2d", "qa_targets"):
            assert sec in r, (sid, sec)
        k = style_for_kit(r)
        assert k["style_id"] == sid and "geometry" in k and "material" in k and "typography_2d" not in k
    assert res["stylized_lowpoly_craft"]["geometry"]["shading_mode"] == "flat"
    assert res["architectural_diorama"]["geometry"]["character_archetype"] == "architectural_scale_figure"
    assert res["technical_cutaway_lab"]["material"]["mode"] == "brushed_tech"


def test_dna_lock_and_secondary_overrides():
    with pytest.raises(ms.StyleError):
        ms.resolve("stylized_lowpoly_craft", {"geometry": {"shading_mode": "smooth"}})      # DNA
    base = ms.resolve("tabletop_miniature_v2")
    tuned = ms.resolve("tabletop_miniature_v2", {"camera_post": {"vignette": 0.2}, "material": {"roughness_bias": 0.1}})
    assert tuned["hash"] != base["hash"] and tuned["camera_post"]["vignette"] == 0.2 and tuned["post"]["vignette"] == 0.2
    with pytest.raises(Exception):
        ms.resolve("tabletop_miniature_v2", {"material": {"mono": 7}})                       # out of range


def test_legacy_preset_maps_to_v2():
    assert ms.resolve("dark_tabletop_v1")["id"] == "tabletop_miniature_v2"
    with pytest.raises(ms.StyleError):
        ms.load("no_such_style")


def test_episode_style_and_variant():
    ep = Episode(EP)
    own = ms.episode_style_id(ep.brief)
    assert own == "tabletop_miniature_v2"
    st, var = ms.for_episode(ep.brief)
    assert var is None and st["id"] == own
    st2, var2 = ms.for_episode(ep.brief, "technical_cutaway_lab")
    assert var2 == "technical_cutaway_lab" and st2["id"] == var2
    assert ms.for_episode(ep.brief, own)[1] is None                    # --style <own> is not a variant


def test_variant_outputs_never_overwrite_deliverables(tmp_path):
    ep = Episode(EP)
    ep.variant = "stylized_lowpoly_craft"
    q = ep.path("qa", "qa_report_final.json")
    assert q.parent == EP / "variants" / "stylized_lowpoly_craft" / "qa"
    assert ep.dir("10_out") == EP / "variants" / "stylized_lowpoly_craft" / "10_out"
    assert ep.path("04_timeline.json") == EP / "04_timeline.json"      # shared, style-independent


def test_focal_advice():
    ep = Episode(EP)
    from kepu.schemas import scale_tier
    adv = ms.focal_advice(ms.resolve("tabletop_miniature_v2"), ep.storyboard.shots, scale_tier)
    for a in adv:
        assert not a["band"][0] <= a["lens"] <= a["band"][1]


# ----------------------------------------------------------------------------- typography (overlays)
def test_typography_css_variables_replace_tokens():
    import kepu.overlays as O
    assert not hasattr(O, "TOK")
    css = {s: O.css_root(ms.resolve(s)["typography_2d"]) for s in STYLES}
    assert len(set(css.values())) == 4
    assert "--f-title:'Kepu Serif SC'" in css["tabletop_miniature_v2"]
    assert "--f-title:'Kepu Sans SC'" in css["technical_cutaway_lab"]
    assert "--gold:#46d2ff" in css["technical_cutaway_lab"]
    for tpl, fn in O.SCREEN.items():                       # templates only reference variables
        html = fn(dict(text="x", title="x", name="x", value="1", brand="b", kicker="k", w=900, a=0.4))
        assert "#d7a44a" not in html and "var(--" in html, tpl


def test_overlay_cache_key_follows_typography(tmp_path):
    from kepu.overlays import OverlayRenderer
    keys = []
    for s in ("tabletop_miniature_v2", "technical_cutaway_lab"):
        ov = OverlayRenderer(tmp_path, Ledger(), ms.resolve(s)["typography_2d"])
        try:
            keys.append(Path(ov.screen("subtitle", dict(text="冰为什么这么滑"))["png"]).name)
        finally:
            ov.close()
    assert keys[0] != keys[1]


# ----------------------------------------------------------------------------- 3D cache key
def test_render_key_follows_3d_style_only():
    from kepu.overlays import OverlayRenderer
    ep = Episode(EP)
    tl = json.loads((EP / "04_timeline.json").read_text(encoding="utf-8"))
    sp = {s["id"]: s for s in tl["shots"]}
    cams = dict(zip([s.id for s in ep.storyboard.shots], resolve_cameras(ep.storyboard.shots)))
    sh = next(s for s in ep.storyboard.shots if s.id == "s03")
    ov = OverlayRenderer(EP / ".cache" / "overlays", Ledger())
    try:
        key = lambda st: shot_job(sh, cams["s03"], sp["s03"], tl, st, "final", ov)[1]
        base = ms.resolve("tabletop_miniature_v2")
        assert key(base) == key(ms.resolve("tabletop_miniature_v2"))
        post_only = ms.resolve("tabletop_miniature_v2", {"camera_post": {"vignette": 0.1, "bloom": 0.5}, "qa_targets": {"clip_frac_max": 0.02}})
        assert key(post_only) == key(base)                                  # compose/QA-only: no 3D re-render
        assert key(ms.resolve("tabletop_miniature_v2", {"material": {"roughness_bias": 0.1}})) != key(base)
        assert key(ms.resolve("technical_cutaway_lab")) != key(base)
        assert probe_job(sh, cams["s03"], sp["s03"], tl, ms.resolve("stylized_lowpoly_craft"), ov)[1] != \
            probe_job(sh, cams["s03"], sp["s03"], tl, base, ov)[1]
    finally:
        ov.close()


# ----------------------------------------------------------------------------- Blender StyleContext
CAM = dict(start=dict(pos=[0, -0.6, 0.25], look_at=[0, 0, 0.06], lens=50), end=dict(pos=[0, -0.6, 0.25], look_at=[0, 0, 0.06], lens=50),
           ease="smooth", fstop=None, focus=None, shake=0.0, drift=0.0, move=None)


V1_STYLE = dict(exposure=0.6, world=[0.010, 0.011, 0.014], key_color=[1.0, 0.72, 0.42], rim_color=[0.45, 0.70, 1.0],
                curtain=[0.025, 0.09, 0.14])           # what V1 jobs carried (library/style_presets/dark_tabletop_v1)


def _render(tmp_path, style_id, name):
    props = [dict(kind="peg_doll", name="doll", at=[0, 0, 0], params=dict(height=0.12, hair="cap", scarf=[0.6, 0.1, 0.1])),
             dict(kind="box", name="crate", at=[0.12, 0.05, 0], params=dict(size=[0.06, 0.06, 0.06], color=[0.2, 0.1, 0.05]))]
    props = [dict(dict(rot=[0, 0, 0], scale=1.0, place_on=None, clearance=0.001, floor_z=None, collide=True), **p) for p in props]
    job = dict(width=160, height=90, samples=1, fps=30, frames=1, set="dark_desk", set_params=dict(dust=False), props=props,
               actions=[], camera=CAM, seed=1, only_frames=[1],
               style=style_for_kit(ms.resolve(style_id)) if style_id else V1_STYLE)
    out = tmp_path / name
    _run_blender(job, out, name, "render")
    from PIL import Image
    import numpy as np
    return json.loads((out / "style.json").read_text(encoding="utf-8")), np.asarray(Image.open(out / "f_00001.jpg"), dtype=float)


@blender
def test_style_context_in_blender(tmp_path):
    legacy, im0 = _render(tmp_path, None, "legacy")
    assert legacy["bevels"] == 0 and legacy["materials"] == 0 and legacy["style"] == "legacy"
    low, im1 = _render(tmp_path, "stylized_lowpoly_craft", "low")
    assert low["bevels"] == 0 and low["flat"] > 0 and low["dents"] > 0 and low["archetype"] == "stylized_lowpoly"
    arch, im2 = _render(tmp_path, "architectural_diorama", "arch")
    assert arch["bevels"] > 0 and arch["materials"] > 0 and arch["lights"] > 0
    assert arch["meshes"] < legacy["meshes"]                    # faceless scale figure: no eyes, nose, hair, scarf
    tab, im3 = _render(tmp_path, "tabletop_miniature_v2", "tab")
    assert tab["lights"] == 0                                    # key/fill/rim 1:1:1
    assert abs(im2.mean() - im0.mean()) > 5                      # the white model reads differently
    assert abs(im3.mean() - im0.mean()) < 12                     # the default style keeps the V1 exposure
