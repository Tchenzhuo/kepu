"""kepu Blender kit — topic-agnostic scene vocabulary rendered from a shot job (run inside Blender).

    blender -b --factory-startup -P kit.py -- job.json

job keys: width height fps frames samples out_dir set set_params props actions camera seed style [probe anchors keepout]
Every frame is posed in Python (no keyframes => robust across Blender versions) and rendered to
out_dir/f_00001.jpg ... ; existing frames are skipped so renders are resumable.
probe=true: pose every frame but render nothing; write probe.json with the screen position of `anchors` and the
screen box of `keepout` objects (one projection function for both). Probes are cheap and cached separately, so
QA-only changes (which objects to protect) never invalidate rendered frames.
Post effects (bloom, vignette, grain, blur, blackout) are applied later in compose for engine independence.
"""
import json
import math
import random
import sys
from pathlib import Path

import bpy
from mathutils import Euler, Matrix, Vector

import numpy as np

JOB = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
random.seed(JOB.get("seed", 7))
bpy.ops.wm.read_factory_settings(use_empty=True)
S = bpy.context.scene
STYLE = JOB.get("style", {})
FPS = JOB["fps"]
NF = JOB["frames"]
DUR = NF / FPS
LIBRARY = Path(__file__).resolve().parents[2] / "library"    # repo library/ (HDRIs); not part of the job -> not in cache keys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sets as SETPKG     # kepu/blender/sets: macro set builders + their world/fog DEFAULTS (V2 module 3)
SP = {**SETPKG.DEFAULTS.get(JOB["set"], {}), **JOB.get("set_params", {})}   # effective set params
TONE_LOOKS = {"agx_medium_high": "AgX - Medium High Contrast", "agx_base": "AgX - Base Contrast",
              "agx_medium_low": "AgX - Medium Low Contrast", "agx_high": "AgX - High Contrast", "agx_punchy": "AgX - Punchy"}


# ============================================================================ render setup
def setup_render():
    S.render.engine = "BLENDER_EEVEE"
    ee = S.eevee
    for k, v in (("taa_render_samples", int(JOB.get("samples", 32))), ("use_shadows", True),
                 ("use_raytracing", True), ("use_fast_gi", True), ("shadow_ray_count", 2),
                 ("shadow_step_count", 8), ("use_volumetric_shadows", False)):
        if hasattr(ee, k):
            try:
                setattr(ee, k, v)
            except Exception:
                pass
    rto = getattr(ee, "ray_tracing_options", None)
    if rto is not None and hasattr(rto, "resolution_scale"):
        try:
            rto.resolution_scale = "2"
        except Exception:
            pass
    S.render.resolution_x, S.render.resolution_y = JOB["width"], JOB["height"]
    S.render.resolution_percentage = 100
    S.render.fps = FPS
    S.render.image_settings.file_format = "JPEG"
    S.render.image_settings.quality = 95
    S.render.film_transparent = False
    S.view_settings.view_transform = "AgX"
    want = TONE_LOOKS.get(STYLE.get("tone_curve", "agx_medium_high"), "AgX - Medium High Contrast")
    for look in (want, "AgX - Medium High Contrast", "Medium High Contrast"):
        try:
            S.view_settings.look = look
            break
        except Exception:
            pass
    S.view_settings.exposure = float(STYLE.get("exposure", 0.0)) + float(SP.get("exposure", 0.0))
    w = bpy.data.worlds.new("World")
    S.world = w
    try:
        w.use_nodes = True
    except Exception:
        pass
    world_setup(w, SP)


def _wp(p, key, default):
    """World/atmosphere parameter: set_params win over the style, then the default."""
    return p.get(key, STYLE.get(key, default))


def world_setup(w, p):
    """World background (V2 module 3.1.3): solid | gradient_horizon | nishita_sky | hdri, plus optional fog.
      solid             one colour (the V1 look)                       world: [r,g,b]
      gradient_horizon  horizon -> zenith gradient                     horizon: [..], zenith: [..], world_strength
      nishita_sky       physical sky (Blender 5: MULTIPLE_SCATTERING)  sun_elevation, sun_rotation (deg), world_strength
      hdri              library/hdri/<hdri> (CC0) environment map      hdri: file name, world_strength
    Fog (depth haze for macro sets): fog_density > 0 adds a world Volume Scatter (+ absorption tint) limited to
    [fog_start, fog_end] metres from the camera, so distance falls back into the atmosphere colour."""
    nt = w.node_tree
    bg = next(n for n in nt.nodes if n.type == "BACKGROUND")
    out = next(n for n in nt.nodes if n.type == "OUTPUT_WORLD")
    mode = _wp(p, "world_mode", "solid")
    strength = float(_wp(p, "world_strength", 1.0))
    col = _wp(p, "world", [0.004, 0.004, 0.005])
    bg.inputs[0].default_value = (*col, 1)
    bg.inputs[1].default_value = strength if mode != "solid" else 1.0
    if mode == "gradient_horizon":
        tc = nt.nodes.new("ShaderNodeTexCoord")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        nt.links.new(tc.outputs["Generated"], sep.inputs[0])
        nt.links.new(sep.outputs["Z"], ramp.inputs["Fac"])
        el = ramp.color_ramp.elements
        el[0].position, el[1].position = 0.5, 0.78           # Generated Z: 0.5 = horizon, 1 = zenith
        el[0].color = (*_wp(p, "horizon", [0.10, 0.12, 0.16]), 1)
        el[1].color = (*_wp(p, "zenith", [0.01, 0.015, 0.03]), 1)
        nt.links.new(ramp.outputs["Color"], bg.inputs[0])
    elif mode == "nishita_sky":
        sky = nt.nodes.new("ShaderNodeTexSky")
        types = [i.identifier for i in sky.bl_rna.properties["sky_type"].enum_items]
        for want in ("MULTIPLE_SCATTERING", "NISHITA", "SINGLE_SCATTERING", "HOSEK_WILKIE"):
            if want in types:
                sky.sky_type = want
                break
        if hasattr(sky, "sun_disc"):   # the disc's huge radiance turns a world volume black (NaN) in EEVEE
            sky.sun_disc = bool(_wp(p, "sun_disc", False))
        for k, v in (("sun_elevation", math.radians(_wp(p, "sun_elevation", 4.0))),
                     ("sun_rotation", math.radians(_wp(p, "sun_rotation", 200.0))), ("sun_intensity", _wp(p, "sun_intensity", 0.6))):
            if hasattr(sky, k):
                setattr(sky, k, v)
        nt.links.new(sky.outputs["Color"], bg.inputs[0])
    elif mode == "hdri":
        f = LIBRARY / "hdri" / str(_wp(p, "hdri", ""))
        if f.is_file():
            env = nt.nodes.new("ShaderNodeTexEnvironment")
            env.image = bpy.data.images.load(str(f))
            nt.links.new(env.outputs["Color"], bg.inputs[0])
        else:
            print(f"WARN hdri {f} missing; using the solid world colour", flush=True)
    dens = float(_wp(p, "fog_density", 0.0))
    if dens > 0:
        vs = nt.nodes.new("ShaderNodeVolumePrincipled")
        vs.inputs["Color"].default_value = (*_wp(p, "fog_color", [0.55, 0.6, 0.7]), 1)
        vs.inputs["Density"].default_value = dens
        if "Anisotropy" in vs.inputs:
            vs.inputs["Anisotropy"].default_value = float(_wp(p, "fog_anisotropy", 0.35))   # forward scatter: light shafts
        nt.links.new(vs.outputs[0], out.inputs["Volume"])
        ee = S.eevee
        for k, v in (("volumetric_start", float(_wp(p, "fog_start", 0.5))), ("volumetric_end", float(_wp(p, "fog_end", 60.0))),
                     ("volumetric_tile_size", "8"), ("volumetric_samples", 48),
                     ("use_volumetric_shadows", bool(_wp(p, "fog_shadows", True))),
                     ("volumetric_shadow_samples", 16), ("volumetric_light_clamp", float(_wp(p, "fog_light_clamp", 20.0)))):
            if hasattr(ee, k):
                try:
                    setattr(ee, k, v)
                except Exception:
                    pass


setup_render()


# ============================================================================ helpers
def smooth(obj):
    try:
        obj.data.shade_smooth()
    except Exception:
        for p in obj.data.polygons:
            p.use_smooth = True


def link_new(name, data):
    o = bpy.data.objects.new(name, data)
    S.collection.objects.link(o)
    return o


def prim(kind, name, size=1.0, loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1), mat=None, sm=True, **kw):
    ops = bpy.ops.mesh
    sg = STYLE_CTX.segs        # lowpoly styles cap the segment count of every round primitive
    if kind == "cube":   # `scale` is interpreted as half-extents (edge = 2 * size * scale)
        ops.primitive_cube_add(size=2.0 * size, location=loc)
    elif kind == "sphere":
        ops.primitive_uv_sphere_add(radius=size, location=loc, segments=sg(kw.get("seg", 48), 12), ring_count=sg(kw.get("rings", 24), 7))
    elif kind == "ico":
        ops.primitive_ico_sphere_add(radius=size, location=loc, subdivisions=kw.get("subdiv", 2))
    elif kind == "cyl":
        ops.primitive_cylinder_add(radius=size, depth=kw.get("depth", 1.0), location=loc, vertices=sg(kw.get("verts", 48), 10))
    elif kind == "cone":
        ops.primitive_cone_add(radius1=size, radius2=kw.get("r2", 0.0), depth=kw.get("depth", 1.0), location=loc, vertices=sg(kw.get("verts", 48), 10))
    elif kind == "plane":
        ops.primitive_plane_add(size=size, location=loc)
    elif kind == "torus":
        ops.primitive_torus_add(major_radius=size, minor_radius=kw.get("minor", 0.05), location=loc,
                                major_segments=sg(64, 20), minor_segments=sg(16, 6))
    o = bpy.context.active_object
    o.name = name
    o.rotation_euler = Euler([math.radians(a) for a in rot])
    o.scale = scale
    if mat is not None:
        o.data.materials.append(mat)
    if sm and kind != "plane" and kind != "cube":
        smooth(o)
    return o


def bevel(o, w=0.01, seg=4):
    m = o.modifiers.new("bev", "BEVEL")
    m.width, m.segments = w, seg
    try:
        m.limit_method = "NONE"
    except Exception:
        pass
    smooth(o)
    return o


def parent(child, par):
    # matrix_world is stale until a depsgraph update; for unparented parents matrix_basis is exact
    if par.parent is None:
        m = par.matrix_basis.copy()
    else:
        bpy.context.view_layer.update()
        m = par.matrix_world.copy()
    child.parent = par
    child.matrix_parent_inverse = m.inverted()


MATS = {}


def mat(name, color=(0.8, 0.8, 0.8), rough=0.5, metal=0.0, emit=None, estr=0.0, trans=0.0, ior=1.45,
        sss=0.0, alpha=1.0, coat=0.0, spec=0.5):
    key = (name, tuple(color), rough, metal, tuple(emit) if emit else None, estr, trans, sss, alpha)
    if key in MATS:
        return MATS[key]
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    b = m.node_tree.nodes.get("Principled BSDF")

    def put(k, v):
        if k in b.inputs:
            b.inputs[k].default_value = v
    put("Base Color", (*color, 1)); put("Roughness", rough); put("Metallic", metal); put("IOR", ior)
    put("Transmission Weight", trans); put("Subsurface Weight", sss); put("Coat Weight", coat)
    put("Specular IOR Level", spec)
    if sss:
        put("Subsurface Radius", (0.6, 0.4, 0.3))
    if emit is not None:
        put("Emission Color", (*emit, 1)); put("Emission Strength", estr)
    if alpha < 1:
        put("Alpha", alpha)
    if trans > 0 or alpha < 1:
        for k, v in (("use_raytrace_refraction", True), ("use_screen_refraction", True)):
            if hasattr(m, k):
                try:
                    setattr(m, k, v)
                except Exception:
                    pass
        if hasattr(m, "surface_render_method"):
            try:
                m.surface_render_method = "DITHERED" if alpha >= 1 else "BLENDED"
            except Exception:
                pass
    MATS[key] = m
    return m


