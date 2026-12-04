"""Writer provenance (V2 module 1.1.3): was the copy on disk written by the agy writer?

tools/agy_scriptwriter.py records, after every successful agy run, a fingerprint of each copy file it changed
in <ep>/.cache/writer_provenance.json. `kepu build` compares the files on disk with those records:

  signed    the copy is exactly what agy last wrote
  drift     agy wrote this file, but its copy has changed since (someone else edited the words)
  unsigned  no agy record at all (e.g. files written before WRITER_POLICY.md took effect)

The fingerprint covers COPY only, so legitimate controller edits do not count as drift: delivery and timing
fields (pause_after, breath_after, rate, pitch, hush_before), human gate status (Fact.status) and schema
migrations that keep the words (legacy Fact.kind -> basis/kind) leave it unchanged. Drift/unsigned files are
reported as warnings and recorded in the QA report; `--allow-manual-copy` acknowledges them.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

COPY_FILES = {"facts": "01_facts.yaml", "treatment": "01.5_treatment.md", "script": "02_script.yaml",
              "onscreen": "02b_onscreen.yaml", "sources": "SOURCES.jsonl"}
LINE_COPY = ("id", "text", "say", "asr", "fact_refs", "emphasis", "claim")
FACT_COPY = ("id", "claim", "source", "url", "basis", "kind", "note")
RECORD = Path(".cache") / "writer_provenance.json"


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def fingerprint(path: Path) -> str | None:
    """Hash of the copy in a copy file (None if the file does not exist or cannot be parsed)."""
    path = Path(path)
    if not path.exists():
        return None
    txt = path.read_text(encoding="utf-8")
    name = path.name
    try:
        if name == COPY_FILES["script"]:
            d = yaml.safe_load(txt) or {}
            return _h([[ch.get("id")] + [{k: l.get(k) for k in LINE_COPY} for l in ch.get("lines", []) or []]
                       for ch in d.get("chapters", []) or []])
        if name == COPY_FILES["facts"]:
            from .schemas import Facts
            facts = Facts(**(yaml.safe_load(txt) or {})).facts      # normalises legacy kind -> basis/kind
            return _h([{k: getattr(f, k) for k in FACT_COPY} for f in facts])
        if name == COPY_FILES["onscreen"]:
            return _h((yaml.safe_load(txt) or {}).get("items", {}))
    except Exception:
        return hashlib.sha256(txt.encode("utf-8")).hexdigest()
    return _h("\n".join(l.rstrip() for l in txt.strip().splitlines()))    # treatment: the whole text


def record(ep_dir: Path) -> dict:
    p = Path(ep_dir) / RECORD
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def check(ep_dir: Path) -> dict:
    """{file name: {status, writer?, time?}} for every copy file that exists."""
    ep_dir = Path(ep_dir)
    rec, out = record(ep_dir), {}
    for name in COPY_FILES.values():
        fp = fingerprint(ep_dir / name)
        if fp is None:
            continue
        r = rec.get(name)
        if not r:
            out[name] = dict(status="unsigned")
            continue
        signed_fp = r.get("copy_fingerprint")
        if signed_fp is None:          # record from before fingerprints: fall back to the exact file hash
            same = hashlib.sha256((ep_dir / name).read_bytes()).hexdigest() == r.get("sha256")
        else:
            same = signed_fp == fp
        out[name] = dict(status="signed" if same else "drift", writer=r.get("writer"), model=r.get("model"),
                         time=r.get("time"))
    return out


def problems(report: dict) -> list[str]:
    return [f"{n}: {r['status']}" for n, r in report.items() if r["status"] != "signed"]
