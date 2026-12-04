"""Macro (establishing) sets, V2 module 3. Each set has the four depth layers the spec requires:
foreground framing (close silhouettes at y ~ -7..-3), a midground stage, a background horizon/skyline, and depth
atmosphere (world fog from DEFAULTS, plus set-specific volumes).

Canonical view: the camera stands near the origin looking down +y (e.g. pos [0, -10, 2.5], look_at [0, 20, 2]);
the midground subject sits around y = 4..12. Parameters in set_params override DEFAULTS and the builders' own
defaults; `seed` reshuffles every procedural choice."""
import math
import random

from .common import boxes_mesh, column, displaced_grid, facade_mat, fbm, inst, snowfall

DEFAULTS = {   # world / atmosphere per set (kit.world_setup reads these before the set is built)
    "winter_city_wide": dict(world_mode="gradient_horizon", clip_end=600, horizon=[0.16, 0.10, 0.07], zenith=[0.004, 0.007, 0.02],
                             fog_density=0.010, fog_color=[0.62, 0.56, 0.50], fog_start=0.5, fog_end=160, fog_anisotropy=0.45),
    "grand_library_lab": dict(world_mode="solid", world=[0.012, 0.009, 0.006], fog_density=0.018, fog_color=[0.92, 0.84, 0.72],
                              fog_start=0.3, fog_end=60, fog_anisotropy=0.6),
    "nordic_ice_landscape": dict(world_mode="nishita_sky", sun_elevation=6.0, sun_rotation=195.0, sun_intensity=1.0,
                                 world_strength=0.5, fog_density=0.0, clip_end=3000),
    # (world fog is off here: in this set a world Volume Scatter renders the whole frame black in EEVEE 5.0.1, while
    #  object volumes work, so depth haze is a large height-graded volume box: see set_nordic_ice_landscape)
    "museum_diorama_hall": dict(world_mode="gradient_horizon", horizon=[0.22, 0.23, 0.25], zenith=[0.10, 0.11, 0.13],
                                fog_density=0.004, fog_color=[0.85, 0.88, 0.92], fog_start=0.5, fog_end=120, fog_anisotropy=0.2),
}