def node_mat(name, build):
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    build(nt, nt.nodes.get("Principled BSDF"))
    return m


def wood_mat(name="wood", c1=(0.07, 0.035, 0.015), c2=(0.19, 0.095, 0.04), rough=0.45, scale=6.0):
    def build(nt, b):
        n = nt.nodes
        tc = n.new("ShaderNodeTexCoord")
        mp = n.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (scale * 0.15, scale, scale)
        wv = n.new("ShaderNodeTexWave"); wv.inputs["Scale"].default_value = 2.0
        wv.inputs["Distortion"].default_value = 6.0; wv.inputs["Detail"].default_value = 3.0
        ns = n.new("ShaderNodeTexNoise"); ns.inputs["Scale"].default_value = 40.0
        mix = n.new("ShaderNodeMix"); mix.data_type = "RGBA"
        mix.inputs[6].default_value = (*c1, 1); mix.inputs[7].default_value = (*c2, 1)
        mth = n.new("ShaderNodeMath"); mth.operation = "MULTIPLY_ADD"
        mth.inputs[1].default_value = 0.8; mth.inputs[2].default_value = 0.1
        nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], wv.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], ns.inputs["Vector"])
        nt.links.new(wv.outputs["Fac"], mth.inputs[0])
        nt.links.new(mth.outputs[0], mix.inputs[0])
        nt.links.new(mix.outputs[2], b.inputs["Base Color"])
        b.inputs["Roughness"].default_value = rough
        bump = n.new("ShaderNodeBump"); bump.inputs["Strength"].default_value = 0.15
        nt.links.new(ns.outputs["Fac"], bump.inputs["Height"]); nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return node_mat(name, build)


def ice_mat(name="ice", tint=(0.78, 0.9, 0.97), rough=0.05, frost=0.35):
    def build(nt, b):
        n = nt.nodes
        b.inputs["Base Color"].default_value = (*tint, 1)
        b.inputs["Transmission Weight"].default_value = 0.75 - frost * 0.4
        if "Subsurface Weight" in b.inputs:
            b.inputs["Subsurface Weight"].default_value = 0.25 + frost * 0.3
            b.inputs["Subsurface Radius"].default_value = (0.3, 0.6, 1.0)
        b.inputs["IOR"].default_value = 1.31
        b.inputs["Roughness"].default_value = rough
        ns = n.new("ShaderNodeTexNoise"); ns.inputs["Scale"].default_value = 18.0; ns.inputs["Detail"].default_value = 8.0
        bump = n.new("ShaderNodeBump"); bump.inputs["Strength"].default_value = 0.08
        nt.links.new(ns.outputs["Fac"], bump.inputs["Height"]); nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
        if "Emission Color" in b.inputs:
            b.inputs["Emission Color"].default_value = (0.35, 0.65, 0.9, 1); b.inputs["Emission Strength"].default_value = 0.12
    m = node_mat(name, build)
    for k in ("use_raytrace_refraction", "use_screen_refraction"):
        if hasattr(m, k):
            try:
                setattr(m, k, True)
            except Exception:
                pass
    return m


def icy_ground_mat(name="icy_ground"):
    """Dark asphalt with sharply separated glossy ice patches and matte frost (reads as 'icy' under a lamp)."""
    def build(nt, b):
        n = nt.nodes
        tc = n.new("ShaderNodeTexCoord")
        ns = n.new("ShaderNodeTexNoise"); ns.inputs["Scale"].default_value = 9.0; ns.inputs["Detail"].default_value = 6.0
        ramp = n.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].position = 0.3; ramp.color_ramp.elements[0].color = (0.028, 0.03, 0.036, 1)
        ramp.color_ramp.elements[1].position = 0.7; ramp.color_ramp.elements[1].color = (0.075, 0.085, 0.10, 1)
        nt.links.new(tc.outputs["Object"], ns.inputs["Vector"])
        nt.links.new(ns.outputs["Fac"], ramp.inputs["Fac"]); nt.links.new(ramp.outputs["Color"], b.inputs["Base Color"])
        patch = n.new("ShaderNodeTexNoise"); patch.inputs["Scale"].default_value = 0.9; patch.inputs["Detail"].default_value = 3.0
        rr = n.new("ShaderNodeValToRGB"); rr.color_ramp.interpolation = "EASE"
        rr.color_ramp.elements[0].position = 0.47; rr.color_ramp.elements[0].color = (0.05, 0.05, 0.05, 1)
        rr.color_ramp.elements[1].position = 0.53; rr.color_ramp.elements[1].color = (0.5, 0.5, 0.5, 1)
        nt.links.new(tc.outputs["Object"], patch.inputs["Vector"])
        nt.links.new(patch.outputs["Fac"], rr.inputs["Fac"]); nt.links.new(rr.outputs["Color"], b.inputs["Roughness"])
        n2 = n.new("ShaderNodeTexNoise"); n2.inputs["Scale"].default_value = 80.0
        bump = n.new("ShaderNodeBump"); bump.inputs["Strength"].default_value = 0.04
        nt.links.new(n2.outputs["Fac"], bump.inputs["Height"]); nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
        if "Coat Weight" in b.inputs:
            b.inputs["Coat Weight"].default_value = 0.3
    return node_mat(name, build)


def image_mat(name, path, rough=0.75, emit=0.0, alpha=False):
    def build(nt, b):
        n = nt.nodes
        tex = n.new("ShaderNodeTexImage")
        tex.image = bpy.data.images.load(path)
        tex.interpolation = "Cubic"
        nt.links.new(tex.outputs["Color"], b.inputs["Base Color"])
        b.inputs["Roughness"].default_value = rough
        if alpha:
            nt.links.new(tex.outputs["Alpha"], b.inputs["Alpha"])
        if emit:
            nt.links.new(tex.outputs["Color"], b.inputs["Emission Color"])
            b.inputs["Emission Strength"].default_value = emit
    m = node_mat(name, build)
    if alpha and hasattr(m, "surface_render_method"):
        m.surface_render_method = "BLENDED"
    return m


def light(kind, name, loc, energy, color=(1, 1, 1), size=0.5, look_at=None, spot=45, blend=0.4, shadow=True, spec=1.0):
    ld = bpy.data.lights.new(name, kind)
    ld.energy = energy
    ld.specular_factor = spec   # 0 for fake fills: their mirror image on glossy floors reads as a glowing ball
    ld.color = color
    if kind == "AREA":
        ld.size = size
    elif kind in ("POINT", "SPOT"):
        ld.shadow_soft_size = size
    if kind == "SPOT":
        ld.spot_size = math.radians(spot); ld.spot_blend = blend
    try:
        ld.use_shadow = shadow
    except Exception:
        pass
    o = link_new(name, ld)
    o.location = loc
    if look_at is not None:
        d = Vector(look_at) - Vector(loc)
        o.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    return o


UPDATERS = []      # fn(t) called every frame before actions (idle animation)
POST = []          # fn(t) called every frame after actions (things that follow animated objects, e.g. limbs)
VALUE = {}         # name -> fn(v) for "value" actions
OBJ = {}           # name -> object
MOTES = []         # (object, radius): floating particles, culled when they get too close to the lens
MOTE_CULL = 60.0   # hide a mote when radius / distance > 1 / MOTE_CULL (it would fill the frame as a blurry ball)


def register(name, o):
    OBJ[name] = o
    return o


SUPPORTS = {}      # name -> object: surfaces props rest on (desk top, floor, ground, table): place_on targets + collision
ATOMS = {}         # lattice -> [(molecule empty, [(sphere object, radius)])]: collision-checked as exact spheres


def support(name, o):
    SUPPORTS[name] = o
    OBJ.setdefault(name, o)
    return o


# ============================================================================ sets
def dust_motes(center, extent, n=40, color=(1.0, 0.8, 0.55), strength=2.5, r=0.0012):
    m = mat("mote", (1, 1, 1), emit=color, estr=strength)
    motes = []
    for i in range(n):
        p = Vector(center) + Vector([random.uniform(-e, e) for e in extent])
        rr = r * random.uniform(0.6, 1.4)
        o = prim("sphere", f"mote{i}", size=rr, loc=p, mat=m, seg=8, rings=6)
        motes.append((o, p.copy(), random.uniform(0, 6.28), random.uniform(0.2, 0.6)))
        MOTES.append((o, rr))

    def upd(t):
        for o, p, ph, sp in motes:
            o.location = p + Vector((0.03 * math.sin(t * sp + ph), 0.02 * math.cos(t * sp * 0.7 + ph), 0.015 * t * sp))
    UPDATERS.append(upd)


def set_dark_desk(p):
    top = support("desk", prim("cube", "desk", loc=(0, 0, -0.025), scale=(3.0, 2.0, 0.025), mat=wood_mat(scale=p.get("wood_scale", 5))))
    back = prim("plane", "backwall", size=8, loc=(0, 3.5, 1.5), rot=(90, 0, 0), mat=mat("wall", (0.012, 0.011, 0.01), rough=0.9))
    kc = p.get("key_color", STYLE.get("key_color", [1.0, 0.72, 0.42]))
    light("AREA", "key", p.get("key_pos", (-1.2, -0.8, 1.6)), p.get("key_energy", 160), kc, size=0.6, look_at=(0, 0.2, 0))
    pc = p.get("pool_at", [0.8, 0.15])
    light("SPOT", "pool", (pc[0], pc[1] - 0.3, 2.2), p.get("pool_energy", 420), kc, size=0.2, look_at=(pc[0], pc[1], 0), spot=75, blend=0.9)
    rc = p.get("rim_color", STYLE.get("rim_color", [0.45, 0.7, 1.0]))
    light("AREA", "rim", (1.4, 1.8, 0.9), p.get("rim_energy", 60), rc, size=1.2, look_at=(0, 0, 0.1))
    if p.get("dust", True):
        dust_motes((0, 0.2, 0.35), (0.9, 0.7, 0.3))


def set_night_street(p):
    g = support("ground", prim("plane", "ground", size=40, mat=icy_ground_mat()))
    snow = mat("snow", (0.75, 0.78, 0.82), rough=0.85, sss=0.2)
    for i in range(16):
        side = -1 if i % 2 else 1
        x = side * random.uniform(1.6, 3.0)
        y = random.uniform(1.5, 12)
        sz = random.uniform(0.3, 0.8)   # mounds (top ~0.25*size above ground), not flat discs
        o = prim("sphere", f"snow{i}", size=sz, loc=(x, y, -0.1 * sz), scale=(1.6, 1.2, 0.35), mat=snow)
    curb = prim("cube", "curb", loc=(-1.5, 5, 0.06), scale=(0.15, 12, 0.06), mat=mat("curb", (0.08, 0.08, 0.09), rough=0.7))
    pole_m = mat("pole", (0.03, 0.03, 0.035), rough=0.4, metal=0.8)
    prim("cyl", "lamppole", size=0.06, depth=4.2, loc=(-2.0, 6.0, 2.1), mat=pole_m)
    prim("sphere", "lampbulb", size=0.16, loc=(-1.75, 6.0, 4.1), mat=mat("bulb", (1, 1, 1), emit=(1.0, 0.75, 0.45), estr=40))
    light("SPOT", "lamp", (-1.75, 6.0, 4.0), p.get("lamp_energy", 4500), (1.0, 0.72, 0.42), size=0.15,
          look_at=(-0.6, 3.0, 0), spot=80, blend=0.7)
    light("SPOT", "spill", (-1.0, 2.4, 3.6), p.get("spill_energy", 900), (1.0, 0.7, 0.4), size=0.4,
          look_at=(0.0, 0.6, 0), spot=60, blend=0.9, spec=p.get("spill_spec", 0.0))
    light("AREA", "moon", (4, -4, 6), p.get("moon_energy", 260), (0.5, 0.65, 1.0), size=4, look_at=(0, 3, 0))
    if p.get("glint"):   # specular-only soft card placed at the camera's mirror point: glossy ice shows a sheen
        g = p["glint"]
        gl = light("AREA", "glint", g, p.get("glint_energy", 60), (0.75, 0.85, 1.0), size=p.get("glint_size", 1.2),
                   look_at=(g[0], g[1], 0), shadow=False)
        gl.data.diffuse_factor = 0.0
        gl.data.shape = "DISK"
    for i in range(14):  # distant bokeh lights
        c = random.choice([(1.0, 0.7, 0.4), (1.0, 0.85, 0.6), (0.6, 0.75, 1.0), (1.0, 0.5, 0.3)])
        prim("sphere", f"far{i}", size=0.08, loc=(random.uniform(-8, 8), random.uniform(18, 30), random.uniform(0.5, 4)),
             mat=mat(f"farm{i % 4}", (1, 1, 1), emit=c, estr=25), seg=12, rings=8)
    if p.get("snowfall", True):
        dust_motes((0, 3, 1.2), (3, 4, 1.2), n=120, color=(0.85, 0.9, 1.0), strength=1.5, r=0.006)


