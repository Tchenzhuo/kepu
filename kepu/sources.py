"""Episode rights ledger (V2 6.1): SOURCES.jsonl, one JSON object per line

    {"id": "src-weber2018", "type": "literature", "title": "...", "author": "...", "year": 2018,
     "url": "https://...", "license": "CC-BY-4.0", "credit_line": "..."}

type: literature | voice | music | sfx | visual | font | data. The file is written by the agy writer (credit lines
are on-screen copy, WRITER_POLICY.md); the pipeline only reads it:
  * the end card's `credits` line is assembled at build time from the non-literature entries, keeping only the
    music libraries the score actually uses (from the arrangement, the same list audio_report.json records),
    so the end card can never show stale or hard-coded credits;
  * QA checks that every sample library in audio_report.json is credited and that a document page shown on screen
    names a ledger entry (`source_id`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel

SOURCES_FILE = "SOURCES.jsonl"
CREDIT_TYPES = ("voice", "music", "sfx", "visual", "font", "data")      # end-card credit order


class Source(BaseModel):
    id: str
    type: Literal["literature", "voice", "music", "sfx", "visual", "font", "data"]
    title: str
    author: str = ""
    year: Optional[int] = None
    url: str = ""
    license: str
    credit_line: str


def load(ep_root: Path) -> list[Source] | None:
    """None when the episode has no ledger (V1 episodes keep their hand-written end-card credits)."""
    f = Path(ep_root) / SOURCES_FILE
    if not f.exists():
        return None
    out = []
    for k, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(Source(**json.loads(line)))
            except Exception as e:
                raise ValueError(f"{SOURCES_FILE}:{k}: {e}") from None
    return out


def _norm(u: str) -> str:
    return u.lower().rstrip("/").replace("http://", "https://").removesuffix(".git")


def music_used(tl: dict, textures: dict) -> list[dict]:
    """Sample libraries the arrangement will play ({instrument, source, license, url}), without rendering audio."""
    from .music.arrange import arrange
    import yaml
    from .music.sampler import INSTRUMENTS_YAML
    insts = (yaml.safe_load(INSTRUMENTS_YAML.read_text(encoding="utf-8")) or {}).get("instruments", {})
    used = sorted({e["inst"] for e in arrange(tl, textures, tl["duration"])})
    return [dict(instrument=i, source=insts[i].get("source", ""), license=insts[i].get("license", ""),
                 url=insts[i].get("url", "")) for i in used if i in insts]


def endcard_credits(sources: list[Source], music: list[dict]) -> str:
    """One credit line: voice / music (only libraries in use) / sfx / visual / font / data entries, in that order."""
    urls = {_norm(m["url"]) for m in music if m.get("url")}
    names = {m["source"] for m in music}
    parts = []
    for t in CREDIT_TYPES:
        for s in sources:
            if s.type != t:
                continue
            if t == "music" and _norm(s.url) not in urls and s.title not in names:
                continue                                   # a library the score no longer uses
            if s.credit_line not in parts:
                parts.append(s.credit_line)
    return " · ".join(parts)


def check(sources: list[Source] | None, audio_report: dict | None, doc_source_ids: list[str]) -> list[str]:
    """Problems (empty = ok): uncredited sample libraries, document pages without a ledger entry."""
    if sources is None:
        return [f"{SOURCES_FILE} missing"]
    probs = []
    ids = {s.id for s in sources}
    credited = {_norm(s.url) for s in sources if s.type == "music"} | {s.title for s in sources if s.type == "music"}
    for m in (audio_report or {}).get("music", {}).get("instruments", []):
        if m.get("license") in (None, "", "n/a"):
            continue                                       # synthesized in code (Karplus-Strong pluck)
        if _norm(m.get("url", "")) not in credited and m.get("source") not in credited:
            probs.append(f"music library not credited: {m.get('source')} ({m.get('instrument')})")
    for sid in doc_source_ids:
        if sid not in ids:
            probs.append(f"document page source '{sid}' not in {SOURCES_FILE}")
    return probs
