"""One-time cache migration after STYLE_3D_KEYS was introduced.

Before: the whole style preset (incl. compose-only `post`/`targets`) was part of every Blender job and its key.
kit.py never reads those keys, so frames rendered under the old key are identical to what the new key would
produce. This script recomputes each shot's OLD key (full style as given by --old-grain) and NEW key, and
renames finished old-key directories to the new key. Nothing is re-rendered and no frame is modified.

python tools/migrate_style_keys.py episodes/ice-slippery final 0.018
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kepu.cache import Ledger  # noqa: E402
from kepu.episode import Episode  # noqa: E402
from kepu.overlays import OverlayRenderer  # noqa: E402
from kepu.render3d import load_style, resolve_cameras, shot_job  # noqa: E402

ep = Episode(Path(sys.argv[1]))
quality, old_grain = sys.argv[2], float(sys.argv[3])
tl = json.loads((ep.root / "04_timeline.json").read_text(encoding="utf-8"))
style = load_style(ep.brief.style_preset)
old_style = json.loads(json.dumps(style))
old_style["post"]["grain"] = old_grain
ov = OverlayRenderer(ep.root / ".cache" / "overlays", Ledger())
root = ep.root / "07_render" / quality
spans = {s["id"]: s for s in tl["shots"]}
try:
    for sh, cam in zip(ep.storyboard.shots, resolve_cameras(ep.storyboard.shots)):
        _, new = shot_job(sh, cam, spans[sh.id], tl, style, quality, ov)
        _, old = shot_job(sh, cam, spans[sh.id], tl, style, quality, ov, style_override=old_style)
        src, dst = root / f"{sh.id}_{old}", root / f"{sh.id}_{new}"
        if dst.exists() and (dst / "DONE").exists():
            print(f"{sh.id}: new key already present")
        elif (src / "DONE").exists():
            if dst.exists():
                import shutil
                shutil.rmtree(dst)
            src.rename(dst)
            jp = dst / "job.json"
            job = json.loads(jp.read_text(encoding="utf-8"))
            job["style"] = {k: style[k] for k in ("exposure", "world", "key_color", "rim_color", "curtain") if k in style}
            job["out_dir"] = str(dst)
            jp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{sh.id}: migrated {old} -> {new}")
        else:
            print(f"{sh.id}: no finished old-key render ({old}); will render")
finally:
    ov.close()
