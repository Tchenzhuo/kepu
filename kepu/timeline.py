"""Audio-driven timeline: line durations (from TTS) + pause rules -> absolute line times -> shot spans.

All arithmetic is done in INTEGER FRAMES. Each line occupies ceil(dur * fps) frames and every pause is a whole
number of frames, so editing one line shifts everything after it by a whole number of frames. Times relative
to a shot's start (actions, camera moves, overlays) are therefore unchanged for every other shot, and so are
their render cache keys: only the shot(s) containing the edited line re-render.
"""
from __future__ import annotations

import math

from .schemas import Script, Storyboard

PAUSE = {"line": 0.14, "group": 0.45}
LEAD_IN = 0.35        # silence before the first word
VISUAL_LEAD = 0.20    # default cut: a shot starts this long before its first line (picture leads sound);
                      # Shot.audio_lead moves the cut per shot (J/L-cut, V2 6.2)


def build_timeline(script: Script, sb: Storyboard, tts: dict[str, dict], fps: int) -> dict:
    F = lambda sec: int(round(sec * fps))            # seconds -> frames (constants / pauses)
    S = lambda fr: round(fr / fps, 6)                # frames -> seconds
    lines = script.all_lines()
    order = [l.id for l in lines]
    chap_of = {l.id: ch for ch in script.chapters for l in ch.lines}
    last_of_chapter = {ch.lines[-1].id for ch in script.chapters}
    extra_after: dict[str, int] = {}

    def place():
        f, out = F(LEAD_IN), {}
        for ln in lines:
            f += F(ln.hush_before)              # deliberate silence before the line (music dips, V2 6.2)
            d = math.ceil(tts[ln.id]["dur"] * fps - 1e-6)
            out[ln.id] = (f, f + d)
            gap = F(chap_of[ln.id].breath_after) if ln.id in last_of_chapter else F(PAUSE[ln.pause_after])
            f += d + gap + extra_after.get(ln.id, 0)
        return out

    lt = place()
    for _ in range(6):   # enforce shot min_dur by inserting whole frames after the shot's last line
        changed = False
        for sh, (a, b) in zip(sb.shots, _shot_spans(sb, lt, F)):
            if sh.lines and sh.min_dur and (b - a) < F(sh.min_dur):
                extra_after[sh.lines[-1]] = extra_after.get(sh.lines[-1], 0) + F(sh.min_dur) - (b - a)
                changed = True
        if not changed:
            break
        lt = place()
    spans = _shot_spans(sb, lt, F)
    shots = [dict(id=sh.id, t0=S(a), t1=S(b), f0=a, f1=b, frames=b - a, lines=sh.lines) for sh, (a, b) in zip(sb.shots, spans)]
    # words keep their in-line offsets (off0/off1) so relative times can be computed exactly from frame ints
    words = {lid: [dict(w=w["w"], t0=round(S(lt[lid][0]) + w["t0"], 4), t1=round(S(lt[lid][0]) + w["t1"], 4),
                        off0=w["t0"], off1=w["t1"]) for w in tts[lid]["words"]] for lid in order}
    chapters = []
    for ch in script.chapters:
        a, b = lt[ch.lines[0].id][0], lt[ch.lines[-1].id][1]
        chapters.append(dict(id=ch.id, role=ch.role, t0=S(a), t1=S(b), breath=[S(b), S(b + F(ch.breath_after))]))
    hush = [[S(lt[l.id][0] - F(l.hush_before)), S(lt[l.id][0])] for l in lines if F(l.hush_before) > 0]
    return dict(fps=fps, duration=S(spans[-1][1]), hush=hush,
                lines=[dict(id=l.id, text=l.text, t0=S(lt[l.id][0]), t1=S(lt[l.id][1]), f0=lt[l.id][0], f1=lt[l.id][1],
                            wav=tts[l.id]["wav"],
                            key=tts[l.id]["key"]) for l in lines],
                words=words, chapters=chapters, shots=shots)


def _shot_spans(sb: Storyboard, lt: dict, F) -> list[tuple[int, int]]:
    starts = []
    for i, sh in enumerate(sb.shots):
        if i == 0:
            starts.append(0)
        elif sh.lines:
            starts.append(max(0, lt[sh.lines[0]][0] - F(VISUAL_LEAD) + F(sh.audio_lead)))
        else:
            prev = sb.shots[i - 1]
            starts.append(lt[prev.lines[-1]][1] + F(prev.tail) if prev.lines else starts[-1] + F(prev.min_dur))
    spans = []
    for i, sh in enumerate(sb.shots):
        a = starts[i]
        if i + 1 < len(sb.shots):
            b = starts[i + 1]
        else:
            b = (lt[sh.lines[-1]][1] + F(sh.tail)) if sh.lines else a + F(max(sh.min_dur, 2.0))
        if not sh.lines:
            b = max(b, a + F(sh.min_dur))
        spans.append((a, b))
    for i in range(1, len(spans)):   # contiguous & monotonic
        spans[i] = (spans[i - 1][1], max(spans[i][1], spans[i - 1][1] + F(0.5)))
    return spans
