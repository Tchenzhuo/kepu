"""Content-hash cache. Every artefact is stored under a key derived from all of its inputs,
so a change anywhere only invalidates what depends on it. A small ledger records hit/miss per
build so incremental rebuilds can be reported."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parent


def stable_json(obj: Any) -> str:
    if hasattr(obj, "model_dump"):
        obj = obj.model_dump()
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def h(*parts: Any, n: int = 16) -> str:
    m = hashlib.sha256()
    for p in parts:
        m.update(stable_json(p).encode("utf-8") if not isinstance(p, (bytes, str)) else
                 (p if isinstance(p, bytes) else p.encode("utf-8")))
        m.update(b"\x00")
    return m.hexdigest()[:n]


def file_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def code_version(*rel: str) -> str:
    """Hash of pipeline source files so a code change invalidates their outputs."""
    return h(*[file_hash(CODE_DIR / r) for r in rel])


class Ledger:
    def __init__(self):
        self.events: list[dict] = []

    def log(self, stage: str, key: str, hit: bool, item: str, secs: float = 0.0):
        self.events.append(dict(stage=stage, item=item, key=key, hit=hit, secs=round(secs, 2)))
        tag = "HIT " if hit else "MISS"
        print(f"  [{stage}] {tag} {item} ({key}){'' if hit else f' {secs:.1f}s'}", flush=True)

    def summary(self) -> dict:
        out: dict[str, dict] = {}
        for e in self.events:
            s = out.setdefault(e["stage"], {"hit": 0, "miss": 0, "rebuilt": []})
            s["hit" if e["hit"] else "miss"] += 1
            if not e["hit"]:
                s["rebuilt"].append(e["item"])
        return out


class Timer:
    def __enter__(self):
        self.t = time.time()
        return self

    def __exit__(self, *a):
        self.secs = time.time() - self.t
