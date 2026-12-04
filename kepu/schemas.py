"""Data contracts for the kepu pipeline (topic-agnostic).

Authoring files (human / LLM written, YAML):
  00_brief.yaml      episode meta, brand, voice, style preset
  01_facts.yaml      claims with sources + licence           -> gate G1
  02_script.yaml     chapters -> lines                        -> gate G2
  05_storyboard.yaml shots anchored to line ids               -> gates G3/G4
Derived files (pipeline written, JSON):
  04_timeline.json   audio-driven absolute timing
  06_asset_manifest.json, qa/qa_report.json
"""
from __future__ import annotations

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

SHOT_TYPES = (
    "POV_CLOSE", "CHAR_STAGE", "PROP_METAPHOR", "DOC_ON_DESK", "ARCHIVE_FRAME", "DATA_PROP",
    "SILHOUETTE_STAGE", "XRAY_ANATOMY", "MICRO_VIEW", "MAP_PLATE", "SIM_MINIATURE", "TITLE_CARD",
    "SOCIAL_CARD", "BLACKOUT", "END_CARD",
    "ESTAB_WIDE", "ENV_AERIAL", "ARCH_HALL",          # V2 macro tier: establishing / aerial / large interior
)
SCALE_TIERS = ("macro", "medium", "close", "micro")
TIER_BY_TYPE = {"ESTAB_WIDE": "macro", "ENV_AERIAL": "macro", "ARCH_HALL": "macro",
                "MICRO_VIEW": "micro", "XRAY_ANATOMY": "micro",
                "POV_CLOSE": "close", "DOC_ON_DESK": "close", "DATA_PROP": "close", "PROP_METAPHOR": "close",
                "ARCHIVE_FRAME": "close"}


# ----------------------------------------------------------------------------- brief / facts
class Voice(BaseModel):
    # V2 6.3: pluggable TTS backends (kepu/tts.py PROVIDERS). edge = Edge-TTS (default, free, word boundaries);
    # kokoro_local = offline Kokoro-82M; gemini_tts / openai_compatible = commercial expressive voices.
    provider: Literal["edge", "kokoro_local", "gemini_tts", "openai_compatible"] = "edge"
    voice_id: str = "zh-CN-YunxiNeural"
    rate: str = "+0%"
    pitch: str = "+0Hz"
    max_internal_pause: float = 0.22   # compress TTS comma/space pauses to this (s)
    model: Optional[str] = None        # backend model id (gemini / openai_compatible) or Kokoro language code
    endpoint: Optional[str] = None     # openai_compatible: base URL of the /v1/audio/speech server
    api_key_env: Optional[str] = None  # name of the environment variable holding the API key (never the key)
    instructions: Optional[str] = None # delivery direction for backends that take one (tone, pace)


class Brand(BaseModel):
    name: str = "小知识工坊"
    show_logo: bool = True


class Brief(BaseModel):
    slug: str
    title: str
    kicker: str = ""
    style_preset: str = "dark_tabletop_v1"           # V1 name; mapped to a modeling style (modeling_style.LEGACY)
    modeling_style: Optional[str] = None             # library/modeling_styles/<id>; wins over style_preset
    style_overrides: dict = Field(default_factory=dict)   # secondary style parameters for this episode (not DNA)
    voice: Voice = Voice()
    brand: Brand = Brand()
    width: int = 1920
    height: int = 1080
    fps: int = 30
    credits: str = "旁白：Edge-TTS 合成语音 · 音乐与音效：程序生成"
    target_duration: Optional[list[float]] = None   # [min_s, max_s]; None = script estimate +-25 % (qa.target_duration)


FACT_BASIS = ("literature", "calculation", "history", "common_knowledge")
FACT_KIND = ("fact", "calculation", "estimate", "inference")
ESTIMATE_MARKERS = ("≈", "估算")   # what must appear on screen when a line rests on an estimate/inference


class Fact(BaseModel):
    id: str
    claim: str
    source: str
    url: str = ""
    basis: Literal["literature", "calculation", "history", "common_knowledge"] = "literature"   # where it comes from
    kind: Literal["fact", "calculation", "estimate", "inference"] = "fact"                      # how certain it is
    note: str = ""
    status: Literal["draft", "approved", "rejected"] = "draft"

    @model_validator(mode="before")
    @classmethod
    def _legacy_kind(cls, d):
        """Pre-Phase-1 files used `kind` for the basis (literature/history/...): migrate on load."""
        if isinstance(d, dict) and "basis" not in d and d.get("kind") in FACT_BASIS:
            d = dict(d)
            d["basis"] = d.pop("kind")
            d["kind"] = "calculation" if d["basis"] == "calculation" else "fact"
        return d


class Facts(BaseModel):
    facts: list[Fact]


# ----------------------------------------------------------------------------- script
PAUSE_KIND = Literal["line", "group", "chapter"]
BANNED_PUNCT = "，。；：！"  # converted to spaces for on-screen subtitles