# ============================================================================ winter city avenue at night
def set_winter_city_wide(K, p):
    rnd = random.Random(p.get("seed", 11))
    random.seed(p.get("seed", 11))
    Lr, RW, SW = p.get("length", 150.0), p.get("road_width", 12.0), p.get("sidewalk", 3.5)
    y0 = -15.0
    road = K.prim("plane", "road", size=1, loc=(0, y0 + Lr / 2, 0), scale=(RW, Lr, 1), mat=K.icy_ground_mat())
    K.support("ground", road)
    paint = K.mat("lanepaint", (0.75, 0.75, 0.72), rough=0.55)
    dashes = [(x, y + 1.5, 0.003, 0.14, 3.0, 0.006, 0) for x in (-RW / 4, 0.0, RW / 4) for y in range(int(y0), int(y0 + Lr), 7)]
    dashes += [(sx * (RW / 2 - 0.3), y0 + Lr / 2, 0.003, 0.14, Lr, 0.006, 0) for sx in (-1, 1)]
    boxes_mesh(K, "lanes", dashes, [paint])
    curb = K.mat("pavement", (0.10, 0.10, 0.11), rough=0.7)
    snow = K.mat("snowbank", (0.78, 0.81, 0.86), rough=0.85, sss=0.2)
    for sx, nm in ((-1, "sidewalk_l"), (1, "sidewalk_r")):
        sw = K.prim("cube", nm, loc=(sx * (RW / 2 + SW / 2), y0 + Lr / 2, 0.075), scale=(SW / 2, Lr / 2, 0.075), mat=curb)
        K.support(nm, sw)
        # snow piled along the curb (a squashed, noisy ridge)
        for k in range(18):
            yy = y0 + 4 + k * Lr / 18 + rnd.uniform(-2, 2)
            K.prim("sphere", f"curbsnow{sx}_{k}", size=1.0, loc=(sx * (RW / 2 + 0.25), yy, 0.05),
                   scale=(0.45, rnd.uniform(2.0, 4.5), rnd.uniform(0.16, 0.28)), mat=snow, seg=16, rings=8)
    rail_m = K.mat("rail", (0.05, 0.05, 0.055), rough=0.35, metal=0.9)
    rails = []
    for sx in (-1, 1):
        x = sx * (RW / 2 + 0.35)
        rails += [(x, y, 0.15 + 0.45, 0.05, 0.05, 0.9, 0) for y in [y0 + 2 + 2.5 * i for i in range(int(Lr / 2.5) - 2)]]
        rails += [(x, y0 + Lr / 2, 0.15 + h, 0.04, Lr - 6, 0.04, 0) for h in (0.5, 0.9)]
    boxes_mesh(K, "railings", rails, [rail_m])
    # street lamps: pole + arm + glowing head + a real spot (volumetric cone in the fog)
    pole_m = K.mat("lamppole", (0.03, 0.03, 0.035), rough=0.4, metal=0.8)
    head_m = K.mat("lamphead", (1, 1, 1), emit=(1.0, 0.72, 0.42), estr=p.get("head_glow", 30))
    pole = K.prim("cyl", "pole_src", size=0.09, depth=8.0, loc=(0, 0, -1000), mat=pole_m, verts=16)
    nl = int(p.get("lamps", 9))
    for i in range(nl):
        y = y0 + 6 + i * p.get("lamp_spacing", 14.0)
        for sx in (-1, 1):
            x = sx * (RW / 2 + 0.7)
            inst(K, pole, f"pole{sx}_{i}", (x, y, 4.0 + 0.15))
            K.prim("cube", f"arm{sx}_{i}", loc=(x - sx * 0.8, y, 8.0), scale=(0.8, 0.05, 0.05), mat=pole_m)
            K.prim("cube", f"head{sx}_{i}", loc=(x - sx * 1.5, y, 7.9), scale=(0.35, 0.18, 0.06), mat=head_m)
            if i < p.get("lit_lamps", 7):
                K.light("SPOT", f"lamp{sx}_{i}", (x - sx * 1.5, y, 7.8), p.get("lamp_energy", 5200), (1.0, 0.70, 0.40),
                        size=0.3, look_at=(x - sx * 2.6, y + 0.5, 0), spot=70, blend=0.6)
    # building rows: varied heights, warm random windows
    facades = [facade_mat(K, f"facade{k}", base=(0.025 + 0.01 * k, 0.024 + 0.008 * k, 0.03), lit=0.22 + 0.08 * k,
                          strength=1.6 + 0.6 * k, seed=float(k)) for k in range(3)]
    for sx in (-1, 1):
        y = y0 - 5
        k = 0
        while y < y0 + Lr - 10:
            w = rnd.uniform(9, 18)
            hgt = rnd.uniform(10, 46) if y > 15 else rnd.uniform(8, 22)
            dpt = rnd.uniform(10, 16)
            x = sx * (RW / 2 + SW + 0.6 + dpt / 2)
            K.prim("cube", f"bldg{sx}_{k}", loc=(x, y + w / 2, hgt / 2), scale=(dpt / 2, w / 2 - 0.3, hgt / 2),
                   mat=facades[rnd.randrange(3)])
            y += w
            k += 1
    # skyline: tall towers beyond the end of the avenue, dimmer and fewer lit windows
    sky_m = facade_mat(K, "skyline", base=(0.02, 0.022, 0.03), lit=0.18, strength=1.8, col_w=2.4, floor_h=3.6, seed=9.0)
    for i in range(int(p.get("towers", 22))):
        x = rnd.uniform(-70, 70)
        yy = y0 + Lr + rnd.uniform(5, 80)
        hgt = rnd.uniform(35, 130)
        K.prim("cube", f"tower{i}", loc=(x, yy, hgt / 2), scale=(rnd.uniform(5, 11), rnd.uniform(5, 11), hgt / 2), mat=sky_m)
    # foreground framing: a lamp post close on the left and a snow mound on the right
    inst(K, pole, "fg_pole", (-RW / 2 + 0.4, -7.0, 4.15), scale=(1.4, 1.4, 1.0))
    K.prim("sphere", "fg_snow", size=1.0, loc=(RW / 2 - 1.2, -6.2, 0.0), scale=(1.6, 2.2, 0.55), mat=snow)
    K.light("AREA", "moon", (10, -20, 30), p.get("moon_energy", 900), (0.5, 0.62, 1.0), size=10, look_at=(0, 30, 0))
    if p.get("snowfall", True):
        snowfall(K, (0, -2, 3.0), (7, 9, 3.0), n=int(p.get("flakes", 240)))


