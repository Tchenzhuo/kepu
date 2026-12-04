"""V2 Phase B tests (UPGRADE_V2_SPEC.md modules 2-3): collision gate (BVH, 2 mm tolerance, positive and negative
cases), place_on / floor_clamp, lattice without interpenetration, macro shot tiers, set package hashing.
The Blender tests run real headless probes (a few seconds each) and skip when Blender is not configured."""
import json
import shutil
from pathlib import Path

import pytest

from kepu import paths
from kepu.render3d import _run_blender, kit_signature
from kepu.schemas import SHOT_TYPES, Shot, scale_tier

ROOT = Path(__file__).resolve().parents[1]


def _have_blender():
    try:
        return Path(paths.blender()).exists()
    except paths.ToolNotFound:
        return False


blender = pytest.mark.skipif(not _have_blender(), reason="Blender not configured (KEPU_BLENDER / kepu.local.yaml)")
CAM = dict(start=dict(pos=[0, -2, 1], look_at=[0, 0, 0], lens=35), end=dict(pos=[0, -2, 1], look_at=[0, 0, 0], lens=35),
           ease="smooth", fstop=8.0, focus=None, shake=0.0, drift=0.0, move=None)


def probe(tmp_path, props, actions=(), allow=(), frames=4, set_name="dark_desk", name="p"):
    job = dict(probe=True, width=640, height=360, samples=1, fps=30, frames=frames, set=set_name, set_params=dict(dust=False),
               props=[dict(dict(at=[0, 0, 0], rot=[0, 0, 0], scale=1.0, params={}, place_on=None, clearance=0.001,
                                floor_z=None, collide=True), **p) for p in props],
               actions=list(actions), camera=CAM, seed=1, style={}, anchors=[], keepout=[],
               collision=dict(bodies=[p["name"] for p in props], allow=list(allow), every=1))
    out = tmp_path / name
    _run_blender(job, out, name, "probe")
    return json.loads((out / "probe.json").read_text(encoding="utf-8"))["collision"]


def box(name, at, size=(0.1, 0.1, 0.1), **kw):
    return dict(kind="box", name=name, at=list(at), params=dict(size=list(size)), **kw)


# ----------------------------------------------------------------------------- collision gate (Blender)
@blender
def test_collision_positive_and_negative(tmp_path):
    c = probe(tmp_path, [box("a", (0, 0, 0)), box("b", (0.08, 0, 0))], name="overlap")       # 2 cm overlap
    assert "a|b" in c["pairs"] and c["pairs"]["a|b"]["max_faces"] > 0
    c = probe(tmp_path, [box("a", (0, 0, 0)), box("b", (0.1008, 0, 0))], name="touch")       # 0.8 mm gap: contact
    assert not c["pairs"]
    c = probe(tmp_path, [box("a", (0, 0, 0)), box("b", (0.3, 0, 0))], name="apart")
    assert not c["pairs"]
    c = probe(tmp_path, [box("a", (0, 0, 0)), box("b", (0.08, 0, 0))], allow=[["a", "b"]], name="allowed")
    assert not c["pairs"]


@blender
def test_support_penetration_and_place_on(tmp_path):
    c = probe(tmp_path, [box("sunk", (0, 0, -0.012))], name="sunk")                          # 12 mm into the desk
    pair = c["pairs"]["sunk|desk"] if "sunk|desk" in c["pairs"] else c["pairs"]["desk|sunk"]
    assert 9 <= pair["max_penetration_mm"] <= 15 and "raise sunk" in pair["fix"]
    c = probe(tmp_path, [box("placed", (0, 0, -0.05), place_on="desk")], name="placed")      # snapped onto the top
    assert not c["pairs"] and c["placed"][0]["prop"] == "placed" and 49 <= c["placed"][0]["dz_mm"] <= 52


