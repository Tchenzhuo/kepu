"""Where external tools and fonts are (V2 module 1.3): no machine-specific absolute paths in the code.

Lookup order for each tool:   environment variable  >  kepu.local.yaml (repo root, git-ignored)  >  PATH  >
                              the usual install locations for the platform.
    Blender   KEPU_BLENDER    key `blender`
    agy       KEPU_AGY        key `agy`
Fonts: the bundled OFL subsets in library/fonts/ first (tools/build_fonts.py), then system fonts.
"""
from __future__ import annotations

import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONTS_DIR = ROOT / "library" / "fonts"
LOCAL_CFG = ROOT / "kepu.local.yaml"


class ToolNotFound(RuntimeError):
    pass


@lru_cache(maxsize=1)
def local_config() -> dict:
    if not LOCAL_CFG.exists():
        return {}
    import yaml
    return yaml.safe_load(LOCAL_CFG.read_text(encoding="utf-8")) or {}


def _find(env: str, key: str, names: list[str], candidates: list[Path]) -> Path | None:
    for v in (os.environ.get(env), local_config().get(key)):
        if v:
            return Path(v)
    for n in names:
        hit = shutil.which(n)
        if hit:
            return Path(hit)
    for c in candidates:
        if c.exists():
            return c
    return None


def _globbed(patterns: list[str]) -> list[Path]:
    import glob
    return [Path(p) for pat in patterns for p in sorted(glob.glob(pat), reverse=True)]   # newest version first


def blender() -> str:
    pf = os.environ.get("ProgramFiles", "C:/Program Files")
    cands = _globbed([f"{pf}/Blender Foundation/Blender */blender.exe"]) + [
        Path("/Applications/Blender.app/Contents/MacOS/Blender"), Path("/usr/bin/blender"), Path("/snap/bin/blender"),
        Path("/usr/local/bin/blender")]
    p = _find("KEPU_BLENDER", "blender", ["blender"], cands)
    if p is None:
        raise ToolNotFound("Blender not found: set KEPU_BLENDER, add `blender: <path>` to kepu.local.yaml, "
                           "or put blender on PATH")
    return str(p)


def agy() -> Path:
    home = Path.home()
    cands = [Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")) / "agy" / "bin" / "agy.exe",
             home / ".local" / "bin" / "agy", Path("/usr/local/bin/agy"), Path("/opt/homebrew/bin/agy")]
    return _find("KEPU_AGY", "agy", ["agy"], cands) or Path("agy")


# ----------------------------------------------------------------------------- fonts
BUNDLED = {   # role -> (bundled file, CSS family, CSS weight)
    "sans": ("KepuSansSC-Regular.otf", "Kepu Sans SC", 400),
    "sans_bold": ("KepuSansSC-Bold.otf", "Kepu Sans SC", 700),
    "serif_heavy": ("KepuSerifSC-Heavy.ttf", "Kepu Serif SC", 900),
}
SYSTEM_FALLBACK = {   # role -> system font files to try when the bundled subset is missing
    "sans": ["Noto Sans SC (TrueType).otf", "NotoSansSC-Regular.otf", "msyh.ttc", "PingFang.ttc", "NotoSansCJK-Regular.ttc"],
    "sans_bold": ["Noto Sans SC Bold (TrueType).otf", "NotoSansSC-Bold.otf", "msyhbd.ttc", "PingFang.ttc", "NotoSansCJK-Bold.ttc"],
    "serif_heavy": ["NotoSerifSC-VF.ttf", "Source Han Serif SC Heavy (TrueType).ttf", "NotoSerifCJK-Black.ttc", "simsun.ttc"],
}
CSS_FALLBACK = {"sans": "'Noto Sans SC','Microsoft YaHei','PingFang SC',sans-serif",
                "sans_bold": "'Noto Sans SC','Microsoft YaHei','PingFang SC',sans-serif",
                "serif_heavy": "'Source Han Serif SC','Noto Serif SC','Songti SC',serif"}


def _system_font_dirs() -> list[Path]:
    if sys.platform.startswith("win"):
        return [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"]
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library" / "Fonts"]
    return [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts"]


@lru_cache(maxsize=None)
def font_file(role: str = "sans") -> Path:
    f = FONTS_DIR / BUNDLED[role][0]
    if f.exists():
        return f
    for d in _system_font_dirs():
        for name in SYSTEM_FALLBACK[role]:
            hits = [d / name] if (d / name).exists() else (list(d.rglob(name)) if d.exists() and not sys.platform.startswith("win") else [])
            if hits:
                return hits[0]
    raise FileNotFoundError(f"no font for role {role}: run tools/build_fonts.py or install Noto Sans/Serif SC")


def pil_font(size: int, role: str = "sans"):
    from PIL import ImageFont
    return ImageFont.truetype(str(font_file(role)), size)