def set_stage(p):
    floor_c = p.get("floor", [0.02, 0.025, 0.03])
    support("floor", prim("plane", "floor", size=20, mat=mat("stagefloor", floor_c, rough=0.25, coat=0.3)))
    cur = p.get("curtain", STYLE.get("curtain", [0.03, 0.11, 0.16]))
    cm = mat("curtain", cur, rough=0.8, sss=0.05)
    bpy.ops.mesh.primitive_plane_add(size=1, location=(0, 4, 3))
    c = bpy.context.active_object; c.name = "curtain"; c.scale = (14, 6, 1); c.rotation_euler = (math.radians(90), 0, 0)
    bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.subdivide(number_cuts=120); bpy.ops.object.mode_set(mode="OBJECT")
    for v in c.data.vertices:
        v.co.z += 0.035 * math.sin(v.co.x * 60.0)
    c.data.materials.append(cm); smooth(c)
    light("SPOT", "spot", (p.get("spot_x", 0.0), -1.0, 6.0), p.get("spot_energy", 2600), p.get("spot_color", [1.0, 0.9, 0.78]), size=0.3,
          look_at=(p.get("spot_x", 0.0), 0.4, 0), spot=26, blend=0.35)
    light("AREA", "wash", (0, 1, 4), p.get("wash_energy", 120), cur and [min(1, c_ * 4 + 0.2) for c_ in cur], size=6, look_at=(0, 4, 2))
    light("AREA", "fill", (-3, -3, 2), 30, (0.6, 0.75, 1.0), size=2, look_at=(0, 0, 0.5))


def set_room(p):
    support("floor", prim("plane", "floor", size=12, mat=wood_mat("floorwood", (0.10, 0.05, 0.025), (0.2, 0.11, 0.05), scale=3)))
    wall_c = p.get("wall", [0.04, 0.07, 0.05])
    prim("plane", "wall", size=12, loc=(0, 3, 3), rot=(90, 0, 0), mat=mat("wall", wall_c, rough=0.85))
    prim("plane", "wainscot", size=1, loc=(0, 2.98, 0.45), rot=(90, 0, 0), scale=(12, 0.9, 1), mat=mat("wains", (0.08, 0.045, 0.025), rough=0.6))
    win = prim("plane", "window", size=1, loc=(1.8, 2.97, 1.9), rot=(90, 0, 0), scale=(1.0, 1.5, 1),
               mat=mat("winglow", (0.4, 0.55, 0.8), emit=(0.35, 0.5, 0.85), estr=1.2))
    frame_m = mat("winframe", (0.05, 0.03, 0.02), rough=0.6)
    prim("cube", "winbar_v", loc=(1.8, 2.95, 1.9), scale=(0.02, 0.02, 0.75), mat=frame_m)
    prim("cube", "winbar_h", loc=(1.8, 2.95, 1.9), scale=(0.5, 0.02, 0.02), mat=frame_m)
    light("AREA", "moonwin", (1.8, 2.6, 1.9), 25, (0.55, 0.7, 1.0), size=1.2, look_at=(0, 0, 0.8))
    if p.get("table", True):
        tw = wood_mat("tablewood", (0.14, 0.07, 0.03), (0.26, 0.13, 0.06), scale=4)
        support("table", prim("cube", "table", loc=(0, 0.3, 0.74), scale=(0.7, 0.4, 0.025), mat=tw))
        for i, (x, y) in enumerate([(-0.62, 0.0), (0.62, 0.0), (-0.62, 0.6), (0.62, 0.6)]):
            prim("cyl", f"tleg{i}", size=0.03, depth=0.74, loc=(x, y, 0.37), mat=tw)
    if p.get("candle", True):
        build_candle("candle", (p.get("candle_x", -0.45), 0.35, 0.765))
    light("AREA", "fillroom", (-2, -2.5, 2.2), p.get("fill_energy", 160), (1.0, 0.8, 0.6), size=2, look_at=(0, 0.3, 0.9))
    light("SPOT", "roomkey", (-1.2, -1.0, 2.6), p.get("key_energy", 600), (1.0, 0.75, 0.5), size=0.3, look_at=(0, 0.4, 0.8), spot=50, blend=0.8)
    dust_motes((0, 0.3, 1.2), (1.0, 0.6, 0.5), n=30, r=0.004, strength=1.5)


def set_void_micro(p):
    prim("plane", "void_back", size=30, loc=(0, 6, 0), rot=(90, 0, 0), mat=mat("vb", p.get("back", [0.006, 0.012, 0.02]), rough=1))
    light("AREA", "key", (-2.5, -2.5, 3.0), p.get("key_energy", 300), p.get("key_color", [0.55, 0.85, 1.0]), size=3, look_at=(0, 0, 0))
    light("AREA", "rim", (2.5, 2.0, 2.0), p.get("rim_energy", 250), p.get("rim_color", [1.0, 0.7, 0.4]), size=2, look_at=(0, 0, 0))
    light("AREA", "top", (0, 0, 5), 80, (0.8, 0.9, 1.0), size=4, look_at=(0, 0, 0))


SETS = dict(dark_desk=set_dark_desk, night_street=set_night_street, stage=set_stage, room=set_room,
            void_micro=set_void_micro)


# ============================================================================ props
def build_candle(name, loc):
    wax = mat("wax", (0.85, 0.78, 0.62), rough=0.5, sss=0.4)
    base = prim("cyl", name, size=0.025, depth=0.16, loc=(loc[0], loc[1], loc[2] + 0.08), mat=wax)
    fl = prim("sphere", name + ".flame", size=0.012, loc=(loc[0], loc[1], loc[2] + 0.18), scale=(1, 1, 2.2),
              mat=mat("flame", (1, 0.8, 0.4), emit=(1.0, 0.62, 0.22), estr=60), seg=16, rings=8)
    L = light("POINT", name + ".light", (loc[0], loc[1], loc[2] + 0.22), 30, (1.0, 0.62, 0.3), size=0.02)

    def upd(t):
        f = 1 + 0.12 * math.sin(t * 13.0) + 0.08 * math.sin(t * 29.0 + 1.3)
        L.data.energy = 30 * f
        fl.scale = (1, 1, 2.2 * (0.95 + 0.05 * f))
    UPDATERS.append(upd)
    return base


def peg_doll(name, at, p):
    """Figure in the style's character archetype (StyleContext): wooden_peg (V1), clay_figurine (rounder, soft
    clay skin), architectural_scale_figure (faceless one-material model figure: no eyes, hair, hat or clothes),
    stylized_lowpoly (faceted ico head, no nose). The registered parts (root, .armL/.armR, .head) are the same
    for every archetype, so storyboard actions work in any style."""
    arch = STYLE_CTX.archetype()
    scale_fig, clay, lowpoly = arch == "architectural_scale_figure", arch == "clay_figurine", arch == "stylized_lowpoly"
    h = p.get("height", 0.12)
    body_c = p.get("body", [0.08, 0.08, 0.1])
    skin = p.get("skin", [0.78, 0.6, 0.44])
    root = link_new(name, None); root.location = at; root.empty_display_size = 0.02
    bm = mat(f"{name}.cloth", body_c, rough=0.75)
    sm = mat("pegskin", skin, rough=0.7 if clay else 0.55, sss=0.35 if clay else 0.15)
    if scale_fig:       # one card-white material for the whole figure
        bm = sm = mat("scalefig", STYLE_CTX.palette("surface_primary", [0.86, 0.85, 0.82]), rough=0.85)
    r = h * (0.15 if scale_fig else 0.2)
    body = prim("cyl", f"{name}.body", size=r, depth=h * 0.62, loc=(at[0], at[1], at[2] + h * 0.31), mat=bm)
    bevel(body, r * (0.6 if clay else 0.35), 5)
    clothes = []
    if p.get("shirt", None) and not scale_fig:
        clothes.append(prim("cube", f"{name}.shirt", loc=(at[0], at[1] - r * 0.98, at[2] + h * 0.45), scale=(r * 0.22, 0.002, h * 0.14),
                            mat=mat("shirt", p["shirt"], rough=0.7)))
    hr = h * (0.15 if scale_fig else 0.2)
    if lowpoly:
        head = prim("ico", f"{name}.head", size=hr, loc=(at[0], at[1], at[2] + h * 0.8), mat=sm, subdiv=1)
    else:
        head = prim("sphere", f"{name}.head", size=hr, loc=(at[0], at[1], at[2] + h * 0.8), mat=sm)
    if not scale_fig:
        eye = mat("pegeye", (0.01, 0.01, 0.012), rough=0.2, coat=0.6)
        for sx in (-1, 1):
            e = prim("sphere", f"{name}.eye{sx}", size=h * 0.022, loc=(at[0] + sx * h * 0.065, at[1] - h * 0.185, at[2] + h * 0.82),
                     scale=(1, 0.6, 1.15), mat=eye, seg=16, rings=8)
            parent(e, head)
    if not (scale_fig or lowpoly):
        nose = prim("sphere", f"{name}.nose", size=h * 0.03, loc=(at[0], at[1] - h * 0.2, at[2] + h * 0.78), mat=sm, seg=16, rings=8)
        parent(nose, head)
    if clay:
        for o in (body, head):
            sd = o.modifiers.new("clay_sub", "SUBSURF"); sd.levels = sd.render_levels = 1
    if scale_fig:
        p = {k: v for k, v in p.items() if k not in ("hair", "sideburns", "hat", "scarf")}
    hair = p.get("hair")
    if hair:
        hm = mat(f"{name}.hairm", p.get("hair_color", [0.12, 0.07, 0.04]), rough=0.8)
        cap = prim("sphere", f"{name}.hair", size=h * 0.205, loc=(at[0], at[1] + h * 0.015, at[2] + h * 0.84), scale=(1.02, 1.0, 0.75), mat=hm)
        parent(cap, head)
        if hair == "sides":   # bald on top, hair at the sides (older man)
            cap.scale = (1.04, 1.02, 0.55); cap.location.z -= h * 0.06
    if p.get("sideburns"):
        hm = mat(f"{name}.sbm", p.get("hair_color", [0.12, 0.07, 0.04]), rough=0.8)
        for sx in (-1, 1):
            sb = prim("sphere", f"{name}.sb{sx}", size=h * 0.05, loc=(at[0] + sx * h * 0.17, at[1] - h * 0.04, at[2] + h * 0.76),
                      scale=(0.5, 0.8, 1.5), mat=hm, seg=16, rings=8)
            parent(sb, head)
    if p.get("hat") == "top":
        hm = mat("tophat", (0.02, 0.02, 0.022), rough=0.5)
        b1 = prim("cyl", f"{name}.brim", size=h * 0.26, depth=h * 0.015, loc=(at[0], at[1], at[2] + h * 0.96), mat=hm)
        b2 = prim("cyl", f"{name}.crown", size=h * 0.16, depth=h * 0.22, loc=(at[0], at[1], at[2] + h * 1.07), mat=hm)
        parent(b1, head); parent(b2, head)
    if p.get("scarf"):
        clothes.append(prim("torus", f"{name}.scarf", size=r * 0.75, minor=r * 0.25, loc=(at[0], at[1], at[2] + h * 0.6),
                            mat=mat("scarf", p["scarf"], rough=0.9)))
    arms = {}
    ax = r * (1.0 + 0.22 + 0.04)      # shoulder outside the body: arm radius 0.22 r + a small gap (V1: 1.05 r clipped the chest)
    for sx in (-1, 1):
        pivot = link_new(f"{name}.arm{'L' if sx < 0 else 'R'}", None)
        pivot.location = (at[0] + sx * ax, at[1], at[2] + h * 0.55)
        a = prim("cyl", f"{name}.armmesh{sx}", size=r * 0.22, depth=h * 0.32, loc=(at[0] + sx * ax, at[1], at[2] + h * 0.55 - h * 0.15), mat=bm)
        bevel(a, r * 0.1, 3)
        parent(a, pivot)
        hand = prim("sphere", f"{name}.hand{sx}", size=r * 0.26, loc=(at[0] + sx * ax, at[1], at[2] + h * 0.55 - h * 0.31), mat=sm, seg=16, rings=8)
        parent(hand, pivot)
        arms[sx] = pivot
    for o in [body, head] + clothes + list(arms.values()):
        parent(o, root)          # every part follows the root (V1: shirt and scarf stayed behind when the figure moved)
    for n_, o in ((f"{name}.armL", arms[-1]), (f"{name}.armR", arms[1]), (f"{name}.head", head)):
        register(n_, o)
    # gentle breathing / head idle
    ph = random.uniform(0, 6)

    def upd(t):
        head.rotation_euler[1] = 0.04 * math.sin(t * 0.9 + ph)
    UPDATERS.append(upd)
    return root