@blender
def test_floor_clamp_keeps_a_toppling_prop_on_the_surface(tmp_path):
    # boxes pivot about their centre: tip it over AND let it drop (as a falling figure does), ending 2.6 cm too low
    topple = [dict(obj="tall", prop="rotation", to=[0, 80, 0], frm=[0, 0, 0], t0=0.0, t1=0.05, ease="linear"),
              dict(obj="tall", prop="location", to=[0, 0, 0.02], frm=[0, 0, 0.15], t0=0.0, t1=0.05, ease="linear")]
    tall = dict(box("tall", (0, 0, 0), size=(0.04, 0.04, 0.3)))
    c = probe(tmp_path, [tall], actions=topple, name="no_clamp")
    assert c["pairs"], "the falling box ends partly inside the desk"
    c = probe(tmp_path, [dict(tall, place_on="desk")], actions=topple, name="clamped")
    assert not c["pairs"]


@blender
def test_lattice_molecules_never_interpenetrate(tmp_path):
    lat = dict(kind="lattice", name="lat", params=dict(n=[5, 4, 4], spacing=0.28, free_layers=2, value=1.0))
    c = probe(tmp_path, [lat], frames=24, set_name="void_micro", name="lattice")
    assert c["checked_frames"] == 24 and not c["pairs"]


# ----------------------------------------------------------------------------- macro tier + sets
def test_macro_shot_types_and_tiers():
    for t in ("ESTAB_WIDE", "ENV_AERIAL", "ARCH_HALL"):
        assert t in SHOT_TYPES
        assert scale_tier(Shot(id="x", type=t, set="stage", lines=[], camera=CAM)) == "macro"
    assert scale_tier(Shot(id="x", type="MICRO_VIEW", set="void_micro", lines=[], camera=CAM)) == "micro"
    assert scale_tier(Shot(id="x", type="MICRO_VIEW", set="void_micro", lines=[], camera=CAM, scale_tier="medium")) == "medium"


def test_macro_advisory():
    from kepu.qa import advisories
    mk = lambda t: Shot(id="x", type=t, set="stage", lines=[], camera=CAM)
    assert not advisories([mk("CHAR_STAGE")] * 6)["macro_establishing_shot"]
    assert advisories([mk("CHAR_STAGE")] * 5 + [mk("ARCH_HALL")])["macro_establishing_shot"]
    assert advisories([mk("CHAR_STAGE")] * 5)["macro_establishing_shot"]       # short films are exempt


def test_four_macro_sets_registered():
    import importlib.util
    import sys
    sys.path.insert(0, str(ROOT / "kepu" / "blender"))
    try:
        src = (ROOT / "kepu" / "blender" / "sets" / "macro.py").read_text(encoding="utf-8")
    finally:
        sys.path.pop(0)
    for n in ("winter_city_wide", "grand_library_lab", "nordic_ice_landscape", "museum_diorama_hall"):
        assert f"def set_{n}(K, p)" in src and f'"{n}"' in src


def test_set_package_hashing(tmp_path, monkeypatch):
    import kepu.render3d as R
    base_macro = kit_signature("grand_library_lab", [])
    base_desk = kit_signature("dark_desk", ["box"])
    d = tmp_path / "sets"
    shutil.copytree(R.SETS_DIR, d)
    (d / "macro.py").write_text((d / "macro.py").read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8")
    monkeypatch.setattr(R, "SETS_DIR", d)
    assert kit_signature("grand_library_lab", []) != base_macro       # editing a macro set invalidates its shots
    assert kit_signature("dark_desk", ["box"]) == base_desk           # ...and nothing else


def test_collision_config_from_shot():
    from kepu.render3d import collision_config
    sh = Shot(id="x", type="CHAR_STAGE", set="dark_desk", lines=[], camera=CAM, allow_intersect=["seam", ["legL", "shoeL"]],
              props=[dict(kind="box", name="a"), dict(kind="empty", name="e"), dict(kind="box", name="ghost", collide=False)])
    c = collision_config(sh)
    assert c["bodies"] == ["a"] and c["allow"] == ["seam", ["legL", "shoeL"]]