class Line(BaseModel):
    """Unknown keys are an error (extra="forbid"): a field the schema does not declare used to vanish silently
    (that is how every `say` reading was lost before V2)."""
    model_config = dict(extra="forbid")

    id: str
    text: str                       # subtitle text; spaces = short pause, no ，。
    say: Optional[str] = None       # what TTS reads when it differs from the subtitle (numbers, symbols, English)
    pause_after: PAUSE_KIND = "line"
    fact_refs: list[str] = Field(default_factory=list)
    emphasis: list[str] = Field(default_factory=list)
    claim: Optional[bool] = None    # None: lines with numbers count as claims; True/False overrides
    asr: Optional[str] = None       # expected ASR transcript when it legitimately differs from the text (homophones)
    rate: Optional[str] = None      # per-line TTS rate override, e.g. "-12%" (delivery, not copy)
    pitch: Optional[str] = None     # per-line TTS pitch override, e.g. "-2Hz"
    hush_before: float = Field(0.0, ge=0.0, le=3.0)   # dramatic silence before the line: BGM dips to -36 dB (s)

    def spoken(self) -> str:
        return self.say or self.text

    @field_validator("text")
    @classmethod
    def _no_banned(cls, v: str) -> str:
        bad = [c for c in v if c in BANNED_PUNCT]
        if bad:
            raise ValueError(f"subtitle text must not contain {''.join(bad)} (use a space): {v}")
        return v


class Chapter(BaseModel):
    id: str
    role: Literal["hook", "body", "turn", "ending"] = "body"
    music: Optional[Literal["suspense", "curious", "chamber", "clear", "warm"]] = None   # BGM texture (None: by role)
    breath_after: float = 1.6      # chapter breath (s); BGM swells here
    lines: list[Line]


class Script(BaseModel):
    max_line_chars: int = 22
    chapters: list[Chapter]

    def all_lines(self) -> list[Line]:
        return [ln for ch in self.chapters for ln in ch.lines]

    @model_validator(mode="after")
    def _unique(self):
        ids = [l.id for l in self.all_lines()]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"duplicate line ids {dup}")
        return self


def count_chars(s: str) -> int:
    return len(re.findall(r"[一-鿿0-9A-Za-z]", s))


# ----------------------------------------------------------------------------- storyboard
Vec3 = list[float]


class CamPose(BaseModel):
    pos: Vec3
    look_at: Vec3
    lens: float = 50.0
    roll: float = 0.0


class Camera(BaseModel):
    start: Optional[CamPose] = None          # None + continuous transition -> previous shot end
    end: Optional[CamPose] = None            # None -> same as start (locked off with drift)
    ease: Literal["linear", "smooth", "in", "out"] = "smooth"
    fstop: Optional[float] = None            # None -> the modeling style's camera_post.fstop
    focus: Optional[str] = None              # object name or None -> look_at distance
    shake: float = 0.0                        # handheld amplitude (m)
    drift: float = 0.02                       # tiny idle drift so frames are never frozen
    move: Optional[list[float | str]] = None  # [t0, t1] window of the start->end move (times like actions)


class Action(BaseModel):
    obj: str
    prop: Literal["location", "rotation", "scale", "value", "visible"]
    to: Any
    frm: Any = None                           # None -> object's initial value
    t0: float | str = 0.0                     # sec from shot start (neg = from end) | line:<id> | line_end:<id> | word:<id>:<w>
    t1: float | str = 1.0                     # same, or "+<sec>" relative to t0
    ease: Literal["linear", "smooth", "in", "out", "back"] = "smooth"
    floor_z: Optional[float] = None           # from t0 on, the object may not sink below this z (floor_clamp)


class Prop(BaseModel):
    kind: str                                 # builder name in blender kit
    name: str
    at: Vec3 = [0, 0, 0]
    rot: Vec3 = [0, 0, 0]
    scale: float | Vec3 = 1.0
    params: dict[str, Any] = Field(default_factory=dict)
    place_on: Optional[str] = None            # support to rest on (desk, floor, ground, table or another prop): the
                                              # evaluated mesh's lowest point is snapped onto it (+clearance) and kept
                                              # there every frame (floor_clamp)
    clearance: float = 0.001                  # contact gap (m)
    floor_z: Optional[float] = None           # explicit floor for floor_clamp (overrides the place_on surface)
    collide: bool = True                      # part of the probe-time collision gate


# Overlay data fields that are on-screen COPY (writer-owned, live in 02b_onscreen.yaml); everything else in
# `data` (x, y, w, size, ...) is layout and stays in the storyboard.
COPY_FIELDS = ("text", "kicker", "hl", "src", "label", "value", "note", "name", "role", "title", "sub", "brand",
               "refs", "credits",
               # prop textures (V2 6.1 literature page): bibliographic data and a verbatim excerpt of the source
               "journal", "author", "meta", "abstract", "highlight", "source_id", "license")