def mascot_icecube(name, at, p):
    s = p.get("size", 0.5)
    root = link_new(name, None); root.location = at
    body = prim("cube", f"{name}.body", loc=(at[0], at[1], at[2] + s / 2), scale=(s / 2, s / 2, s / 2),
                mat=ice_mat("mascot_ice", (0.72, 0.88, 0.98), rough=0.12, frost=0.3))
    bevel(body, s * 0.12, 6)
    core = prim("cube", f"{name}.core", loc=(at[0], at[1], at[2] + s / 2), scale=(s * 0.36, s * 0.36, s * 0.36),
                mat=mat("icecore", (0.6, 0.82, 1.0), rough=0.3, emit=(0.4, 0.7, 1.0), estr=0.6))
    bevel(core, s * 0.1, 4)
    white = mat("eyewhite", (0.95, 0.95, 0.95), rough=0.3)
    pupil = mat("pupil", (0.01, 0.01, 0.015), rough=0.1, coat=1.0)
    eyes = []
    for sx in (-1, 1):
        ew = prim("sphere", f"{name}.eye{sx}", size=s * 0.13, loc=(at[0] + sx * s * 0.17, at[1] - s * 0.5, at[2] + s * 0.62),
                  scale=(1, 0.45, 1.2), mat=white, seg=32, rings=16)
        pu = prim("sphere", f"{name}.pupil{sx}", size=s * 0.065, loc=(at[0] + sx * s * 0.17, at[1] - s * 0.56, at[2] + s * 0.6),
                  scale=(1, 0.4, 1.2), mat=pupil, seg=24, rings=12)
        hl = prim("sphere", f"{name}.hl{sx}", size=s * 0.018, loc=(at[0] + sx * s * 0.17 + s * 0.025, at[1] - s * 0.585, at[2] + s * 0.64),
                  mat=mat("hl", (1, 1, 1), emit=(1, 1, 1), estr=4), seg=12, rings=6)
        parent(pu, ew); parent(hl, ew)
        eyes.append(ew)
    blush = mat("blush", (1.0, 0.45, 0.5), rough=0.6, alpha=0.6)
    for sx in (-1, 1):
        b = prim("sphere", f"{name}.blush{sx}", size=s * 0.05, loc=(at[0] + sx * s * 0.3, at[1] - s * 0.505, at[2] + s * 0.45),
                 scale=(1.4, 0.2, 0.8), mat=blush, seg=16, rings=8)
        parent(b, body)
    for o in [body, core] + eyes:
        parent(o, root)
    base_z = [e.scale[2] for e in eyes]
    ph = random.uniform(0, 3)

    def upd(t):
        blink = 1.0
        for bt in p.get("blinks", [1.2, 3.6]):
            if 0 <= t - bt < 0.16:
                blink = 0.12
        for e, z in zip(eyes, base_z):
            e.scale[2] = z * blink
        root.location.z = at[2] + 0.012 * s * math.sin(t * 2.2 + ph)
    UPDATERS.append(upd)
    return root


def ice_block(name, at, p):
    sz = p.get("size", [0.12, 0.12, 0.1])
    o = prim("cube", name, loc=(at[0], at[1], at[2] + sz[2] / 2), scale=(sz[0] / 2, sz[1] / 2, sz[2] / 2),
             mat=ice_mat(f"{name}.m", rough=p.get("rough", 0.06), frost=p.get("frost", 0.0)))
    bevel(o, min(sz) * 0.12, 5)
    if p.get("inner_glow", True):
        g = prim("cube", name + ".glow", loc=o.location, scale=(sz[0] * 0.3, sz[1] * 0.3, sz[2] * 0.3),
                 mat=mat("iceglow", (0.6, 0.85, 1), emit=(0.45, 0.75, 1.0), estr=p.get("glow", 0.8)))
        bevel(g, min(sz) * 0.08, 3); parent(g, o)
    if p.get("film", False):   # thin glowing "liquid-like" film on top
        f = prim("cube", name + ".film", loc=(at[0], at[1], at[2] + sz[2] + 0.0015), scale=(sz[0] / 2 * 0.96, sz[1] / 2 * 0.96, 0.0015),
                 mat=mat("filmglow", (0.5, 0.85, 1.0), emit=(0.35, 0.8, 1.0), estr=0.0, alpha=0.9))
        bevel(f, 0.001, 2); parent(f, o)
        fm = f.data.materials[0].node_tree.nodes.get("Principled BSDF")
        VALUE[name + ".film"] = lambda v: fm.inputs["Emission Strength"].__setattr__("default_value", float(v))
    return o


def shoe(name, at, p):
    root = link_new(name, None); root.location = at
    col = p.get("color", [0.72, 0.70, 0.66])
    upper_m = mat(f"{name}.up", col, rough=0.55)
    sole = prim("cube", f"{name}.sole", loc=(at[0], at[1], at[2] + 0.014), scale=(0.048, 0.135, 0.014),
                mat=mat("sole", p.get("sole", [0.85, 0.42, 0.12]), rough=0.6))
    bevel(sole, 0.012, 4)
    toe = prim("sphere", f"{name}.toe", size=1, loc=(at[0], at[1] - 0.065, at[2] + 0.038), scale=(0.046, 0.075, 0.03), mat=upper_m)
    body = prim("cube", f"{name}.body", loc=(at[0], at[1] + 0.035, at[2] + 0.055), scale=(0.045, 0.085, 0.04), mat=upper_m)
    bevel(body, 0.03, 6)
    cuff = prim("cyl", f"{name}.cuff", size=0.036, depth=0.05, loc=(at[0], at[1] + 0.07, at[2] + 0.105),
                mat=mat("cuffdark", (0.08, 0.08, 0.09), rough=0.7))
    white = mat("lace", (0.95, 0.95, 0.95), rough=0.6)
    tongue = prim("cube", f"{name}.lace", loc=(at[0], at[1] - 0.005, at[2] + 0.093), rot=(-18, 0, 0), scale=(0.022, 0.04, 0.004),
                  mat=mat(f"{name}.tg", [c * 0.8 for c in col], rough=0.7))
    mid = prim("cube", f"{name}.mid", loc=(at[0], at[1], at[2] + 0.031), scale=(0.049, 0.137, 0.005), mat=white)
    bevel(mid, 0.004, 3)
    band = prim("cube", f"{name}.band", loc=(at[0], at[1] + 0.02, at[2] + 0.05), scale=(0.0465, 0.075, 0.011),
                mat=mat(f"{name}.acc", p.get("accent", [0.10, 0.30, 0.70]), rough=0.5))
    bevel(band, 0.006, 3)
    parts = [sole, toe, body, cuff, tongue, mid, band]
    for k in range(4):   # lace bars across the instep (read the shoe's direction from above)
        yy = at[1] - 0.035 + k * 0.021
        parts.append(prim("cube", f"{name}.bar{k}", loc=(at[0], yy, at[2] + 0.088 + k * 0.006), rot=(-18, 0, 0),
                          scale=(0.026, 0.0035, 0.003), mat=white))
    for o in parts:
        parent(o, root)
    return root


def textured_panel(name, at, p):
    """Generic flat board/paper with a pipeline-rendered texture (doc pages, dial faces, cards)."""
    w, hgt = p.get("size", [0.21, 0.297])
    bpy.ops.mesh.primitive_plane_add(size=1, location=at)
    o = bpy.context.active_object; o.name = name; o.scale = (w, hgt, 1)
    if p.get("bend", 0):
        bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.subdivide(number_cuts=30); bpy.ops.object.mode_set(mode="OBJECT")
        for v in o.data.vertices:
            v.co.z += p["bend"] * (v.co.x ** 2) * 4
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    o.data.materials.append(image_mat(name + ".m", p["image"], rough=p.get("rough", 0.8), emit=p.get("emit", 0.0), alpha=p.get("alpha", False)))
    return o


def gauge(name, at, p):
    R = p.get("radius", 0.12)
    root = link_new(name, None); root.location = at
    brass = mat("brass", (0.75, 0.52, 0.22), rough=0.28, metal=1.0)
    rim = prim("cyl", f"{name}.rim", size=R * 1.08, depth=0.03, loc=at, mat=brass)
    bevel(rim, 0.006, 4)
    face = textured_panel(f"{name}.face", (at[0], at[1], at[2] + 0.0152), dict(size=[R * 2, R * 2], image=p["face"], rough=0.6, alpha=True))
    glass = prim("sphere", f"{name}.glass", size=R * 1.02, loc=(at[0], at[1], at[2] + 0.012), scale=(1, 1, 0.08),
                 mat=mat("dialglass", (0.9, 0.95, 1.0), rough=0.05, alpha=0.06))
    piv = link_new(f"{name}.needle", None); piv.location = (at[0], at[1], at[2] + 0.018)
    nd = prim("cube", f"{name}.needlemesh", loc=(at[0], at[1] + R * 0.38, at[2] + 0.018), scale=(R * 0.018, R * 0.42, 0.0015),
              mat=mat("needle", (0.7, 0.05, 0.03), rough=0.35))
    hub = prim("cyl", f"{name}.hub", size=R * 0.06, depth=0.008, loc=(at[0], at[1], at[2] + 0.02), mat=brass)
    parent(nd, piv)
    for o in (rim, face, glass, piv, hub):
        parent(o, root)
    a0, a1 = p.get("angle_range", [-135, 135])      # needle angle for value 0..1 (deg, clockwise)
    VALUE[name] = lambda v: piv.rotation_euler.__setitem__(2, math.radians(-(a0 + (a1 - a0) * float(v))))
    VALUE[name](p.get("value", 0.0))
    root.rotation_euler = Euler([math.radians(a) for a in p.get("tilt", [0, 0, 0])])
    return root


