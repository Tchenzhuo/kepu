"""Move on-screen copy out of 05_storyboard.yaml into the writer-owned 02b_onscreen.yaml, verbatim.

  python tools/migrate_onscreen_copy.py episodes/<slug> [--dry-run]

WRITER_POLICY.md counts overlay text (readouts, key cards, labels, stamps, end card) as copy, so it must be
editable by the agy writer without touching storyboard code. This tool only MOVES text: every copy field of
every overlay (kepu.schemas.COPY_FIELDS) is copied unchanged into 02b_onscreen.yaml under the key
`<shot>.<tpl>` (`#2`, `#3` ... for repeats in one shot) and replaced by `copy: <key>` in the storyboard.
Layout fields (x, y, w, size ...) stay. Each shot's `overlays:` block is rewritten as one flow mapping per
overlay; trailing comments on single-line overlays are kept. A backup of the storyboard is written first.
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from kepu.schemas import COPY_FIELDS  # noqa: E402


def flow(o) -> str:
    return yaml.safe_dump(o, default_flow_style=True, allow_unicode=True, width=10 ** 6, sort_keys=False).strip()


def migrate(ep: Path, dry: bool = False) -> dict:
    sbp, osp = ep / "05_storyboard.yaml", ep / "02b_onscreen.yaml"
    raw = sbp.read_text(encoding="utf-8")
    sb = yaml.safe_load(raw)
    items = (yaml.safe_load(osp.read_text(encoding="utf-8")) or {}).get("items", {}) if osp.exists() else {}
    lines = raw.splitlines()
    out, i, moved = [], 0, 0
    shots = {s["id"]: s for s in sb["shots"]}
    cur = None
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"\s*-\s*id:\s*(\S+)", ln)
        if m and m.group(1) in shots:
            cur = m.group(1)
        m = re.match(r"^(\s*)overlays:\s*$", ln)
        if not (m and cur):
            out.append(ln)
            i += 1
            continue
        ind = m.group(1)
        out.append(ln)
        i += 1
        # collect the block (deeper-indented lines) and the trailing comments of single-line items
        block, comments = [], []
        while i < len(lines) and (lines[i].strip() == "" or len(lines[i]) - len(lines[i].lstrip()) > len(ind)):
            block.append(lines[i])
            if lines[i].lstrip().startswith("- "):
                c = re.search(r"\}\s*(#.*)$", lines[i])
                comments.append(c.group(1) if c else "")
            i += 1
        seen = {}
        for k, oc in enumerate(shots[cur].get("overlays", []) or []):
            data = dict(oc.get("data") or {})
            copy = {f: data.pop(f) for f in list(data) if f in COPY_FIELDS}
            new = {kk: vv for kk, vv in oc.items() if kk != "data"}
            if copy and "copy" not in oc:
                n = seen.get(oc["tpl"], 0) + 1
                seen[oc["tpl"]] = n
                key = f"{cur}.{oc['tpl']}" + (f"#{n}" if n > 1 else "")
                if key in items and items[key] != copy:
                    raise SystemExit(f"{key} already in 02b_onscreen.yaml with different text")
                items[key] = copy
                new = {"tpl": new.pop("tpl"), "copy": key, **new}
                moved += 1
            if data:
                new["data"] = data
            com = comments[k] if k < len(comments) else ""
            out.append(f"{ind}  - {flow(new)}" + (f"   {com}" if com else ""))
    head = ("# On-screen copy (overlay text). Writer-owned (WRITER_POLICY.md): written and revised by the agy writer only.\n"
            "# Keys are referenced from 05_storyboard.yaml with `copy: <key>`; layout (x, y, w, size) stays in the storyboard.\n")
    body = yaml.safe_dump(dict(items=items), allow_unicode=True, sort_keys=False, width=10 ** 6)
    if not dry:
        shutil.copy2(sbp, ep / ".cache" / "05_storyboard.before_onscreen_migration.yaml")
        sbp.write_text("\n".join(out) + "\n", encoding="utf-8")
        osp.write_text(head + body, encoding="utf-8")
    return dict(moved=moved, items=len(items))


if __name__ == "__main__":
    ep = Path(sys.argv[1])
    print(migrate(ep, "--dry-run" in sys.argv))
