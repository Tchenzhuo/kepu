"""Resolve symbolic times (anchored to narration) into seconds relative to a shot's start.

  1.5            seconds from shot start          -0.8      seconds before shot end
  shot_start     0                                 shot_end  shot duration
  line:l07       start of line l07                 line_end:l07   end of line l07
  word:l07:千分  start of the TTS word that covers the first character of "千分" in l07
  +0.6           (only for end times) start + 0.6

Word anchors are STRICT: a substring that is not in the line (or that no TTS word covers) raises TimeExprError.
(Before Phase 1 a missing word silently fell back to the line start.) Matching is by character offset in the
spoken text, so an anchor that spans two TTS words ("千分之三" -> "千分" + "之三") lands on the word that contains
its first character.
"""
from __future__ import annotations

QUOTES = "「」“”\"『』‘’"


class TimeExprError(ValueError):
    pass


def spoken(text: str) -> str:
    """The text as sent to TTS (quote marks removed); word anchors are matched against this."""
    return "".join(c for c in text if c not in QUOTES)


def word_spans(text: str, words: list[dict]) -> list[tuple[int, int] | None]:
    """Character span of every TTS word inside the spoken text (None if the engine normalised the word away)."""
    t, spans, pos = spoken(text), [], 0
    for wd in words:
        k = t.find(wd["w"], pos) if wd["w"] else -1
        if k < 0:
            spans.append(None)
            continue
        spans.append((k, k + len(wd["w"])))
        pos = k + len(wd["w"])
    return spans


def word_index(text: str, words: list[dict], sub: str, lid: str = "?") -> tuple[int, float]:
    """(index of the TTS word covering the first character of `sub`, fraction of that word before it).
    If the character falls in a gap (space) the next word is used with fraction 0."""
    t, s = spoken(text), spoken(sub)
    idx = t.find(s) if s else -1
    if idx < 0:
        raise TimeExprError(f"word anchor '{sub}' not found in line {lid}: {text}")
    for i, sp in enumerate(word_spans(text, words)):
        if sp and sp[1] > idx:
            return i, max(0.0, (idx - sp[0]) / (sp[1] - sp[0]))
    raise TimeExprError(f"word anchor '{sub}' in line {lid}: no TTS word covers it ({[w['w'] for w in words]})")


def parse(expr) -> tuple[str, str | None, str | None]:
    """Static form of a time expression: (kind, line_id, substring). kind in num|shot|rel|line|line_end|word."""
    if isinstance(expr, (int, float)):
        return "num", None, None
    e = str(expr).strip()
    if e in ("shot_start", "shot_end"):
        return "shot", None, None
    if e.startswith("+"):
        float(e[1:])
        return "rel", None, None
    if e.startswith("line:"):
        return "line", e[5:], None
    if e.startswith("line_end:"):
        return "line_end", e[9:], None
    if e.startswith("word:"):
        parts = e.split(":", 2)
        if len(parts) != 3 or not parts[2]:
            raise TimeExprError(f"bad word anchor {expr!r} (expected word:<line>:<substring>)")
        return "word", parts[1], parts[2]
    try:
        float(e)
        return "num", None, None
    except ValueError:
        raise TimeExprError(f"bad time expression {expr!r}") from None


def resolve(expr, shot: dict, tl: dict, start: float | None = None) -> float:
    a, b = shot["t0"], shot["t1"]
    dur = (shot["f1"] - shot["f0"]) / tl.get("fps", 30) if "f0" in shot and "f1" in shot else b - a   # exact in frames
    kind, lid, sub = parse(expr)
    if kind == "num":
        v = float(expr)
        return dur + v if v < 0 else v
    if kind == "shot":
        return 0.0 if str(expr).strip() == "shot_start" else dur
    if kind == "rel":
        if start is None:
            raise TimeExprError(f"relative time {expr} needs a start")
        return start + float(str(expr).strip()[1:])
    lines = {l["id"]: l for l in tl["lines"]}
    if lid not in lines:
        raise TimeExprError(f"time expression {expr!r}: unknown line {lid}")
    exact = "f0" in shot and all("f0" in l for l in tl["lines"])
    fps = tl.get("fps", 30)
    # exact mode: integer frame differences (+ in-line word offsets) -> identical floats when a shot only shifts
    rel0 = (lambda i: (lines[i]["f0"] - shot["f0"]) / fps) if exact else (lambda i: lines[i]["t0"] - a)
    rel1 = (lambda i: (lines[i]["f1"] - shot["f0"]) / fps) if exact else (lambda i: lines[i]["t1"] - a)
    if kind == "line":
        return rel0(lid)
    if kind == "line_end":
        return rel1(lid)
    ln = lines[lid]
    words = tl["words"][lid]
    i, frac = word_index(ln.get("say") or ln["text"], words, sub, lid)
    wd = words[i]
    if exact and "off0" in wd:   # anchor starting inside a word: interpolate by character position
        return rel0(lid) + wd["off0"] + (frac * (wd["off1"] - wd["off0"]) if frac else 0.0)
    return wd["t0"] - a + (frac * (wd["t1"] - wd["t0"]) if frac else 0.0)


def resolve_actions(actions: list[dict], shot: dict, tl: dict) -> list[dict]:
    out = []
    for act in actions:
        d = dict(act)
        d["t0"] = resolve(act.get("t0", 0.0), shot, tl)
        d["t1"] = resolve(act.get("t1", 1.0), shot, tl, start=d["t0"])
        out.append(d)
    return out


def resolve_camera(cam: dict, shot: dict, tl: dict) -> dict:
    c = dict(cam)
    if c.get("move"):
        m0 = resolve(c["move"][0], shot, tl)
        m1 = resolve(c["move"][1], shot, tl, start=m0)
        c["move"] = [m0, m1]
    return c
