"""Incremental rebuild demo: change ONE script line, rebuild, report what was regenerated; then restore the file
byte-for-byte and rebuild.

  python tools/incremental_demo.py episodes/ice-slippery l17 --set pause_after=group [--quality final] [--soft-gates]

--set changes a timing field of the line (pause_after) instead of its words: under WRITER_POLICY.md the narration
text belongs to the agy writer, so the demo never rewrites copy. (The old text-edit form, `<line> "<new text>"`,
is still accepted for episodes where the writer policy does not apply.)
Writes qa/incremental_demo.json with the cache ledger of both rebuilds.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

args = sys.argv[1:]
ep, lid = Path(args[0]), args[1]
opt = lambda k, d=None: args[args.index(k) + 1] if k in args else d
quality, until = opt("--quality", "preview"), opt("--until", "qa")
soft = "--soft-gates" in args
field = opt("--set")
sp = ep / "02_script.yaml"
orig = sp.read_text(encoding="utf-8")
line = next(l for ch in yaml.safe_load(orig)["chapters"] for l in ch["lines"] if l["id"] == lid)

if field:
    key, val = field.split("=", 1)
    if key not in ("pause_after",):
        raise SystemExit("--set only changes timing fields (pause_after); words belong to the writer")
    m = re.search(r"(-\s*\{id:\s*" + re.escape(lid) + r"\b[^}\n]*)\}", orig)
    if not m:
        raise SystemExit(f"cannot find the flow mapping of {lid}")
    entry = m.group(1)
    if f"{key}:" in entry:
        new_entry = re.sub(key + r":\s*\w+", f"{key}: {val}", entry)
    else:
        new_entry = entry + f", {key}: {val}"
    edited_text = orig.replace(entry + "}", new_entry + "}", 1)
    change = dict(line=lid, field=key, old=line.get(key, "line"), new=val)
else:
    new_text = args[2]
    edited_text = orig.replace(line["text"], new_text, 1)
    change = dict(line=lid, field="text", old=line["text"], new=new_text)
assert edited_text != orig


def build(tag):
    t = time.time()
    cmd = [sys.executable, "-m", "kepu", "build", str(ep), "--quality", quality, "--allow-draft", "--until", until]
    r = subprocess.run(cmd + (["--soft-gates"] if soft else []), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit(f"build failed ({tag})")
    led = json.loads((ep / "qa" / "last_build_ledger.json").read_text(encoding="utf-8"))
    tl = json.loads((ep / "04_timeline.json").read_text(encoding="utf-8"))
    return dict(tag=tag, wall_s=round(time.time() - t, 1), summary=led["summary"], duration=tl["duration"],
                shots=[(s["id"], s["t0"], s["frames"]) for s in tl["shots"]])


try:
    sp.write_text(edited_text, encoding="utf-8")
    edited = build(f"edit {change}")
finally:
    sp.write_text(orig, encoding="utf-8")
assert sp.read_text(encoding="utf-8") == orig
reverted = build("revert")
out = dict(change=change, quality=quality, until=until, soft_gates=soft, edited=edited, reverted=reverted)
(ep / "qa" / "incremental_demo.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
for b in (edited, reverted):
    print(b["tag"], f"{b['wall_s']}s")
    for stage, s in b["summary"].items():
        print(f"   {stage:24s} hit={s['hit']:3d} miss={s['miss']:3d} {s['rebuilt'] if s['miss'] else ''}")
