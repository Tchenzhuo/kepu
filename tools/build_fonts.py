"""Build the bundled font subsets in library/fonts/ (V2 module 1.3) from locally installed OFL-1.1 fonts.

  python tools/build_fonts.py [--sans-regular PATH] [--sans-bold PATH] [--serif-vf PATH] [--ofl PATH]

Sources (all SIL Open Font License 1.1): Noto Sans SC Regular / Bold (static OTF, Adobe/Google) and
Noto Serif SC variable font (instanced at wght 900 = Heavy; same design as Source Han Serif).
Character set: GB2312 (6763 hanzi + symbols) + printable ASCII + Latin-1 + the typographic symbols kepu uses
+ every character in the episodes' copy files, so overlays never fall back to another face.
Subsets are renamed (Kepu Sans SC / Kepu Serif SC): the upstream licence reserves the font name 'Source', and
a distinct family name also keeps them from clashing with the same fonts installed on the system.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "library" / "fonts"
WIN = Path("C:/Windows/Fonts")
EXTRA = "−–—·•…‘’“”「」『』《》〈〉【】、。，；：！？（）％℃°²³±×÷≈≠≤≥→←↑↓√∞‰§№★☆○●△▲□■◆"


def charset() -> str:
    cs = set(chr(c) for c in range(0x20, 0x7F)) | set(chr(c) for c in range(0xA0, 0x100)) | set(EXTRA)
    for hi in range(0xA1, 0xF8):
        for lo in range(0xA1, 0xFF):
            try:
                cs.add(bytes([hi, lo]).decode("gb2312"))
            except UnicodeDecodeError:
                pass
    for p in (ROOT / "episodes").glob("*/*.yaml"):
        cs |= set(p.read_text(encoding="utf-8"))
    cs |= set((ROOT / "kepu" / "overlays.py").read_text(encoding="utf-8"))
    return "".join(sorted(c for c in cs if c.isprintable() or c == " "))


def rename(font: TTFont, family: str, style: str):
    ps = f"{family.replace(' ', '')}-{style}"
    for rec in list(font["name"].names):
        if rec.nameID in (1, 3, 4, 6, 16, 17, 21, 22):
            font["name"].removeNames(nameID=rec.nameID)
    for nid, val in ((1, family), (2, style if style in ("Regular", "Bold") else "Regular"), (3, f"{ps};kepu-subset"),
                     (4, f"{family} {style}"), (6, ps), (16, family), (17, style)):
        font["name"].setName(val, nid, 3, 1, 0x409)
        font["name"].setName(val, nid, 1, 0, 0)
    if "CFF " in font:
        cff = font["CFF "].cff
        cff.fontNames = [ps]
        top = cff.topDictIndex[0]
        top.FullName, top.FamilyName = f"{family} {style}", family


def make(src: Path, dst: Path, family: str, style: str, chars: str, wght: int | None = None):
    font = TTFont(str(src))
    if wght is not None:
        font = instancer.instantiateVariableFont(font, {"wght": wght})
        font["OS/2"].usWeightClass = wght
    opts = subset.Options()
    opts.layout_features = ["*"]
    opts.name_IDs = ["*"]
    opts.name_languages = ["*"]
    opts.notdef_outline = True
    opts.drop_tables += ["VORG"] if wght is not None else []
    s = subset.Subsetter(opts)
    s.populate(text=chars)
    s.subset(font)
    rename(font, family, style)
    font.save(str(dst))
    return dst.stat().st_size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sans-regular", default=str(WIN / "Noto Sans SC (TrueType).otf"))
    ap.add_argument("--sans-bold", default=str(WIN / "Noto Sans SC Bold (TrueType).otf"))
    ap.add_argument("--serif-vf", default=str(WIN / "NotoSerifSC-VF.ttf"))
    ap.add_argument("--ofl", default="D:/license/spdx/OFL-1.1.txt")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    chars = charset()
    print(f"{len(chars)} characters")
    jobs = [(a.sans_regular, "KepuSansSC-Regular.otf", "Kepu Sans SC", "Regular", None),
            (a.sans_bold, "KepuSansSC-Bold.otf", "Kepu Sans SC", "Bold", None),
            (a.serif_vf, "KepuSerifSC-Heavy.ttf", "Kepu Serif SC", "Heavy", 900)]
    rows = []
    for src, name, fam, style, w in jobs:
        n = make(Path(src), OUT / name, fam, style, chars, w)
        up = TTFont(src, lazy=True)["name"]
        rows.append((name, Path(src).name, up.getDebugName(0), up.getDebugName(5), n))
        print(f"  {name}: {n / 1e6:.2f} MB  <- {Path(src).name}")
    shutil.copy2(a.ofl, OUT / "OFL.txt")
    lines = ["# Bundled fonts", "",
             "Subsets built by `tools/build_fonts.py` (GB2312 + ASCII/Latin-1 + kepu symbols + all characters in the",
             "episodes' copy). Licence: SIL Open Font License 1.1 (`OFL.txt`). Renamed to *Kepu Sans SC* / *Kepu Serif SC*",
             "because the upstream fonts reserve the name 'Source' and a subset is a modified version.", "",
             "| file | built from | upstream copyright | upstream version |", "|---|---|---|---|"]
    lines += [f"| {n} | {s} | {c} | {v} |" for n, s, c, v, _ in rows]
    (OUT / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