# ============================================================================ 19th-century lecture hall / library
def set_grand_library_lab(K, p):
    rnd = random.Random(p.get("seed", 5))
    random.seed(p.get("seed", 5))
    W, D, H = p.get("width", 24.0), p.get("depth", 36.0), p.get("height", 14.0)
    yb = D - 8                                     # back wall
    floor = K.prim("plane", "hallfloor", size=1, loc=(0, yb / 2 - 2, 0), scale=(W, D + 4, 1),
                   mat=K.wood_mat("parquet", (0.09, 0.045, 0.02), (0.18, 0.09, 0.04), rough=0.3, scale=1.2))
    K.support("floor", floor)
    wall_m = K.mat("hallwall", (0.11, 0.075, 0.05), rough=0.85)
    K.prim("plane", "wall_back", size=1, loc=(0, yb, H / 2), rot=(90, 0, 0), scale=(W, H, 1), mat=wall_m)
    K.prim("plane", "wall_left", size=1, loc=(-W / 2, yb / 2 - 2, H / 2), rot=(90, 0, 90), scale=(D + 4, H, 1), mat=wall_m)
    K.prim("plane", "wall_right", size=1, loc=(W / 2, yb / 2 - 2, H / 2), rot=(90, 0, -90), scale=(D + 4, H, 1), mat=wall_m)
    K.prim("plane", "ceiling", size=1, loc=(0, yb / 2 - 2, H), rot=(180, 0, 0), scale=(W, D + 4, 1),
           mat=K.mat("ceil", (0.06, 0.04, 0.025), rough=0.8))
    # tall arched windows on the left wall + light shafts (spots through the fog)
    glass = K.mat("archglass", (0.6, 0.7, 0.85), emit=(0.62, 0.74, 1.0), estr=p.get("window_glow", 4.0))
    frame = K.mat("archframe", (0.05, 0.035, 0.02), rough=0.6)
    mull = []
    for i in range(int(p.get("windows", 4))):
        y = 1.0 + i * 7.0
        x = -W / 2 + 0.03
        K.prim("cube", f"win{i}", loc=(x, y, 6.5), scale=(0.02, 1.2, 3.5), mat=glass)
        arch = K.prim("cyl", f"winarch{i}", size=1.2, depth=0.04, loc=(x, y, 10.0), rot=(0, 90, 0), mat=glass, verts=32)
        arch.scale = (1, 1, 1)
        mull += [(x + 0.03, y, 6.5 + dz, 0.06, 2.4, 0.06, 0) for dz in (-2.5, -1.2, 0.0, 1.2, 2.5)]
        mull += [(x + 0.03, y, 7.0, 0.06, 0.06, 7.0, 0)]
        K.light("SPOT", f"shaft{i}", (x + 0.4, y - 1.0, 9.5), p.get("shaft_energy", 9000), (0.75, 0.85, 1.0), size=0.6,
                look_at=(x + 7.5, y + 2.5, 0), spot=28, blend=0.35)
    boxes_mesh(K, "mullions", mull, [frame])
    # bookshelves: right wall + back wall, two levels with a gallery between
    wood = K.wood_mat("shelfwood", (0.10, 0.05, 0.022), (0.2, 0.1, 0.045), rough=0.5, scale=3)
    leather = [K.mat(f"leather{k}", c, rough=0.7) for k, c in enumerate(
        [(0.25, 0.05, 0.03), (0.08, 0.14, 0.08), (0.30, 0.18, 0.06), (0.10, 0.08, 0.15), (0.35, 0.27, 0.16)])]

    def shelf_unit(name, ox, oy, along_x, z0, n_units, unit_w=2.0, tiers=8, tier_h=0.55):
        boards, books = [], []
        for u in range(n_units):
            c = (ox + (u * unit_w if along_x else 0.0), oy + (0.0 if along_x else u * unit_w))
            for t in range(tiers + 1):
                z = z0 + t * tier_h
                boards.append((c[0], c[1], z, unit_w if along_x else 0.45, 0.45 if along_x else unit_w, 0.04, 0))
                if t == tiers:
                    continue
                s = -unit_w / 2 + 0.05
                while s < unit_w / 2 - 0.08:
                    bw = rnd.uniform(0.035, 0.07)
                    bh = rnd.uniform(0.28, tier_h - 0.08)
                    bx = c[0] + (s + bw / 2 if along_x else 0.0)
                    by = c[1] + (0.0 if along_x else s + bw / 2)
                    books.append((bx, by, z + 0.02 + bh / 2, bw if along_x else 0.3, 0.3 if along_x else bw, bh, rnd.randrange(5)))
                    s += bw + rnd.uniform(0.0, 0.01)
        boxes_mesh(K, name + "_boards", boards, [wood])
        boxes_mesh(K, name + "_books", books, leather)
    for lvl, z0 in enumerate((0.0, 5.6)):
        shelf_unit(f"shelfR{lvl}", W / 2 - 0.25, -2.0, False, z0, int((yb + 1) / 2.0))
        shelf_unit(f"shelfB{lvl}", -W / 2 + 1.0, yb - 0.25, True, z0, int((W - 2) / 2.0))
    # gallery walkway + balustrade at 5.2 m along the back and right walls
    K.prim("cube", "gallery_b", loc=(0, yb - 1.2, 5.25), scale=(W / 2, 0.9, 0.12), mat=wood)
    K.prim("cube", "gallery_r", loc=(W / 2 - 1.2, yb / 2 - 2, 5.25), scale=(0.9, yb / 2 + 1, 0.12), mat=wood)
    bal = [(x, yb - 2.05, 5.8, 0.06, 0.06, 1.0, 0) for x in [-W / 2 + 0.5 + 0.35 * i for i in range(int((W - 1) / 0.35))]]
    bal += [(W / 2 - 2.05, y, 5.8, 0.06, 0.06, 1.0, 0) for y in [-2.0 + 0.35 * i for i in range(int(yb / 0.35))]]
    bal += [(0, yb - 2.05, 6.32, W, 0.1, 0.06, 0), (W / 2 - 2.05, yb / 2 - 2, 6.32, 0.1, yb + 2, 0.06, 0)]
    boxes_mesh(K, "balustrade", bal, [wood])
    # library ladders leaning on the right shelves
    lad = []
    for ly in (4.0, 13.0):
        for sxo in (-0.25, 0.25):
            lad.append((W / 2 - 0.9, ly + sxo, 2.6, 0.05, 0.05, 5.2, 0))
        lad += [(W / 2 - 0.9, ly, 0.3 + 0.32 * k, 0.04, 0.5, 0.03, 0) for k in range(15)]
    boxes_mesh(K, "ladders", lad, [wood])
    # colonnade: two rows of columns, receding
    stone = K.mat("stone", (0.42, 0.37, 0.30), rough=0.6)
    for sx in (-1, 1):
        for i in range(int(p.get("columns", 6))):
            column(K, f"col{sx}_{i}", (sx * (W / 2 - 4.0), -1.0 + i * 5.0, 0.0), 10.0, 0.38, stone)
    # midground: central demonstration table with apparatus and candles
    tw = K.wood_mat("lecturewood", (0.12, 0.06, 0.025), (0.24, 0.12, 0.05), scale=4)
    top = K.prim("cube", "lecture_table", loc=(0, 7.0, 0.93), scale=(1.6, 0.6, 0.03), mat=tw)
    K.support("table", top)
    K.prim("cube", "lecture_body", loc=(0, 7.0, 0.46), scale=(1.5, 0.5, 0.45), mat=tw)
    glassm = K.mat("labglass", (0.85, 0.92, 1.0), rough=0.05, trans=1.0)
    brass = K.mat("labbrass", (0.75, 0.52, 0.22), rough=0.3, metal=1.0)
    K.prim("sphere", "flask", size=0.12, loc=(0.7, 7.0, 1.08), mat=glassm)
    K.prim("cyl", "flaskneck", size=0.03, depth=0.2, loc=(0.7, 7.0, 1.25), mat=glassm)
    K.prim("cyl", "retort_rod", size=0.012, depth=0.7, loc=(-0.8, 7.1, 1.31), mat=brass)
    K.prim("torus", "retort_ring", size=0.09, minor=0.008, loc=(-0.72, 7.1, 1.35), mat=brass)
    for cx in (-1.3, 1.3):
        K.build_candle(f"lcandle{cx}", (cx, 6.85, 0.96))
    # foreground framing: an armillary globe and a brass telescope close to the lens (they fall out of focus)
    dark = K.mat("fgbrass", (0.35, 0.24, 0.10), rough=0.35, metal=1.0)
    K.prim("cyl", "fg_stand", size=0.05, depth=1.1, loc=(-2.4, -4.2, 0.55), mat=dark)
    K.prim("sphere", "fg_globe", size=0.42, loc=(-2.4, -4.2, 1.45), mat=K.mat("globe", (0.25, 0.18, 0.08), rough=0.5))
    K.prim("torus", "fg_ring", size=0.5, minor=0.015, loc=(-2.4, -4.2, 1.45), rot=(60, 0, 20), mat=dark)
    K.prim("cyl", "fg_scope", size=0.08, depth=1.6, loc=(2.3, -3.6, 1.35), rot=(0, 70, 25), mat=dark)
    # warm interior light: chandeliers + fill
    for i, y in enumerate((2.0, 10.0, 18.0)):
        K.prim("sphere", f"chand{i}", size=0.35, loc=(0, y, H - 3.0), mat=K.mat("chandglow", (1, 1, 1), emit=(1.0, 0.75, 0.45), estr=18))
        K.light("POINT", f"chandL{i}", (0, y, H - 3.4), p.get("chandelier_energy", 1500), (1.0, 0.72, 0.42), size=0.4)
    K.light("AREA", "hallfill", (0, -8, 6), p.get("fill_energy", 600), (1.0, 0.85, 0.65), size=6, look_at=(0, 8, 2))
    K.light("SPOT", "tablekey", (1.5, 4.0, 5.5), p.get("table_energy", 1800), (1.0, 0.8, 0.55), size=0.3,
            look_at=(0, 7.0, 0.95), spot=30, blend=0.5)
    if p.get("dust", True):
        K.dust_motes((0, 4, 3), (6, 6, 3), n=120, r=0.006, strength=1.6)


