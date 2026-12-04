"""Shared builders for the macro sets. Everything takes `K` (the kit namespace: prim, mat, light, parent, ...),
so these modules stay importable inside Blender without a circular import of kit.py.

Performance rules for big sets: repeated objects are LINKED duplicates (one mesh, many objects), and dense small
geometry (books, window mullions, city blocks) is generated as ONE mesh per group with from_pydata."""
import math
import random

import bpy
from mathutils import Vector, noise


def inst(K, src, name, loc, rot=(0, 0, 0), scale=(1, 1, 1)):
    """Linked duplicate of `src` (shares its mesh and materials)."""
    o = K.link_new(name, src.data)
    o.location = loc
    o.rotation_euler = [math.radians(a) for a in rot]
    o.scale = scale
    return o


def boxes_mesh(K, name, boxes, mats):
    """One mesh object made of many axis-aligned boxes: boxes = [(cx, cy, cz, sx, sy, sz, mat_index)] (full sizes)."""
    verts, faces, mi = [], [], []
    for cx, cy, cz, sx, sy, sz, m in boxes:
        b = len(verts)
        hx, hy, hz = sx / 2, sy / 2, sz / 2
        verts += [(cx + x, cy + y, cz + z) for z in (-hz, hz) for y in (-hy, hy) for x in (-hx, hx)]
        for f in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)):
            faces.append(tuple(b + i for i in f))
            mi.append(m)
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    for m in mats:
        me.materials.append(m)
    me.polygons.foreach_set("material_index", mi)
    me.update()
    return K.link_new(name, me)


def facade_mat(K, name, base=(0.03, 0.03, 0.035), warm=(1.0, 0.68, 0.36), lit=0.45, strength=6.0, col_w=1.8, floor_h=3.2,
               seed=0.0):
    """Building facade with a procedural window grid: windows every col_w m along the facade and floor_h m up;
    a random share `lit` of them glows warm. Uses u = x + y in world space, so faces facing x or y both work
    (buildings are static, so world coordinates do not swim)."""
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    nt = m.node_tree
    N, L = nt.nodes, nt.links
    bsdf = next(n for n in N if n.type == "BSDF_PRINCIPLED")
    geo = N.new("ShaderNodeNewGeometry")         # WORLD position: windows keep their size on scaled boxes
    sep = N.new("ShaderNodeSeparateXYZ")
    L.new(geo.outputs["Position"], sep.inputs[0])

    def math_node(op, a=None, b=None, va=None, vb=None):
        n = N.new("ShaderNodeMath")
        n.operation = op
        for i, (sock, val) in enumerate(((a, va), (b, vb))):
            if sock is not None:
                L.new(sock, n.inputs[i])
            elif val is not None:
                n.inputs[i].default_value = val
        return n.outputs[0]
    u = math_node("ADD", sep.outputs["X"], sep.outputs["Y"])
    uu = math_node("DIVIDE", u, vb=col_w)
    vv = math_node("DIVIDE", sep.outputs["Z"], vb=floor_h)
    fu, fv = math_node("FRACT", uu), math_node("FRACT", vv)
    cu, cv = math_node("FLOOR", uu), math_node("FLOOR", vv)
    win_u = math_node("MULTIPLY", math_node("GREATER_THAN", fu, vb=0.22), math_node("LESS_THAN", fu, vb=0.78))
    win_v = math_node("MULTIPLY", math_node("GREATER_THAN", fv, vb=0.28), math_node("LESS_THAN", fv, vb=0.78))
    win = math_node("MULTIPLY", win_u, win_v)
    comb = N.new("ShaderNodeCombineXYZ")
    L.new(cu, comb.inputs[0])
    L.new(cv, comb.inputs[1])
    comb.inputs[2].default_value = seed
    wn = N.new("ShaderNodeTexWhiteNoise")
    wn.noise_dimensions = "3D"
    L.new(comb.outputs[0], wn.inputs["Vector"])
    on = math_node("LESS_THAN", wn.outputs["Value"], vb=lit)
    glow = math_node("MULTIPLY", win, on)
    var = math_node("ADD", math_node("MULTIPLY", wn.outputs["Value"], vb=0.8), vb=0.6)    # per-window brightness
    es = math_node("MULTIPLY", math_node("MULTIPLY", glow, var), vb=strength)
    bsdf.inputs["Base Color"].default_value = (*base, 1)
    bsdf.inputs["Roughness"].default_value = 0.8
    emis_col = "Emission Color" if "Emission Color" in bsdf.inputs else "Emission"
    bsdf.inputs[emis_col].default_value = (*warm, 1)
    L.new(es, bsdf.inputs["Emission Strength"])
    L.new(math_node("ADD", math_node("MULTIPLY", win, vb=-0.6), vb=0.8), bsdf.inputs["Roughness"])   # glossier glass
    return m


def snowfall(K, center, extent, n=160, r=0.012, speed=0.6, strength=1.2, color=(0.88, 0.92, 1.0)):
    """Falling snow: flakes drift down and wrap to the top of the volume (deterministic per frame)."""
    m = K.mat("snowflake", (1, 1, 1), emit=color, estr=strength)
    src = K.prim("sphere", "flake_src", size=r, loc=(0, 0, -1000), mat=m, seg=8, rings=6)
    flakes = []
    for i in range(n):
        p = Vector(center) + Vector([random.uniform(-e, e) for e in extent])
        o = inst(K, src, f"flake{i}", p, scale=[random.uniform(0.6, 1.4)] * 3)
        flakes.append((o, p.copy(), random.uniform(0, 6.28), speed * random.uniform(0.7, 1.3)))
        K.MOTES.append((o, r))
    z0, H = center[2] - extent[2], 2 * extent[2]

    def upd(t):
        for o, p, ph, sp in flakes:
            z = z0 + ((p.z - z0 - sp * t) % H)
            o.location = (p.x + 0.12 * math.sin(t * 0.8 + ph), p.y + 0.08 * math.cos(t * 0.6 + ph), z)
    K.UPDATERS.append(upd)


def column(K, name, loc, h, r, m):
    """Classical column: shaft + base + capital (three meshes parented to the shaft)."""
    shaft = K.prim("cyl", name, size=r, depth=h, loc=(loc[0], loc[1], loc[2] + h / 2), mat=m, verts=24)
    for part, z, s in (("base", 0.0, 1.35), ("cap", h, 1.4)):
        b = K.prim("cube", f"{name}.{part}", loc=(loc[0], loc[1], loc[2] + z + (0.1 if part == "base" else -0.1)),
                   scale=(r * s, r * s, 0.1), mat=m)
        K.parent(b, shaft)
    return shaft


def displaced_grid(K, name, size, n, height_fn, loc=(0, 0, 0), mat=None):
    """n x n grid of `size` m, z = height_fn(x, y): terrain, snow banks, mountain ridges."""
    verts, faces = [], []
    for j in range(n + 1):
        for i in range(n + 1):
            x, y = (i / n - 0.5) * size[0], (j / n - 0.5) * size[1]
            verts.append((x, y, height_fn(x, y)))
    for j in range(n):
        for i in range(n):
            a = j * (n + 1) + i
            faces.append((a, a + 1, a + n + 2, a + n + 1))
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    o = K.link_new(name, me)
    o.location = loc
    if mat is not None:
        me.materials.append(mat)
    K.smooth(o)
    return o


def fbm(x, y, octaves=4, seed=0.0):
    v, a, f = 0.0, 1.0, 1.0
    for _ in range(octaves):
        v += a * noise.noise(Vector((x * f, y * f, seed)))
        a *= 0.5
        f *= 2.0
    return v
