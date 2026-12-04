"""Modeling styles (V2 module 4): one machine-readable spec that drives 3D geometry, materials, lighting and
atmosphere (Blender kit), the 2D typography (overlays), the post look (compose) and the image QA targets.

library/modeling_styles/<id>/style.yaml   the spec (sections below)      STYLE.md   the art bible for humans/agents

Three layers (MY-STYLES idea): the style's DNA (`dna_locked` keys) cannot be changed by an episode; every other
key is a secondary parameter an episode may tune in 00_brief.yaml `style_overrides`; `--style <id>` swaps the
whole style for a test render. `resolve()` merges, validates and returns one dict with:
  * the six sections (geometry, material, lighting_atmosphere, camera_post, typography_2d, qa_targets),
  * legacy flat keys the V1 code reads (exposure, world, key_color, rim_color, curtain, post, targets),
  * `hash`: content hash of everything that changes pixels.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, Field

from .cache import h

LIB = Path(__file__).resolve().parents[1] / "library" / "modeling_styles"
DEFAULT_STYLE = "tabletop_miniature_v2"
LEGACY = {"dark_tabletop_v1": "tabletop_miniature_v2"}   # old style_preset names -> modeling styles

RGB = list[float]


class Geometry(BaseModel):
    shading_mode: Literal["smooth", "flat", "weighted_normal"] = "smooth"
    bevel_multiplier: float = Field(1.0, ge=0.0, le=3.0)
    bevel_segments: Optional[int] = Field(None, ge=1, le=8)       # None: each builder's own segment count
    subdiv_level: int = Field(0, ge=0, le=2)
    character_archetype: Literal["wooden_peg", "clay_figurine", "architectural_scale_figure", "stylized_lowpoly"] = "wooden_peg"
    micro_deform: float = Field(0.0, ge=0.0, le=0.02)             # hand-made dents / paper creases (m)
    lowpoly: bool = False                                          # fewer segments on round primitives


class Imperfection(BaseModel):
    noise_bump: float = Field(0.0, ge=0.0, le=1.0)                # micro surface bump strength
    noise_scale: float = 180.0
    edge_wear_ao: float = Field(0.0, ge=0.0, le=1.0)              # AO-driven edge highlight / wear mix
    sss_mult: float = Field(1.0, ge=0.0, le=3.0)


class Palette(BaseModel):
    bg_deep: RGB
    surface_primary: RGB
    surface_secondary: RGB
    accent_warm: RGB
    accent_cool: RGB
    ink_light: str = "#f4f1ea"
    ink_muted: str = "#b9b6ae"


class Material(BaseModel):
    mode: Literal["natural", "monochrome_model", "matte_paper", "brushed_tech"] = "natural"
    roughness_bias: float = Field(0.0, ge=-0.5, le=0.5)
    roughness_range: list[float] = [0.02, 1.0]
    saturation: float = Field(1.0, ge=0.0, le=2.0)
    value_gain: float = Field(1.0, ge=0.2, le=3.0)
    mono: float = Field(0.0, ge=0.0, le=1.0)                       # 1 = every surface mapped onto the palette ramp
    tint_amount: float = Field(0.0, ge=0.0, le=1.0)                # pull toward palette.surface_primary
    metallic_boost: float = Field(0.0, ge=0.0, le=1.0)
    emission_gain: float = Field(1.0, ge=0.0, le=5.0)
    surface_imperfection: Imperfection = Imperfection()
    palette: Palette


class Lighting(BaseModel):
    world_mode: Literal["solid", "gradient_horizon", "nishita_sky", "hdri"] = "solid"
    world: RGB = [0.010, 0.011, 0.014]
    horizon: Optional[RGB] = None
    zenith: Optional[RGB] = None
    world_strength: float = 1.0
    exposure: float = 0.0
    key_fill_rim_ratio: list[float] = [1.0, 1.0, 1.0]             # energy multipliers for key / fill / rim lights
    key_color: RGB = [1.0, 0.72, 0.42]
    rim_color: RGB = [0.45, 0.70, 1.0]
    curtain: RGB = [0.025, 0.09, 0.14]
    volumetric_fog_density: float = 0.0
    fog_color: RGB = [0.6, 0.62, 0.66]
    fog_start_end: list[float] = [0.5, 60.0]


class CameraPost(BaseModel):
    focal_bands: dict[str, list[float]] = {"macro": [20, 28], "medium": [35, 50], "close": [75, 105], "micro": [40, 60]}
    fstop: float = 2.8
    vignette: float = 0.42
    bloom: float = 0.22
    film_grain: int = 2
    warmth: float = 0.0
    tone_curve: str = "agx_medium_high"


class Typography(BaseModel):
    font_title: Literal["serif_heavy", "sans_bold", "sans"] = "serif_heavy"
    font_body: Literal["serif_heavy", "sans_bold", "sans"] = "sans"
    font_strong: Literal["serif_heavy", "sans_bold", "sans"] = "sans_bold"
    font_numeric: Literal["serif_heavy", "sans_bold", "sans"] = "serif_heavy"
    colors: dict[str, str] = {"gold": "#d7a44a", "amber": "#f2b33d", "white": "#f4f1ea", "grey": "#b9b6ae", "stamp": "#e64638"}
    subtitle: dict[str, Any] = {"size_px": 44, "center_y": 983, "scrim": 0.0}
    card: dict[str, Any] = {"radius": 3, "border": "gold", "bg": "rgba(8,10,14,0.72)", "texture": "glass"}


class QATargets(BaseModel):
    luma_mean_range: list[float] = [26, 42]
    per_shot_luma_min_max: list[float] = [16, 75]
    max_adjacent_luma_jump: float = 22.0
    clip_frac_max: float = 0.01
    min_subtitle_contrast_ratio: float = 4.5


class ModelingStyle(BaseModel):
    id: str
    name: str
    description: str = ""
    dna_locked: list[str] = Field(default_factory=list)            # dotted keys episodes may not override
    geometry: Geometry = Geometry()
    material: Material
    lighting_atmosphere: Lighting = Lighting()
    camera_post: CameraPost = CameraPost()
    typography_2d: Typography = Typography()
    qa_targets: QATargets = QATargets()


class StyleError(ValueError):
    pass


def available() -> list[str]:
    return sorted(p.name for p in LIB.iterdir() if (p / "style.yaml").exists()) if LIB.exists() else []


def load(style_id: str) -> ModelingStyle:
    style_id = LEGACY.get(style_id, style_id)
    f = LIB / style_id / "style.yaml"
    if not f.exists():
        raise StyleError(f"unknown modeling style '{style_id}' (have {available()})")
    return ModelingStyle(**yaml.safe_load(f.read_text(encoding="utf-8")))


def _flat(d: dict, pre: str = "") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{pre}{k}"
        if isinstance(v, dict) and v and not key.endswith(("palette", "colors", "subtitle", "card", "focal_bands")):
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def _set(d: dict, dotted: str, v):
    keys = dotted.split(".")
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = v


def resolve(style_id: str | None = None, overrides: dict | None = None) -> dict:
    """Style + episode overrides -> one validated dict (sections + legacy flat keys + hash)."""
    st = load(style_id or DEFAULT_STYLE)
    base = st.model_dump()
    ov = _flat(overrides or {})
    locked = [k for k in ov if any(k == d or k.startswith(d + ".") for d in st.dna_locked)]
    if locked:
        raise StyleError(f"style '{st.id}': {locked} are part of the style DNA and cannot be overridden "
                         f"(locked: {st.dna_locked})")
    merged = copy.deepcopy(base)
    for k, v in ov.items():
        _set(merged, k, v)
    st = ModelingStyle(**merged)                   # re-validate after overrides
    d = st.model_dump()
    L, P = d["lighting_atmosphere"], d["camera_post"]
    legacy = dict(exposure=L["exposure"], world=L["world"], key_color=L["key_color"], rim_color=L["rim_color"],
                  curtain=L["curtain"],
                  post=dict(vignette=P["vignette"], bloom=P["bloom"], film_grain=P["film_grain"], warmth=P["warmth"]),
                  targets=dict(luma_mean=d["qa_targets"]["luma_mean_range"], clip_frac_max=d["qa_targets"]["clip_frac_max"]))
    d.update(legacy)
    d["hash"] = h(d)
    return d


def style_3d(resolved: dict) -> dict:
    """What the Blender kit receives (and what enters the 3D render cache key): geometry, material and lighting,
    flattened world/fog keys (kit.world_setup reads them as style-level defaults under set_params)."""
    L = resolved["lighting_atmosphere"]
    out = dict(geometry=resolved["geometry"], material=resolved["material"], light_ratio=L["key_fill_rim_ratio"],
               exposure=L["exposure"], world=L["world"], key_color=L["key_color"], rim_color=L["rim_color"],
               curtain=L["curtain"], world_mode=L["world_mode"], world_strength=L["world_strength"],
               fstop=resolved["camera_post"]["fstop"], tone_curve=resolved["camera_post"]["tone_curve"],
               style_id=resolved["id"])
    for k in ("horizon", "zenith"):
        if L[k] is not None:
            out[k] = L[k]
    if L["volumetric_fog_density"] > 0:
        out.update(fog_density=L["volumetric_fog_density"], fog_color=L["fog_color"],
                   fog_start=L["fog_start_end"][0], fog_end=L["fog_start_end"][1])
    return out


def episode_style_id(brief) -> str:
    """The episode's own style: 00_brief.yaml modeling_style, else the V1 style_preset through LEGACY."""
    return brief.modeling_style or LEGACY.get(brief.style_preset, brief.style_preset)


def for_episode(brief, override: str | None = None) -> tuple[dict, str | None]:
    """(resolved style, variant). `--style <id>` swaps the whole style for a test build: the episode's
    style_overrides belong to its own style and are not carried over, and the build is a *variant* whose
    reports and video go to variants/<id>/ so the episode's deliverables are never overwritten."""
    own = episode_style_id(brief)
    sid = LEGACY.get(override, override) if override else own
    if sid == own:
        return resolve(own, brief.style_overrides), None
    return resolve(sid), sid


def focal_advice(resolved: dict, shots, tier_of) -> list[dict]:
    """Shots whose lens sits outside the style's focal band for their scale tier (advisory, never a gate)."""
    bands = resolved["camera_post"]["focal_bands"]
    out = []
    for sh in shots:
        band = bands.get(tier_of(sh))
        if not band or sh.camera.start is None:
            continue
        lens = sh.camera.start.lens
        if not band[0] <= lens <= band[1]:
            out.append(dict(shot=sh.id, tier=tier_of(sh), lens=lens, band=band))
    return out