# ============================================================================ frozen lake + mountains at dusk
def set_nordic_ice_landscape(K, p):
    rnd = random.Random(p.get("seed", 3))
    random.seed(p.get("seed", 3))
    seed = float(p.get("seed", 3))
    import bpy
    ice = bpy.data.materials.new("lakeice")       # glossy dark ice with frozen crack lines (Voronoi cell edges)
    ice.use_nodes = True
    nt = ice.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    edges = []
    for sc, w in ((0.06, 0.004), (0.22, 0.006)):
        vo = nt.nodes.new("ShaderNodeTexVoronoi")
        vo.feature = "DISTANCE_TO_EDGE"
        vo.inputs["Scale"].default_value = sc
        nt.links.new(geo.outputs["Position"], vo.inputs["Vector"])
        st = nt.nodes.new("ShaderNodeMath"); st.operation = "LESS_THAN"; st.inputs[1].default_value = w
        nt.links.new(vo.outputs["Distance"], st.inputs[0])
        edges.append(st.outputs[0])
    mx = nt.nodes.new("ShaderNodeMath"); mx.operation = "MAXIMUM"
    nt.links.new(edges[0], mx.inputs[0]); nt.links.new(edges[1], mx.inputs[1])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "CONSTANT"
    ramp.color_ramp.elements[0].color = (*p.get("ice_color", [0.30, 0.42, 0.52]), 1)
    ramp.color_ramp.elements[1].position = 0.5
    ramp.color_ramp.elements[1].color = (0.75, 0.82, 0.88, 1)           # cracks show white (trapped air)
    nt.links.new(mx.outputs[0], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.06
    lake = K.prim("plane", "lake", size=1, loc=(0, 60, 0), scale=(140, 170, 1), mat=ice)
    K.support("ground", lake)
    snow = K.mat("snowfield", (0.80, 0.84, 0.90), rough=0.9, sss=0.25)
    rx, ry = p.get("lake_radius", [42.0, 75.0])

    def banks(x, y):                       # grid-local coordinates (the grid is centred on the lake at y = 45)
        d = math.sqrt((x / rx) ** 2 + (y / ry) ** 2)
        if d < 1.0:
            return -0.3
        return min(9.0, (d - 1.0) * 14.0) + 1.6 * fbm(x * 0.03, y * 0.03, 4, seed) + 0.6 * fbm(x * 0.15, y * 0.15, 2, seed + 7)
    displaced_grid(K, "banks", (420, 420), int(p.get("terrain_res", 150)), banks, loc=(0, 45, 0), mat=snow)
    # mountains: two receding ridges (the far one paler through the fog)
    mtn = K.mat("mountain", (0.62, 0.68, 0.78), rough=0.85, sss=0.1)

    def ridge(amp, base, s):
        return lambda x, y: max(0.0, base + amp * (0.6 + fbm(x * 0.004, y * 0.01, 5, s)) * (1 - abs(y) / 120))
    if p.get("ridges", True):
        displaced_grid(K, "ridge_near", (1400, 240), 140, ridge(150, -20, seed + 1), loc=(0, 460, -5), mat=mtn)
        displaced_grid(K, "ridge_far", (2200, 300), 140, ridge(320, -40, seed + 2), loc=(0, 820, -10), mat=mtn)
    # pines along the shore
    pine_m = K.mat("pine", (0.02, 0.05, 0.035), rough=0.8)
    cone = K.prim("cone", "pine_src", size=1.0, depth=2.0, loc=(0, 0, -1000), mat=pine_m, verts=10)
    for i in range(int(p.get("pines", 70))):
        a = rnd.uniform(0.15 * math.pi, 0.85 * math.pi) if i % 3 else rnd.uniform(-0.2 * math.pi, 1.2 * math.pi)
        r = rnd.uniform(1.05, 1.5)
        x, y = rx * r * math.cos(a), 45 + ry * r * math.sin(a)
        z = max(0.0, banks(x, y - 45))
        hgt = rnd.uniform(4, 11)
        for k in range(3):
            inst(K, cone, f"pine{i}_{k}", (x, y, z + hgt * (0.35 + 0.25 * k)), scale=(hgt * (0.28 - 0.06 * k),) * 2 + (hgt * 0.25,))
    # depth atmosphere: (1) aerial haze over terrain and mountains, (2) low cold fog over the ice; both are volume
    # boxes whose density falls off with height (object volumes; see DEFAULTS for why not a world volume)
    _fog_box(K, "aerialhaze", (0, 700, 150), (1600, 760, 150), p.get("haze", 0.0018), (0.78, 0.85, 0.96))
    if p.get("ground_fog", 0.05) > 0:
        _fog_box(K, "lakefog", (0, 40, 1.5), (90, 90, 1.5), p.get("ground_fog", 0.05), (0.8, 0.86, 0.95))
    _nordic_fg(K, p, snow)


def _fog_box(K, name, loc, half, density, color):
    import bpy
    box = K.prim("cube", name, loc=loc, scale=half)
    fm = bpy.data.materials.new(name + "_m")
    fm.use_nodes = True
    nt = fm.node_tree
    for n in list(nt.nodes):
        if n.type != "OUTPUT_MATERIAL":
            nt.nodes.remove(n)
    outn = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    vol = nt.nodes.new("ShaderNodeVolumePrincipled")
    vol.inputs["Color"].default_value = (*color, 1)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    inv = nt.nodes.new("ShaderNodeMath"); inv.operation = "SUBTRACT"; inv.inputs[0].default_value = 1.0
    sq = nt.nodes.new("ShaderNodeMath"); sq.operation = "POWER"; sq.inputs[1].default_value = 2.0
    mul = nt.nodes.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; mul.inputs[1].default_value = density
    nt.links.new(tc.outputs["Generated"], sep.inputs[0])
    nt.links.new(sep.outputs["Z"], inv.inputs[1])
    nt.links.new(inv.outputs[0], sq.inputs[0])
    nt.links.new(sq.outputs[0], mul.inputs[0])
    nt.links.new(mul.outputs[0], vol.inputs["Density"])
    nt.links.new(vol.outputs[0], outn.inputs["Volume"])
    box.data.materials.append(fm)
    return box


def _nordic_fg(K, p, snow):
    # foreground framing: snow bank shoulder + rocks close to the lens
    K.prim("sphere", "fg_bank", size=1.0, loc=(-3.4, -6.0, -0.2), scale=(3.0, 2.5, 0.9), mat=snow)
    rock = K.mat("rock", (0.08, 0.085, 0.09), rough=0.75)
    for i, (x, y, s) in enumerate(((2.8, -5.5, 0.55), (3.6, -4.6, 0.35), (-1.9, -5.2, 0.3))):
        K.prim("sphere", f"fg_rock{i}", size=s, loc=(x, y, s * 0.3), scale=(1.3, 1.0, 0.7), mat=rock, seg=12, rings=8)
    if p.get("sun_energy", 1.4) > 0:
        K.light("SUN", "dusk_sun", (0, 0, 50), p.get("sun_energy", 1.4), (1.0, 0.62, 0.38), look_at=(0, 200, 0))


# ============================================================================ modern exhibition hall with a city model
def set_museum_diorama_hall(K, p):
    rnd = random.Random(p.get("seed", 8))
    random.seed(p.get("seed", 8))
    import bpy
    grid = bpy.data.materials.new("gridfloor")
    grid.use_nodes = True
    nt = grid.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    geo = nt.nodes.new("ShaderNodeNewGeometry")   # world position: 1 m grid regardless of the plane's scale
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geo.outputs["Position"], sep.inputs[0])

    def line(axis):
        f = nt.nodes.new("ShaderNodeMath"); f.operation = "FRACT"
        nt.links.new(sep.outputs[axis], f.inputs[0])
        g = nt.nodes.new("ShaderNodeMath"); g.operation = "LESS_THAN"; g.inputs[1].default_value = 0.025
        nt.links.new(f.outputs[0], g.inputs[0])
        return g.outputs[0]
    mx = nt.nodes.new("ShaderNodeMath"); mx.operation = "MAXIMUM"
    nt.links.new(line("X"), mx.inputs[0]); nt.links.new(line("Y"), mx.inputs[1])
    ramp = nt.nodes.new("ShaderNodeValToRGB")          # grid lines: 0 -> floor colour, 1 -> line colour
    ramp.color_ramp.interpolation = "CONSTANT"
    ramp.color_ramp.elements[0].color = (0.32, 0.33, 0.35, 1)
    ramp.color_ramp.elements[1].position = 0.5
    ramp.color_ramp.elements[1].color = (0.12, 0.13, 0.15, 1)
    nt.links.new(mx.outputs[0], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.35
    floor = K.prim("plane", "gridfloor", size=1, loc=(0, 20, 0), scale=(90, 90, 1), mat=grid)
    K.support("floor", floor)
    white = K.mat("plinthwhite", (0.82, 0.82, 0.80), rough=0.5)
    bass = K.mat("basswood", (0.78, 0.68, 0.52), rough=0.6)
    S_ = p.get("plinth", 16.0)
    plinth = K.prim("cube", "plinth", loc=(0, 10, 0.3), scale=(S_ / 2, S_ / 2, 0.3), mat=white)
    K.support("plinth", plinth)
    blocks = []
    n = int(p.get("blocks", 14))
    cell = (S_ - 1.0) / n
    for i in range(n):
        for j in range(n):
            if i in (n // 3, 2 * n // 3) or j in (n // 2,):
                continue          # avenues
            bx, by = -S_ / 2 + 0.5 + (i + 0.5) * cell, 10 - S_ / 2 + 0.5 + (j + 0.5) * cell
            d = math.hypot(bx, by - 10) / (S_ / 2)
            hgt = max(0.15, rnd.uniform(0.2, 1.0) * (2.6 * (1 - d) + 0.3))
            blocks.append((bx, by, 0.6 + hgt / 2, cell * 0.78, cell * 0.78, hgt, rnd.randrange(2)))
    boxes_mesh(K, "citymodel", blocks, [white, bass])
    # exhibit walls at several depths
    wall = K.mat("exwall", (0.70, 0.71, 0.72), rough=0.8)
    panel = K.mat("expanel", (0.15, 0.25, 0.35), emit=(0.25, 0.45, 0.7), estr=0.6)
    K.prim("plane", "backwall", size=1, loc=(0, 45, 7), rot=(90, 0, 0), scale=(90, 14, 1), mat=wall)
    for k, (x, y, w) in enumerate(((-18, 28, 12), (16, 32, 14), (-4, 38, 18))):
        K.prim("cube", f"exwall{k}", loc=(x, y, 3.2), scale=(w / 2, 0.15, 3.2), mat=wall)
        K.prim("cube", f"expanel{k}", loc=(x, y - 0.17, 3.4), scale=(w / 2 - 1.0, 0.01, 1.8), mat=panel)
    # ceiling track lights: rails with rows of small glowing heads + a few real spots on the model
    track = K.mat("track", (0.05, 0.05, 0.055), rough=0.4, metal=0.8)
    headg = K.mat("trackhead", (1, 1, 1), emit=(1.0, 0.92, 0.82), estr=25)
    rails, heads = [], []
    for x in range(-24, 25, 6):
        rails.append((x, 20, 9.0, 0.08, 60, 0.06, 0))
        heads += [(x, y, 8.85, 0.16, 0.16, 0.22, 0) for y in range(-8, 48, 3)]
    boxes_mesh(K, "tracks", rails, [track])
    boxes_mesh(K, "trackheads", heads, [headg])
    for k, (x, y) in enumerate(((-6, 4), (6, 4), (-6, 16), (6, 16), (0, 10))):
        K.light("SPOT", f"modelspot{k}", (x, y, 8.7), p.get("spot_energy", 2500), (1.0, 0.94, 0.86), size=0.2,
                look_at=(x * 0.4, 10 + (y - 10) * 0.4, 0.6), spot=40, blend=0.5)
    K.light("AREA", "hallsky", (0, 20, 12), p.get("sky_energy", 2500), (0.9, 0.93, 1.0), size=40, look_at=(0, 20, 0))
    # foreground framing: stanchions with a rope barrier close to the lens
    post_m = K.mat("stanchion", (0.6, 0.6, 0.62), rough=0.25, metal=1.0)
    rope_m = K.mat("rope", (0.45, 0.05, 0.06), rough=0.7)
    posts = [(x, -5.5, 0.5, 0.06, 0.06, 1.0, 0) for x in (-4.5, -1.5, 1.5, 4.5)]
    boxes_mesh(K, "fg_stanchions", posts, [post_m])
    for k, (a, b) in enumerate(((-4.5, -1.5), (1.5, 4.5))):
        K.prim("cyl", f"fg_rope{k}", size=0.02, depth=b - a, loc=((a + b) / 2, -5.5, 0.85), rot=(0, 90, 0), mat=rope_m)


BUILDERS = dict(winter_city_wide=set_winter_city_wide, grand_library_lab=set_grand_library_lab,
                nordic_ice_landscape=set_nordic_ice_landscape, museum_diorama_hall=set_museum_diorama_hall)