def thermometer(name, at, p):
    L = p.get("length", 0.36)
    root = link_new(name, None); root.location = at
    board = textured_panel(f"{name}.board", (at[0], at[1] + 0.012, at[2] + L / 2), dict(size=[L * 0.28, L * 1.12], image=p["scale_image"], rough=0.7))
    board.rotation_euler = (math.radians(90), 0, 0)
    gl = mat("tubeglass", (0.92, 0.96, 1.0), rough=0.03, trans=1.0)
    tube = prim("cyl", f"{name}.tube", size=0.009, depth=L * 0.86, loc=(at[0], at[1], at[2] + L * 0.53), mat=gl)
    bulb = prim("sphere", f"{name}.bulb", size=0.018, loc=(at[0], at[1], at[2] + L * 0.08), mat=mat("red", (0.75, 0.04, 0.03), rough=0.2, coat=0.6))
    col = prim("cyl", f"{name}.col", size=0.0045, depth=1.0, loc=(at[0], at[1], at[2] + L * 0.1), mat=mat("red", (0.75, 0.04, 0.03), rough=0.2, coat=0.6))
    col.data.transform(__import__("mathutils").Matrix.Translation((0, 0, 0.5)))
    for o in (board, tube, bulb, col):
        parent(o, root)
    span = L * 0.8

    def setv(v):
        col.scale = (1, 1, max(0.002, span * float(v)))
    VALUE[name] = setv
    setv(p.get("value", 0.5))
    return root


def rink_disk(name, at, p):
    R = p.get("radius", 0.35)
    o = prim("cyl", name, size=R, depth=0.02, loc=(at[0], at[1], at[2] + 0.01), mat=ice_mat("rinkice", (0.5, 0.62, 0.72), rough=0.18, frost=0.2))
    bevel(o, 0.008, 4)
    rim = prim("torus", name + ".rim", size=R, minor=0.012, loc=(at[0], at[1], at[2] + 0.02), mat=mat("rinkrim", (0.85, 0.85, 0.88), rough=0.5))
    parent(rim, o)
    return o


def lattice(name, at, p):
    """Ice-like layered lattice of water molecules; top `free_layers` jitter by `value` (0..1)."""
    nx, ny, nz = p.get("n", [9, 6, 5])
    a = p.get("spacing", 0.28)
    root = link_new(name, None); root.location = at
    om = mat("oxy", p.get("o_color", [0.10, 0.26, 0.48]), rough=0.3, coat=0.5, emit=(0.08, 0.2, 0.45), estr=0.15)
    om_free = mat("oxyfree", p.get("free_color", [0.35, 0.8, 1.0]), rough=0.2, coat=0.5, emit=(0.3, 0.75, 1.0), estr=1.2)
    hm = mat("hyd", (0.92, 0.94, 0.96), rough=0.3)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=a * 0.22, segments=24, ring_count=12)
    o_mesh = bpy.context.active_object.data; bpy.data.objects.remove(bpy.context.active_object)
    o_mesh.materials.append(om)
    o_free = o_mesh.copy(); o_free.materials.clear(); o_free.materials.append(om_free)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=a * 0.12, segments=16, ring_count=8)
    h_mesh = bpy.context.active_object.data; bpy.data.objects.remove(bpy.context.active_object)
    h_mesh.materials.append(hm)
    for m_ in (o_mesh, h_mesh):
        for poly in m_.polygons:
            poly.use_smooth = True
    free = p.get("free_layers", 2)
    mols = []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                x = (i - nx / 2) * a + (0.5 * a if j % 2 else 0)
                y = (j - ny / 2) * a * 0.87
                z = k * a * 0.82 + (0.08 * a if (i + j) % 2 else 0)
                mol = link_new(f"{name}.m{i}_{j}_{k}", None); mol.location = (at[0] + x, at[1] + y, at[2] + z)
                parent(mol, root)   # one hierarchy: the lattice's screen box (keepout) covers every molecule
                ob = link_new(f"{name}.o{i}_{j}_{k}", o_free if k >= nz - free else o_mesh); ob.location = mol.location
                parent(ob, mol)
                for s_ in (-1, 1):
                    hb = link_new(f"{name}.h{i}_{j}_{k}{s_}", h_mesh)
                    hb.location = (mol.location.x + s_ * a * 0.2, mol.location.y - a * 0.05, mol.location.z + a * 0.13)
                    parent(hb, mol)
                mol.rotation_euler = (random.uniform(-0.3, 0.3), random.uniform(-0.3, 0.3), random.uniform(0, 6.28))
                level = k - (nz - free)
                mols.append((mol, mol.location.copy(), mol.rotation_euler.copy(), max(0, level + 1) / free if level >= 0 else 0.0,
                             [random.uniform(0, 6.28) for _ in range(6)]))
    amp = {"v": p.get("value", 0.0)}
    VALUE[name] = lambda v: amp.__setitem__("v", float(v))
    ATOMS[name] = [(m[0], [(c, a * (0.22 if ".o" in c.name else 0.12)) for c in m[0].children]) for m in mols]
    # no interpenetration (V2 2.1.3): (1) each molecule's displacement is capped so that displacement + O radius
    # stays inside half the lattice spacing (0.48 a); (2) neighbours closer than two molecule bounding radii
    # (O sphere + the two H spheres, ~0.364 a) are pushed apart every frame, free molecules only.
    cap = 0.48 * a - 0.22 * a
    d_min = 2 * 0.364 * a + 0.01 * a
    base = np.array([tuple(m[1]) for m in mols])
    free_w = np.array([m[3] for m in mols])
    dist = np.linalg.norm(base[:, None, :] - base[None, :, :], axis=2)
    pi, pj = np.nonzero(np.triu(dist < 1.35 * a, 1))   # any pair that can meet: 1.35 a - 2 cap < d_min
    mob_i, mob_j = free_w[pi] > 0, free_w[pj] > 0
    keep = mob_i | mob_j
    pi, pj, mob_i, mob_j = pi[keep], pj[keep], mob_i[keep], mob_j[keep]
    share_i = np.where(mob_i & mob_j, 0.5, np.where(mob_i, 1.0, 0.0))
    share_j = np.where(mob_i & mob_j, 0.5, np.where(mob_j, 1.0, 0.0))

    def upd(t):
        A = amp["v"] * a
        P = base.copy()
        for k, (mol, b0, rot, w, ph) in enumerate(mols):
            if w <= 0:
                q = 0.04 * a
                P[k] += (q * math.sin(t * 3 + ph[0]), q * math.sin(t * 2.6 + ph[1]), 0)
                continue
            e = A * w
            d = np.array((e * 0.35 * math.sin(t * 2.3 + ph[0]) + e * 0.15 * math.sin(t * 5.1 + ph[3]),
                          e * 0.35 * math.sin(t * 1.9 + ph[1]), e * 0.22 * math.sin(t * 2.7 + ph[2])))
            n = float(np.linalg.norm(d))
            P[k] += d * (min(1.0, cap / n) if n > 1e-9 else 1.0)
            mol.rotation_euler = (rot[0] + e * 1.2 * math.sin(t * 1.7 + ph[4]), rot[1] + e * 1.2 * math.sin(t * 2.1 + ph[5]), rot[2] + e * 0.8 * t)
        for _ in range(8):
            v = P[pj] - P[pi]
            L = np.linalg.norm(v, axis=1)
            over = np.clip(d_min - L, 0, None)
            if not over.any():
                break
            u = v / np.maximum(L, 1e-9)[:, None]
            corr = (over[:, None] * u)
            np.add.at(P, pi, -corr * share_i[:, None])
            np.add.at(P, pj, corr * share_j[:, None])
        for k, (mol, *_rest) in enumerate(mols):
            mol.location = Vector(P[k])
    UPDATERS.append(upd)
    return root


def glow_bar(name, at, p):
    sz = p.get("size", [0.004, 0.1, 0.1])
    # Opaque emitter: a blended (alpha) surface is invisible behind refractive ice in EEVEE, and at alpha~0 it
    # still showed as a pale card. Visibility = hide_render, brightness = emission strength.
    m = mat(name + ".m", (0.0, 0.0, 0.0), emit=p.get("color", [0.6, 0.9, 1.0]), estr=0.0)
    o = prim("cube", name, loc=(at[0], at[1], at[2] + sz[2] / 2), scale=(sz[0] / 2, sz[1] / 2, sz[2] / 2), mat=m)
    b = m.node_tree.nodes.get("Principled BSDF")

    def setv(v):
        v = float(v)
        b.inputs["Emission Strength"].default_value = v
        o.hide_render = v < 0.05
    VALUE[name] = setv
    VALUE[name](p.get("value", 0.0))
    return o


def limb(name, at, p):
    """Tapered tube from a point on an animated object (`from_obj` + object-local `from_off`) to a fixed world point `to`.
    Follows the object every frame: trouser legs on POV shoes, an arm reaching a prop."""
    r0, r1 = p.get("radius", [0.05, 0.075])
    bpy.ops.mesh.primitive_cone_add(vertices=32, radius1=r0, radius2=r1, depth=1.0, location=(0, 0, 0))
    o = bpy.context.active_object; o.name = name
    o.data.transform(Matrix.Translation((0, 0, 0.5)))
    o.data.materials.append(mat(name + ".m", p.get("color", [0.045, 0.055, 0.08]), rough=p.get("rough", 0.85)))
    smooth(o)
    to, off = Vector(p["to"]), Vector(p.get("from_off", [0, 0, 0]))

    def post(t):
        src = OBJ.get(p["from_obj"])
        if src is None:
            return
        a = src.matrix_world @ off
        d = to - a
        o.location = a
        o.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
        o.scale = (1, 1, max(d.length, 1e-3))
    POST.append(post)
    return o


def _blob(name, R, asp, ph, z, th, m):
    bpy.ops.mesh.primitive_circle_add(vertices=96, radius=1.0, fill_type="NGON", location=(0, 0, 0))
    o = bpy.context.active_object; o.name = name
    for v in o.data.vertices:
        a = math.atan2(v.co.y, v.co.x)
        k = 1 + 0.16 * math.sin(2 * a + ph[0]) + 0.09 * math.sin(3 * a + ph[1]) + 0.05 * math.sin(7 * a + ph[2])
        v.co.x, v.co.y = v.co.x * R * k, v.co.y * R * k * asp
    o.location.z = z
    sol = o.modifiers.new("solid", "SOLIDIFY"); sol.thickness = th; sol.offset = 1.0
    bv = o.modifiers.new("bevel", "BEVEL"); bv.width = min(0.002, th * 0.4); bv.segments = 2
    o.data.materials.append(m); smooth(o)
    return o


def ice_patch(name, at, p):
    """Irregular sheet of ice on the ground: dark glossy clear ice inside a crusty white frost rim, so it reads as
    ice against matte asphalt from above and at grazing angles."""
    R, asp = p.get("radius", 0.5), p.get("aspect", 1.0)
    rnd = random.Random(p.get("seed", 7)); ph = [rnd.uniform(0, 6.28) for _ in range(4)]
    root = link_new(name, None)
    frost = _blob(name + ".frost", R, asp, ph, 0.0006, 0.003, mat(name + ".fm", p.get("frost", [0.50, 0.56, 0.64]), rough=0.75, sss=0.1))
    clear = _blob(name + ".clear", R * (1 - p.get("rim", 0.05)), asp, ph, 0.0012, 0.004,
                  mat(name + ".cm", p.get("tint", [0.02, 0.03, 0.045]), rough=p.get("rough", 0.2)))   # no coat: a sharp coat mirrors lights as hard shapes
    for o in (frost, clear):
        parent(o, root)
    root.location = at
    return root


def generic_box(name, at, p):
    sz = p.get("size", [0.1, 0.1, 0.1])
    o = prim("cube", name, loc=(at[0], at[1], at[2] + sz[2] / 2), scale=(sz[0] / 2, sz[1] / 2, sz[2] / 2),
             mat=mat(name + ".m", p.get("color", [0.5, 0.5, 0.5]), rough=p.get("rough", 0.5), metal=p.get("metal", 0)))
    bevel(o, min(sz) * 0.1, 3)
    return o


def empty(name, at, p):
    return link_new(name, None)


PROPS = dict(peg_doll=peg_doll, mascot_icecube=mascot_icecube, ice_block=ice_block, shoe=shoe, panel=textured_panel,
             gauge=gauge, thermometer=thermometer, rink_disk=rink_disk, lattice=lattice, box=generic_box, glow_bar=glow_bar, candle=lambda n, a, p: build_candle(n, a),
             empty=empty, limb=limb, ice_patch=ice_patch)