class OnscreenCopy(BaseModel):
    """02b_onscreen.yaml: on-screen copy items, keyed `<shot>.<tpl>[#n]`, referenced by OverlayCue.copy.
    Written by the agy writer (WRITER_POLICY.md: overlay text is copy); the storyboard only places it."""
    items: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @field_validator("items")
    @classmethod
    def _copy_only(cls, v):
        for k, d in v.items():
            extra = [f for f in d if f not in COPY_FIELDS]
            if extra:
                raise ValueError(f"on-screen item {k}: {extra} are not copy fields (layout belongs in the storyboard)")
        return v


class OverlayCue(BaseModel):
    tpl: str                                  # template name in overlays/templates
    copy_: Optional[str] = Field(None, alias="copy")   # key into 02b_onscreen.yaml (merged into data on load)
    data: dict[str, Any] = Field(default_factory=dict)
    at: float | str = "shot_start"            # shot_start | line:<id> | word:<line_id>:<word> | sec
    until: float | str = "shot_end"                 # shot_end | line_end:<id> | +<sec duration>
    anchor: Optional[str] = None              # 3D object whose projection drives the leader line
    sfx: Optional[str] = "auto"
    pass_: bool = Field(False, alias="pass")  # decorative / passing text: exempt from the reading-time gate
    allow_over: list[str] = Field(default_factory=list)   # objects this overlay may intentionally cover (keepout)

    model_config = dict(populate_by_name=True)


class SfxCue(BaseModel):
    cue: str
    at: float | str = "shot_start"
    t_offset: float = 0.0
    gain_db: float = 0.0


class Shot(BaseModel):
    id: str
    type: str
    set: str
    lines: list[str]                          # anchored line ids (contiguous); [] only for END/BLACKOUT
    min_dur: float = 0.0
    tail: float = 0.0                         # extra hold after last line (absorbs chapter breath)
    transition_in: Literal["cut", "continuous", "fade_black", "dissolve"] = "cut"
    set_params: dict[str, Any] = Field(default_factory=dict)
    camera: Camera
    props: list[Prop] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    overlays: list[OverlayCue] = Field(default_factory=list)
    sfx: list[SfxCue] = Field(default_factory=list)
    anchors: list[str] = Field(default_factory=list)   # objects to project to 2D every frame
    keepout: Literal["auto", "none"] | list[str] = "auto"   # objects designed overlays must not cover; auto = all props
    strips: list[dict[str, Any]] = Field(default_factory=list)   # action strips [{at, dur}] (0.2 s frames, QA review)
    scale_tier: Optional[Literal["macro", "medium", "close", "micro"]] = None   # None: from the shot type
    allow_intersect: list[str | list[str]] = Field(default_factory=list)   # legal overlaps: "a" (all of a) or [a, b]
    post: dict[str, Any] = Field(default_factory=dict) # vignette, blur, blackout, exposure (EV) etc.
    # V2 5.1: render engine. auto = web for 2D-only types (TITLE_CARD, END_CARD, ARCHIVE_FRAME, MAP_PLATE, SOCIAL_CARD,
    # and DOC_ON_DESK / DATA_PROP shots without 3D props), Blender otherwise. `web` = {tpl, data} for render_web.
    engine: Literal["auto", "blender", "web"] = "auto"
    web: dict[str, Any] = Field(default_factory=dict)
    # V2 6.2: J/L-cut. The picture cut sits VISUAL_LEAD (0.2 s) before the first line by default; audio_lead moves it
    # later (> 0: the line's sound starts before its picture, J-cut) or earlier (< 0: picture first, L-cut feel).
    audio_lead: float = Field(0.0, ge=-1.5, le=1.5)

    @field_validator("type")
    @classmethod
    def _type(cls, v):
        if v not in SHOT_TYPES:
            raise ValueError(f"unknown shot type {v}")
        return v


WEB_TYPES = ("TITLE_CARD", "END_CARD", "ARCHIVE_FRAME", "MAP_PLATE", "SOCIAL_CARD")
WEB_IF_FLAT = ("DOC_ON_DESK", "DATA_PROP")          # pure 2D versions (no 3D props) of these go to the web engine


def shot_engine(sh) -> str:
    """blender | web for a shot (V2 5.1 routing)."""
    if sh.engine != "auto":
        return sh.engine
    has_3d = any(p.kind != "empty" for p in sh.props)
    if sh.type in WEB_TYPES and not has_3d:
        return "web"
    if sh.type in WEB_IF_FLAT and not has_3d and sh.web:
        return "web"
    return "blender"


def scale_tier(sh) -> str:
    """macro / medium / close / micro: explicit Shot.scale_tier, else derived from the shot type."""
    return sh.scale_tier or TIER_BY_TYPE.get(sh.type, "medium")


class Storyboard(BaseModel):
    shots: list[Shot]
    # BGM texture per chapter id (suspense|curious|chamber|clear|warm); overrides Chapter.music and the role default
    music: dict[str, Literal["suspense", "curious", "chamber", "clear", "warm"]] = Field(default_factory=dict)