# ============================================================================ modeling style (V2 module 4)
class StyleContext:
    """The episode's modeling style (job['style'] = kepu.modeling_style.style_3d) applied to whatever the set and
    prop builders made, so builders stay style-agnostic:
      build time   prim(): segment caps (geometry.lowpoly) · peg_doll(): geometry.character_archetype
      after build  geometry()  bevel width x bevel_multiplier (0 removes bevels) and bevel_segments, flat or
                               weighted-normal shading, subdivision on rounded parts, micro_deform as inward-only
                               dents (cannot create new contacts, so placement and the collision gate stay valid)
                   materials() roughness bias + range, saturation/value, palette mono ramp and tint, metal / SSS /
                               emission gains, micro-noise bump, AO-driven crevice wear and a per-mode finish
                               (matte_paper: opaque fibre paper; brushed_tech: anisotropic coated metal)
                   lights()    key / fill / rim energy ratios by light role
    Textured panels (document pages, dial faces: their look belongs to the overlay typography) and pure emitters
    keep their materials. A job without a style (V1) changes nothing."""

    ROLE = (("rim", ("rim", "glint", "back")), ("fill", ("fill", "wash", "top", "moon", "spill", "sky", "bounce")))

    def __init__(self, st):
        self.g = dict(st.get("geometry") or {})
        self.m = dict(st.get("material") or {})
        self.ratio = [float(x) for x in (st.get("light_ratio") or [1.0, 1.0, 1.0])]
        self.id = st.get("style_id", "legacy")
        self.report = dict(style=self.id, bevels=0, flat=0, dents=0, materials=0, skipped=0, lights=0)

    # ---------------------------------------------------------------- build-time hooks
    def segs(self, n, cap):
        return min(n, cap) if self.g.get("lowpoly") else n

    def archetype(self):
        return self.g.get("character_archetype", "wooden_peg")

    def palette(self, key, default):
        return list((self.m.get("palette") or {}).get(key, default))

    # ---------------------------------------------------------------- geometry
    @staticmethod
    def _has_image(o):
        return any(s.material and s.material.node_tree and any(n.type == "TEX_IMAGE" for n in s.material.node_tree.nodes)
                   for s in o.material_slots)

    def geometry(self):
        g = self.g
        if not g:
            return
        mult, segs = float(g.get("bevel_multiplier", 1.0)), g.get("bevel_segments")
        shading, sub, dent = g.get("shading_mode", "smooth"), int(g.get("subdiv_level", 0)), float(g.get("micro_deform", 0.0))
        sup = {o.name for o in SUPPORTS.values()}
        flat_done, textures = set(), {}
        for o in list(S.objects):
            if o.type != "MESH" or not len(o.data.vertices):
                continue
            bev = [m for m in o.modifiers if m.type == "BEVEL"]
            for m in bev:
                if mult <= 0:
                    o.modifiers.remove(m)
                    continue
                m.width *= mult
                if segs:
                    m.segments = int(segs)
                self.report["bevels"] += 1
            rounded = bool(bev) and mult > 0
            if shading == "flat" and o.data.name not in flat_done:
                for pl in o.data.polygons:
                    pl.use_smooth = False
                flat_done.add(o.data.name)
                self.report["flat"] += 1
            elif shading == "weighted_normal" and rounded:
                wn = o.modifiers.new("style_wn", "WEIGHTED_NORMAL")
                wn.keep_sharp = True
            if sub and rounded and len(o.data.vertices) < 5000:
                sd = o.modifiers.new("style_sub", "SUBSURF")
                sd.levels = sd.render_levels = sub
            if dent > 0 and o.name not in sup and len(o.data.vertices) >= 24 and not self._has_image(o):
                k = max(1e-4, sum(abs(x) for x in o.matrix_world.to_scale()) / 3.0)
                feat = round(0.035 / k, 4)                     # ~3.5 cm dents in world units, whatever the object scale
                tex = textures.get(feat)
                if tex is None:
                    tex = textures[feat] = bpy.data.textures.new(f"dent{len(textures)}", "CLOUDS")
                    tex.noise_scale, tex.noise_depth = feat, 1
                d = o.modifiers.new("style_dent", "DISPLACE")
                d.texture, d.texture_coords, d.direction = tex, "LOCAL", "NORMAL"
                d.mid_level, d.strength = 1.0, dent / k        # mid 1: texture 0..1 -> displacement -strength..0 (inward)
                self.report["dents"] += 1

    # ---------------------------------------------------------------- materials
    def materials(self):
        if not self.m:
            return
        # object-space noise on a strongly non-uniformly scaled object (thermometer column, thin bars) smears
        # into streaks: such materials get no micro bump
        self.stretched = set()
        for o in S.objects:
            if o.type == "MESH":
                sc = [abs(x) for x in o.matrix_world.to_scale()]
                if max(sc) > 4.0 * max(1e-6, min(sc)):
                    self.stretched |= {s.material.name for s in o.material_slots if s.material}
        for mt in list(bpy.data.materials):
            b = next((n for n in mt.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None) if mt.node_tree else None
            if b is None:
                continue
            if self._material(mt, b):
                self.report["materials"] += 1
            else:
                self.report["skipped"] += 1

    def _material(self, mt, b):
        m, nt = self.m, mt.node_tree
        N, Ln, inp = nt.nodes, nt.links, b.inputs
        if any(n.type == "TEX_IMAGE" for n in N):
            return False
        bc, ec = inp["Base Color"], inp["Emission Color"]
        gain = float(m.get("emission_gain", 1.0))
        if gain != 1.0 and not ec.is_linked:   # scale the colour: Emission Strength is driven by value actions
            c = ec.default_value
            ec.default_value = (c[0] * gain, c[1] * gain, c[2] * gain, c[3])
        if not bc.is_linked and max(bc.default_value[:3]) < 0.02 and not ec.is_linked and max(ec.default_value[:3]) > 0:
            return False                       # pure emitter (glow bars, motes, bulbs)
        tw = inp["Transmission Weight"]
        glassy = (not tw.is_linked and tw.default_value > 0.3) or inp["Alpha"].default_value < 0.5
        P = m.get("palette") or {}
        imp = m.get("surface_imperfection") or {}

        def rgba_mix(blend, fac, a, b_):
            x = N.new("ShaderNodeMix")
            x.data_type, x.blend_type = "RGBA", blend
            x.inputs[0].default_value = fac
            Ln.new(a, x.inputs[6])
            if isinstance(b_, (list, tuple)):
                x.inputs[7].default_value = (*b_[:3], 1)
            else:
                Ln.new(b_, x.inputs[7])
            return x.outputs[2]

        # roughness: bias, then clamp into the style's range (glass and ice keep their clarity)
        bias = float(m.get("roughness_bias", 0.0))
        lo, hi = (m.get("roughness_range") or [0.0, 1.0])[:2]
        r = inp["Roughness"]
        if not glassy and (bias or lo > 0 or hi < 1):
            if r.is_linked:
                src = r.links[0].from_socket
                ad = N.new("ShaderNodeMath"); ad.operation = "ADD"; ad.inputs[1].default_value = bias
                cl = N.new("ShaderNodeClamp"); cl.inputs["Min"].default_value = lo; cl.inputs["Max"].default_value = hi
                Ln.new(src, ad.inputs[0]); Ln.new(ad.outputs[0], cl.inputs["Value"]); Ln.new(cl.outputs[0], r)
            else:
                r.default_value = min(hi, max(lo, r.default_value + bias))

        # base colour chain: HSV -> palette mono ramp -> palette tint -> AO crevice wear
        col = bc.links[0].from_socket if bc.is_linked else None
        if col is None:
            rgb = N.new("ShaderNodeRGB")
            rgb.outputs[0].default_value = tuple(bc.default_value)
            col = rgb.outputs[0]
        orig = col
        sat, val = float(m.get("saturation", 1.0)), float(m.get("value_gain", 1.0))
        if sat != 1.0 or val != 1.0:
            hsv = N.new("ShaderNodeHueSaturation")
            hsv.inputs["Hue"].default_value, hsv.inputs["Saturation"].default_value = 0.5, sat
            hsv.inputs["Value"].default_value = val
            Ln.new(col, hsv.inputs["Color"])
            col = hsv.outputs[0]
        mono = float(m.get("mono", 0.0))
        if mono > 0 and P:
            bw = N.new("ShaderNodeRGBToBW")
            ramp = N.new("ShaderNodeValToRGB")
            el = ramp.color_ramp.elements
            el[0].position, el[0].color = 0.05, (*P["surface_secondary"][:3], 1)    # dark parts -> basswood
            el[1].position, el[1].color = 0.25, (*P["surface_primary"][:3], 1)      # light parts -> white card
            Ln.new(col, bw.inputs[0]); Ln.new(bw.outputs[0], ramp.inputs["Fac"])
            col = rgba_mix("MIX", mono, col, ramp.outputs["Color"])
        tint = float(m.get("tint_amount", 0.0))
        if tint > 0 and P:
            col = rgba_mix("COLOR", tint, col, P["surface_primary"])
        wear = float(imp.get("edge_wear_ao", 0.0))
        if wear > 0:
            ao = N.new("ShaderNodeAmbientOcclusion")
            ao.only_local = True
            ao.inputs["Distance"].default_value = 0.03
            mr = N.new("ShaderNodeMapRange")
            mr.inputs["To Min"].default_value, mr.inputs["To Max"].default_value = 1.0 - 0.75 * wear, 1.0
            Ln.new(ao.outputs["AO"], mr.inputs["Value"])
            col = rgba_mix("MULTIPLY", 1.0, col, mr.outputs["Result"])
        if col is not orig:
            Ln.new(col, bc)
        elif not bc.is_linked:
            N.remove(orig.node)

        # micro-noise bump (chained in front of an existing normal input)
        nb = float(imp.get("noise_bump", 0.0))
        if nb > 0 and not glassy and mt.name not in self.stretched:
            tc = N.new("ShaderNodeTexCoord")
            nz = N.new("ShaderNodeTexNoise")
            nz.inputs["Scale"].default_value, nz.inputs["Detail"].default_value = float(imp.get("noise_scale", 180.0)), 4.0
            bump = N.new("ShaderNodeBump")
            bump.inputs["Strength"].default_value = nb
            if "Distance" in bump.inputs:
                bump.inputs["Distance"].default_value = 0.002
            Ln.new(tc.outputs["Object"], nz.inputs["Vector"]); Ln.new(nz.outputs["Fac"], bump.inputs["Height"])
            nin = inp["Normal"]
            if nin.is_linked:
                Ln.new(nin.links[0].from_socket, bump.inputs["Normal"])
            Ln.new(bump.outputs["Normal"], nin)

        # gains and per-mode finish
        sw = inp["Subsurface Weight"]
        if not sw.is_linked:
            sw.default_value = min(1.0, sw.default_value * float(imp.get("sss_mult", 1.0)))
        boost = float(m.get("metallic_boost", 0.0))
        mi = inp["Metallic"]
        if boost > 0 and not glassy and not mi.is_linked:
            mi.default_value = mi.default_value + (1.0 - mi.default_value) * boost
        mode = m.get("mode", "natural")
        if mode == "matte_paper":                 # paper craft: nothing is glassy or lacquered
            if not tw.is_linked:
                tw.default_value = 0.0
            inp["Coat Weight"].default_value = 0.0
            inp["Specular IOR Level"].default_value = 0.25
            inp["Sheen Weight"].default_value = 0.35
        elif mode == "brushed_tech":
            if not mi.is_linked and mi.default_value > 0.3:
                inp["Anisotropic"].default_value = 0.6
            inp["Coat Weight"].default_value = max(inp["Coat Weight"].default_value, 0.2)
        elif mode == "monochrome_model":
            inp["Coat Weight"].default_value = 0.0
        return True

    # ---------------------------------------------------------------- lights
    def lights(self):
        k, f, r = (self.ratio + [1.0, 1.0, 1.0])[:3]
        if (k, f, r) == (1.0, 1.0, 1.0):
            return
        mult = dict(key=k, fill=f, rim=r)
        for o in S.objects:
            if o.type != "LIGHT" or "." in o.name:      # prop practicals (candle.light) keep their own energy
                continue
            n = o.name.lower()
            role = next((rl for rl, words in self.ROLE if any(w in n for w in words)), "key")
            o.data.energy *= mult[role]
            self.report["lights"] += 1


STYLE_CTX = StyleContext(STYLE)


# ============================================================================ build scene
class _KitNS:
    """The kit namespace handed to set builders in sets/ (K.prim, K.mat, K.support, ...)."""
    def __getattr__(self, name):
        return globals()[name]


K = _KitNS()
for _n, _fn in SETPKG.BUILDERS.items():
    SETS[_n] = (lambda f: (lambda p: f(K, p)))(_fn)
SETS[JOB["set"]](SP)
for pr in JOB.get("props", []):
    o = PROPS[pr["kind"]](pr["name"], tuple(pr.get("at", [0, 0, 0])), pr.get("params", {}))
    if o is not None:
        register(pr["name"], o)   # builders place themselves at `at`
        rot = pr.get("rot", [0, 0, 0])
        if any(rot):
            o.rotation_euler = Euler([math.radians(r) for r in rot])
        sc = pr.get("scale", 1.0)
        sc = (sc, sc, sc) if isinstance(sc, (int, float)) else tuple(sc)
        o.scale = (o.scale[0] * sc[0], o.scale[1] * sc[1], o.scale[2] * sc[2])
bpy.context.view_layer.update()
STYLE_CTX.geometry()                 # before placement: props rest on their styled (evaluated) shape
if not JOB.get("probe"):             # materials and light ratios change pixels only, never poses or boxes
    STYLE_CTX.materials()
    STYLE_CTX.lights()
STYLE_CTX.report.update(archetype=STYLE_CTX.archetype(), meshes=sum(1 for o in S.objects if o.type == "MESH"))
print("[kit] style " + json.dumps(STYLE_CTX.report), flush=True)
Path(JOB["out_dir"]).mkdir(parents=True, exist_ok=True)
(Path(JOB["out_dir"]) / "style.json").write_text(json.dumps(STYLE_CTX.report), encoding="utf-8")

# ============================================================================ physics (V2 module 2)
# Placement (place_on), per-frame floor clamp and the probe-time collision gate share one geometry view: the
# EVALUATED mesh (modifiers such as bevel/solidify applied) in world space, so a bevelled box rests on its real
# rounded bottom, not on its origin.
COLL = JOB.get("collision") or {}   # probe only: {bodies: [prop names], allow: [...]}
SHRINK = 0.002          # collision tolerance: surfaces within 2 mm (contact) are not a clip
MAX_BVH_MESHES = 64     # bigger hierarchies (lattices) are checked analytically (ATOMS), not mesh-by-mesh
_GEOM, _BVH = {}, {}
FLOORS = {}             # prop -> ("z", z) | ("surface", support object, clearance)
FLOOR_ACTS = {}         # prop -> [(t0, floor_z)] from actions with floor_z
PLACED = []             # placement report for the probe


def hier_meshes(o, visible=True):
    return [x for x in [o] + list(o.children_recursive)
            if x.type == "MESH" and len(x.data.vertices) and not (visible and x.hide_render)]


def local_geom(ob):
    """Evaluated vertices, vertex normals and polygons in object space (cached: shapes are static, motion is
    object transforms)."""
    g = _GEOM.get(ob.name)
    if g is None:
        dg = bpy.context.evaluated_depsgraph_get()
        oe = ob.evaluated_get(dg)
        me = oe.to_mesh()
        n = len(me.vertices)
        v = np.empty(n * 3)
        me.vertices.foreach_get("co", v)
        nr = np.empty(n * 3)
        me.vertices.foreach_get("normal", nr)
        polys = [tuple(pl.vertices) for pl in me.polygons]
        oe.to_mesh_clear()
        g = _GEOM[ob.name] = (v.reshape(-1, 3), nr.reshape(-1, 3), polys)
    return g


def world_geom(ob, shrink=0.0):
    v, nr, polys = local_geom(ob)
    M = np.array(ob.matrix_world)
    R = M[:3, :3]
    Wv = v @ R.T + M[:3, 3]
    if shrink:
        N = nr @ np.linalg.inv(R)                    # normals transform with the inverse-transpose
        N /= np.linalg.norm(N, axis=1, keepdims=True) + 1e-12
        Wv = Wv - N * shrink
    return Wv, polys


def min_z(o):
    ms = hier_meshes(o, visible=False)
    return min(float(world_geom(m)[0][:, 2].min()) for m in ms) if ms else None


def footprint_xy(o):
    ms = hier_meshes(o, visible=False)
    if not ms:
        return o.matrix_world.translation.x, o.matrix_world.translation.y
    P = np.concatenate([world_geom(m)[0] for m in ms])
    c = (P.min(0) + P.max(0)) / 2
    return float(c[0]), float(c[1])


def surface_top(sup, x, y):
    """Highest point of `sup` (and its children) straight below/above (x, y); off the surface: its top."""
    dg = bpy.context.evaluated_depsgraph_get()
    best = None
    for m in hier_meshes(sup, visible=False):
        Mi = m.matrix_world.inverted()
        org = Mi @ Vector((x, y, 1.0e4))
        d = (Mi.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
        hit, loc, _n, _i = m.ray_cast(org, d, depsgraph=dg)
        if hit:
            z = (m.matrix_world @ loc).z
            best = z if best is None else max(best, z)
    if best is None:
        best = max(float(world_geom(m)[0][:, 2].max()) for m in hier_meshes(sup, visible=False))
    return best


def place_props():
    """place_on: drop each prop so its evaluated lowest point rests on the support surface (+clearance), in
    authoring order (a support listed earlier is placed first). floor_z / place_on also arm the floor clamp."""
    for pr in JOB.get("props", []):
        o = OBJ.get(pr["name"])
        if o is None:
            continue
        tgt = pr.get("place_on")
        if tgt:
            sup = OBJ.get(tgt) or SUPPORTS.get(tgt) or bpy.data.objects.get(tgt)
            if sup is None:
                print(f"WARN place_on: no support '{tgt}' for {pr['name']}", flush=True)
            else:
                bpy.context.view_layer.update()
                clr = float(pr.get("clearance", 0.001))
                top = surface_top(sup, *footprint_xy(o))
                dz = top + clr - min_z(o)
                o.location.z += dz
                bpy.context.view_layer.update()
                FLOORS[pr["name"]] = ("surface", sup, clr)
                PLACED.append(dict(prop=pr["name"], on=tgt, dz_mm=round(dz * 1000, 2)))
        if pr.get("floor_z") is not None:
            FLOORS[pr["name"]] = ("z", float(pr["floor_z"]))


def floor_clamp(t):
    """After actions: lift any armed prop whose lowest point sank below its floor (a toppling figure lies ON the
    ice, not half inside it). Only ever raises, never lowers."""
    names = set(FLOORS) | set(FLOOR_ACTS)
    if not names:
        return
    bpy.context.view_layer.update()
    for name in sorted(names):
        o = OBJ.get(name)
        if o is None:
            continue
        acts = [z for t0, z in FLOOR_ACTS.get(name, []) if t0 <= t]
        if acts:
            f = acts[-1]
        elif name in FLOORS:
            spec = FLOORS[name]
            f = spec[1] if spec[0] == "z" else surface_top(spec[1], *footprint_xy(o)) + spec[2]
        else:
            continue
        mz = min_z(o)
        if mz is not None and mz < f - 1e-5:
            o.location.z += f - mz                   # prop roots are unparented: location is world space
            bpy.context.view_layer.update()


def _bvh(m):
    from mathutils.bvhtree import BVHTree
    key = tuple(round(x, 6) for row in m.matrix_world for x in row)
    c = _BVH.get(m.name)
    if c is None or c[0] != key:
        Wv, polys = world_geom(m, SHRINK)
        c = _BVH[m.name] = (key, BVHTree.FromPolygons([tuple(v) for v in Wv], polys, epsilon=0.0), (Wv.min(0), Wv.max(0)))
    return c[1], c[2]


def _allowed(a, b, am=None, bm=None):
    """Shot.allow_intersect: "x" exempts every clip of x (body or mesh name); [x, y] exempts that pair only."""
    A, B = {a, am} - {None}, {b, bm} - {None}
    for e in COLL.get("allow", []):
        if isinstance(e, str):
            if e in A or e in B:
                return True
        elif len(e) == 2 and ((e[0] in A and e[1] in B) or (e[0] in B and e[1] in A)):
            return True
    return False


def collide_frame(f, t):
    """All clips on this frame: body-body and body-support mesh pairs (BVH overlap of 2 mm-shrunk meshes) +
    lattice atom spheres of different molecules."""
    bodies = []
    for n in COLL.get("bodies", []):
        o = OBJ.get(n)
        if o is None or n in ATOMS:
            continue
        ms = hier_meshes(o)
        if 0 < len(ms) <= MAX_BVH_MESHES:
            bodies.append((n, ms, False))
    for n, o in SUPPORTS.items():
        bodies.append((n, hier_meshes(o), True))
    clips = []
    for i in range(len(bodies)):
        a, ams, asup = bodies[i]
        for j in range(i + 1, len(bodies)):
            b, bms, bsup = bodies[j]
            if (asup and bsup) or _allowed(a, b):
                continue
            for am in ams:
                ba, (alo, ahi) = _bvh(am)
                for bm in bms:
                    if _allowed(a, b, am.name, bm.name):
                        continue
                    bb, (blo, bhi) = _bvh(bm)
                    if (alo > bhi).any() or (blo > ahi).any():
                        continue
                    faces = ba.overlap(bb)
                    if not faces:
                        continue
                    lo, hi = np.maximum(alo, blo), np.minimum(ahi, bhi)
                    if asup or bsup:     # depth of the clipping PART (e.g. a hand in a table top), not the whole body
                        body, part, sup_o = (b, bm, SUPPORTS[a]) if asup else (a, am, SUPPORTS[b])
                        P = world_geom(part)[0]
                        c = (P.min(0) + P.max(0)) / 2
                        pen = surface_top(sup_o, float(c[0]), float(c[1])) - float(P[:, 2].min())
                        axis = "z"
                        fix = (f"raise {body} by {max(pen, 0) * 1000 + 1:.1f} mm (or place_on: {a if asup else b})"
                               if part == OBJ[body] or part.parent == OBJ[body] and len(hier_meshes(OBJ[body])) <= 2
                               else f"{part.name} dips {max(pen, 0) * 1000:.1f} mm into {a if asup else b}: lift or re-pose that part")
                    else:
                        ext = hi - lo
                        k = int(np.argmin(ext))
                        pen, axis = float(ext[k]), "xyz"[k]
                        fix = f"move {b} {pen * 1000 + 1:.1f} mm along {axis} away from {a}"
                    clips.append(dict(frame=f, t=round(t, 3), obj_a=a, obj_b=b, mesh_a=am.name, mesh_b=bm.name,
                                      overlap_faces=len(faces), penetration_mm=round(max(pen, 0) * 1000, 2),
                                      axis=axis, fix=fix))
    for lat, mols in ATOMS.items():
        C, R, own, names = [], [], [], []
        for k, (mol, atoms) in enumerate(mols):
            for ob, r in atoms:
                C.append(tuple(ob.matrix_world.translation))
                R.append(r * max(ob.matrix_world.to_scale()))
                own.append(k)
                names.append(ob.name)
        C, R, own = np.array(C), np.array(R), np.array(own)
        D = np.linalg.norm(C[:, None, :] - C[None, :, :], axis=2)
        hit = (D < R[:, None] + R[None, :] - 2 * SHRINK) & (own[:, None] != own[None, :])
        ii, jj = np.nonzero(np.triu(hit, 1))
        for i, j in zip(ii[:50], jj[:50]):
            pen = float(R[i] + R[j] - D[i, j])
            clips.append(dict(frame=f, t=round(t, 3), obj_a=names[i], obj_b=names[j], mesh_a=names[i], mesh_b=names[j],
                              overlap_faces=1, penetration_mm=round(pen * 1000, 2), axis="r",
                              fix=f"{lat}: molecules {mols[own[i]][0].name} / {mols[own[j]][0].name} overlap"))
    return clips


# --------------------------------------------------------------------------- camera
cam_d = bpy.data.cameras.new("cam")
CAM = link_new("cam", cam_d)
S.camera = CAM
C = JOB["camera"]
cam_d.sensor_width = 36
cam_d.clip_start = 0.005
cam_d.clip_end = float(SP.get("clip_end", 200))      # macro sets see kilometres (mountains, skylines)
FSTOP = float(C["fstop"]) if C.get("fstop") is not None else float(STYLE.get("fstop", 2.8))   # shot > style default
cam_d.dof.use_dof = FSTOP < 30
cam_d.dof.aperture_fstop = FSTOP


def ease(u, kind):
    u = min(1.0, max(0.0, u))
    if kind == "linear":
        return u
    if kind == "in":
        return u * u * u
    if kind == "out":
        return 1 - (1 - u) ** 3
    if kind == "back":
        c = 1.70158
        return 1 + (c + 1) * (u - 1) ** 3 + c * (u - 1) ** 2
    return u * u * (3 - 2 * u)


def lerp(a, b, u):
    return [x + (y - x) * u for x, y in zip(a, b)]


SH_PH = [random.uniform(0, 100) for _ in range(6)]


def pose_camera(t):
    st, en = C["start"], C.get("end") or C["start"]
    m0, m1 = (C.get("move") or [0.0, DUR])
    m0 = DUR + m0 if m0 < 0 else m0
    m1 = DUR + m1 if m1 <= 0 else m1
    u = ease((t - m0) / max(m1 - m0, 1e-3), C.get("ease", "smooth"))
    pos = Vector(lerp(st["pos"], en["pos"], u))
    look = Vector(lerp(st["look_at"], en["look_at"], u))
    cam_d.lens = st.get("lens", 50) + (en.get("lens", 50) - st.get("lens", 50)) * u
    dr = C.get("drift", 0.02)
    sk = C.get("shake", 0.0) + JOB.get("shake_extra", {}).get("amp", 0) * 0
    off = Vector((dr * 0.3 * math.sin(t * 0.37 + SH_PH[0]), dr * 0.2 * math.sin(t * 0.29 + SH_PH[1]), dr * 0.25 * math.sin(t * 0.31 + SH_PH[2])))
    if sk:
        off += Vector((sk * (math.sin(t * 7.1 + SH_PH[3]) + 0.5 * math.sin(t * 13.3 + SH_PH[4])),
                       0, sk * (math.sin(t * 6.3 + SH_PH[5]) + 0.5 * math.sin(t * 11.7))))
    CAM.location = pos + off
    q = (look - CAM.location).to_track_quat("-Z", "Y")
    e = q.to_euler()
    roll = st.get("roll", 0) + (en.get("roll", 0) - st.get("roll", 0)) * u
    CAM.rotation_euler = e
    CAM.rotation_euler.rotate_axis("Z", math.radians(roll))
    f = C.get("focus")
    if f and f in OBJ:
        cam_d.dof.focus_distance = max(0.01, (OBJ[f].matrix_world.translation - CAM.location).length)
    else:
        cam_d.dof.focus_distance = max(0.01, (look - CAM.location).length)


# --------------------------------------------------------------------------- actions
place_props()            # place_on / floor_z (before actions read the props' initial values)
INIT = {}
for a in JOB.get("actions", []):
    o = OBJ.get(a["obj"])
    if o is None and a["prop"] != "value":
        print("WARN missing object", a["obj"], flush=True)
        continue
    if a["prop"] == "location":
        INIT[(a["obj"], "location")] = list(o.location)
    elif a["prop"] == "rotation":
        INIT[(a["obj"], "rotation")] = [math.degrees(x) for x in o.rotation_euler]
    elif a["prop"] == "scale":
        INIT[(a["obj"], "scale")] = list(o.scale)


def _abs_t(v):
    return DUR + v if v < 0 else v


GROUPS = {}   # (obj, prop) -> actions sorted by start; ties keep authoring order
for a in JOB.get("actions", []):
    GROUPS.setdefault((a["obj"], a["prop"]), []).append(dict(a, _t0=_abs_t(a.get("t0", 0.0)), _t1=_abs_t(a.get("t1", 1.0))))
for g in GROUPS.values():
    g.sort(key=lambda x: x["_t0"])
for a in JOB.get("actions", []):
    if a.get("floor_z") is not None:
        FLOOR_ACTS.setdefault(a["obj"], []).append((_abs_t(a.get("t0", 0.0)), float(a["floor_z"])))
for v in FLOOR_ACTS.values():
    v.sort()


def active_action(group, t):
    """One rule for every animated property (transforms, values, visibility): the latest-started action wins;
    before the first one starts, the first one holds its 'from' value. (Phase-3 bug: 'value' actions were all
    applied in order, so a later action held ITS 'from' before starting and lit the seam glow bar from frame 1.)"""
    started = [x for x in group if x["_t0"] <= t]
    return started[-1] if started else group[0]


def apply_actions(t):
    for (name, prop), group in GROUPS.items():
        a = active_action(group, t)
        if prop == "visible":
            o = OBJ.get(name)
            vis = bool(a["to"]) if t >= a["_t0"] else (not bool(a["to"]))
            if o is not None:
                for ob in [o] + list(o.children_recursive):
                    ob.hide_render = not vis
            continue
        u = 0.0 if t < a["_t0"] else ease((t - a["_t0"]) / max(a["_t1"] - a["_t0"], 1e-3), a.get("ease", "smooth"))
        if prop == "value":
            if name in VALUE:
                frm = a["frm"] if a.get("frm") is not None else 0.0
                VALUE[name](frm + (a["to"] - frm) * u)
            continue
        o = OBJ.get(name)
        if o is None:
            continue
        frm = a["frm"] if a.get("frm") is not None else INIT[(name, prop)]
        to = a["to"]
        to = [to] * 3 if isinstance(to, (int, float)) else to
        frm = [frm] * 3 if isinstance(frm, (int, float)) else frm
        v = lerp(frm, to, u)
        if prop == "location":
            o.location = v
        elif prop == "rotation":
            o.rotation_euler = Euler([math.radians(x) for x in v])
        elif prop == "scale":
            o.scale = v


def _verts_world(ob, cap=600):
    me = ob.data
    n = len(me.vertices)
    arr = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", arr)
    arr = arr.reshape(-1, 3)
    if n > cap:
        arr = arr[:: n // cap + 1]
    M = np.array(ob.matrix_world)
    return arr @ M[:3, :3].T + M[:3, 3]


def project_points(P):
    """THE world -> screen projection (pixels, origin top-left) used for anchors, keepout boxes and anything else
    that follows an object on screen. Returns x, y, depth (depth <= 0: behind the camera)."""
    P = np.atleast_2d(np.asarray(P, dtype=np.float64))
    Minv = np.array(CAM.matrix_world.inverted())
    Q = P @ Minv[:3, :3].T + Minv[:3, 3]
    z = -Q[:, 2]
    f = cam_d.lens / cam_d.sensor_width          # sensor fit = horizontal (16:9)
    with np.errstate(divide="ignore", invalid="ignore"):
        nx = 0.5 + f * Q[:, 0] / z
        ny = 0.5 + f * (W / H) * Q[:, 1] / z
    return nx * W, (1 - ny) * H, z


def screen_point(o):
    x, y, z = project_points(np.array(o.matrix_world.translation))
    vis = bool(z[0] > 0 and 0 <= x[0] <= W and 0 <= y[0] <= H)
    return [round(float(x[0]), 1), round(float(y[0]), 1), vis]


def screen_bbox(o):
    """Pixel bbox [x0, y0, x1, y1] of an object and its visible mesh children (clipped to the frame), or None."""
    meshes = [ob for ob in [o] + list(o.children_recursive) if ob.type == "MESH" and not ob.hide_render and len(ob.data.vertices)]
    if not meshes:
        return None
    if len(meshes) > 64:   # big hierarchies (lattices, crowds): bound-box corners are plenty and much cheaper
        pts = [np.array([tuple(ob.matrix_world @ Vector(c)) for c in ob.bound_box]) for ob in meshes]
    else:
        pts = [_verts_world(ob) for ob in meshes]
    x, y, z = project_points(np.concatenate(pts))
    ok = z > 1e-4
    if not ok.any():
        return None
    xs, ys = np.clip(x[ok], 0, W), np.clip(y[ok], 0, H)
    if xs.max() - xs.min() < 1 or ys.max() - ys.min() < 1:
        return None
    return [round(float(xs.min()), 1), round(float(ys.min()), 1), round(float(xs.max()), 1), round(float(ys.max()), 1)]


# --------------------------------------------------------------------------- frame loop (render or probe)
out = Path(JOB["out_dir"]); out.mkdir(parents=True, exist_ok=True)
PROBE = bool(JOB.get("probe"))
anchors = {n: [] for n in JOB.get("anchors", [])} if PROBE else {}
CLIPS, CHECKED = [], 0
DENSE = [(g["_t0"] - 0.1, g["_t1"] + 0.1) for grp in GROUPS.values() for g in grp]   # full-rate inside actions
keepout = {n: [] for n in JOB.get("keepout", [])} if PROBE else {}   # boxes designed overlays must not cover (QA)
ONLY = set(JOB.get("only_frames", []))
W, H = JOB["width"], JOB["height"]
for f in range(1, NF + 1):
    t = (f - 1) / FPS
    S.frame_current = f
    for u in UPDATERS:
        u(t)
    apply_actions(t)
    floor_clamp(t)
    if POST:
        bpy.context.view_layer.update()
        for u in POST:
            u(t)
    pose_camera(t)
    for o, r in MOTES:
        o.hide_render = r * MOTE_CULL > (o.location - CAM.location).length
    bpy.context.view_layer.update()
    if PROBE:
        for n in anchors:
            o = OBJ.get(n) or bpy.data.objects.get(n)
            anchors[n].append(screen_point(o) if o is not None else None)
        for n in keepout:
            o = OBJ.get(n) or bpy.data.objects.get(n)
            keepout[n].append(screen_bbox(o) if o is not None else None)
        if COLL and ((f - 1) % int(COLL.get("every", 3)) == 0 or f == NF or any(a <= t <= b for a, b in DENSE)):
            CLIPS += collide_frame(f, t)
            CHECKED += 1
        continue
    fp = out / f"f_{f:05d}.jpg"
    if fp.exists() or (ONLY and f not in ONLY):
        continue
    S.render.filepath = str(fp)
    bpy.ops.render.render(write_still=True)
    if f % 30 == 0:
        print(f"[kit] frame {f}/{NF}", flush=True)
if PROBE:
    pairs = {}
    for c in CLIPS:
        k = f"{c['obj_a']}|{c['obj_b']}"
        r = pairs.setdefault(k, dict(first_t=c["t"], last_t=c["t"], frames=0, max_faces=0, max_penetration_mm=0.0, fix=c["fix"]))
        r.update(last_t=c["t"], frames=r["frames"] + 1, max_faces=max(r["max_faces"], c["overlap_faces"]))
        if c["penetration_mm"] >= r["max_penetration_mm"]:
            r.update(max_penetration_mm=c["penetration_mm"], fix=c["fix"])
    coll = dict(checked_frames=CHECKED, bodies=list(COLL.get("bodies", [])), supports=sorted(SUPPORTS),
                placed=PLACED, pairs=pairs, clips=CLIPS[:400]) if COLL else None
    (out / "probe.json").write_text(json.dumps(dict(size=[W, H], anchors=anchors, keepout=keepout, collision=coll)),
                                    encoding="utf-8")
(out / "DONE").write_text("ok", encoding="utf-8")
print("[kit] done", flush=True)
