"""Event-table arranger: chapter textures -> (t, inst, pitch, dur, vel, pan, gain) -> stereo music bus.

Textures (Chapter.music, or by role): suspense (low pizzicato pulse + dark string pad), curious (plucked arpeggio,
harp on chord changes, soft cello), chamber (string trio chords + harp roll), clear (glockenspiel sparkle, high
violins, harp in the upper register), warm (soft upright-piano chords over violas and cellos, ends on the tonic).
Rules: pad notes never below MIDI 48 (small speakers); the bass line is doubled an octave up very softly so its
2nd/3rd harmonics carry it on phones; after rendering, energy 20-120 Hz must sit >= 3 dB below 120 Hz-16 kHz
(a low shelf is applied automatically if not); a gentle room (predelay 15 ms, mix 0.2) glues the bus.
Phrasing (V2 6.2): each chapter ends on its texture's resolution chord, which fills to the chapter end and rings
on into the breath (no mechanical cut of a looping progression); rhythmic layers stop a beat before the end. The
`turn` chapter (the reversal) and every line after a hush (Line.hush_before) get an accent on their downbeat.
Rendering is cached per chapter (dry events, before the room), so editing one chapter or one SFX never re-renders
the instruments of the others.
Deterministic for a given timeline + seed.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

from .pluck import pluck
from .room import room
from .sampler import SR, Sampler, SampleError, midi_to_hz

BPM = 84.0
BEAT = 60.0 / BPM
BAR = 4 * BEAT
PAD_MIN_MIDI = 48
PLUCK_GAIN_DB = -9.0          # modelled pluck (peak-normalised) vs level-matched samples
ROLE_TEXTURE = {"hook": "suspense", "body": "curious", "turn": "clear", "ending": "warm"}

# A-minor / C-major palette (root for the bass, voicing for pads). Each chord lasts CHORD_BARS bars.
CHORDS = {
    "Am9": dict(root=33, pad=[52, 57, 59, 64]),      # A1 | E3 A3 B3 E4
    "Fmaj7": dict(root=29, pad=[53, 57, 60, 64]),    # F1 | F3 A3 C4 E4
    "C": dict(root=36, pad=[52, 55, 60, 64]),        # C2 | E3 G3 C4 E4
    "G": dict(root=31, pad=[50, 55, 59, 62]),        # G1 | D3 G3 B3 D4
    "Dm7": dict(root=38, pad=[53, 57, 60, 62]),      # D2 | F3 A3 C4 D4
}
PROGRESSIONS = {
    "suspense": ["Am9", "Fmaj7"],
    "curious": ["C", "G", "Am9", "Fmaj7"],
    "chamber": ["Am9", "Dm7", "Fmaj7", "G"],
    "clear": ["Am9", "Fmaj7"],
    "warm": ["Fmaj7", "G", "C"],
}
CHORD_BARS = {"suspense": 2, "curious": 1, "chamber": 1, "clear": 2, "warm": 1}
TEXTURE_GAIN_DB = {"suspense": -1.0, "curious": 3.0, "chamber": 0.0, "clear": 7.0, "warm": -3.5}   # chapters within ~4 dB
CADENCE = {"suspense": "Am9", "curious": "C", "chamber": "Am9", "clear": "Am9", "warm": "C"}   # phrase-ending chord
RING_S = 1.2                    # the final chord of a chapter rings this long past the chapter end


def ev(t, inst, pitch, dur, vel=0.5, pan=0.0, gain=0.0) -> dict:
    return dict(t=round(float(t), 4), inst=inst, pitch=float(pitch), dur=round(float(dur), 4), vel=float(vel),
                pan=float(pan), gain=float(gain))


def texture_events(texture: str, a: float, b: float, rng: np.random.Generator, last_chord: str | None) -> list[dict]:
    """Events for one chapter span [a, b)."""
    prog, nb = PROGRESSIONS[texture], CHORD_BARS[texture]
    out, t, k = [], a, 0
    while t < b - 0.25:
        name = prog[k % len(prog)]
        final = t + nb * BAR >= b - 0.25 - BAR * 0.5                  # last chord of the chapter: a phrase ending
        if final:
            name = CADENCE[texture]
        c = CHORDS[name]
        rhythm_span = (b - t - BEAT) if final else min(nb * BAR, b - t)   # pulses/arpeggios stop a beat early
        span = (b - t + RING_S) if final else min(nb * BAR, b - t)       # sustained voices ring into the breath
        pad = [p for p in c["pad"] if p >= PAD_MIN_MIDI]
        if texture == "suspense":
            for p in pad[:2]:
                out.append(ev(t, "cello_sus", p, span, 0.42, -0.3))
            out.append(ev(t, "viola_sus", pad[-1], span, 0.30, 0.3))
            for q in range(int(max(0.0, rhythm_span) / BEAT)):   # heartbeat pulse on the root (+ soft octave = harmonics)
                tq = t + q * BEAT
                accent = 0.5 if q % 4 == 0 else 0.36
                out.append(ev(tq, "bass_pizz", c["root"] + 12, 0.45, accent, 0.0))
                out.append(ev(tq, "bass_pizz", c["root"] + 24, 0.40, accent * 0.35, 0.1, -4))
        elif texture == "curious":
            out.append(ev(t, "cello_sus", pad[0], span, 0.30, -0.25))
            arp = [pad[0] + 12, pad[1] + 12, pad[2] + 12, pad[3], pad[2] + 12, pad[1] + 12]
            for q in range(int(max(0.0, rhythm_span) / (BEAT / 2))):   # 8th-note plucked arpeggio with breathing rests
                if rng.random() < 0.18:
                    continue
                p = arp[q % len(arp)]
                while p < 60:
                    p += 12
                while p > 79:
                    p -= 12
                out.append(ev(t + q * BEAT / 2 + rng.normal(0, 0.006), "pluck", p, BEAT * 0.45,
                              0.42 + 0.12 * (q % 4 == 0), float(rng.uniform(-0.35, 0.35))))
            for j, p in enumerate(sorted(pad)[1:]):             # harp: rolled chord on the change
                out.append(ev(t + j * 0.05, "harp", p + 12, 1.6, 0.40, 0.25))
        elif texture == "chamber":
            vo = sorted(pad)
            out.append(ev(t, "cello_sus", vo[0], span, 0.40, -0.35))
            out.append(ev(t, "viola_sus", vo[1] + (12 if vo[1] < 55 else 0), span, 0.36, 0.0))
            out.append(ev(t, "violin_sus", vo[-1] + 12, span, 0.32, 0.35))
            for j, p in enumerate(vo):
                out.append(ev(t + j * 0.07, "harp", p + 12, 1.8, 0.34, -0.2))
        elif texture == "clear":
            out.append(ev(t, "violin_sus", pad[-1] + 12, span, 0.26, 0.3))
            out.append(ev(t, "viola_sus", pad[1] + 12, span, 0.24, -0.3))
            for q in range(int(max(0.0, rhythm_span) / BEAT)):
                if rng.random() < 0.55:
                    p = (pad[q % len(pad)] + 24)
                    while p > 96:
                        p -= 12
                    while p < 79:
                        p += 12
                    out.append(ev(t + q * BEAT + BEAT / 2, "glock", p, 0.8, 0.30, float(rng.uniform(-0.5, 0.5))))
                if q % 2 == 0:
                    out.append(ev(t + q * BEAT, "harp", pad[(q // 2) % len(pad)] + 24, 1.5, 0.28, 0.2))
        elif texture == "warm":
            for j, p in enumerate(sorted(pad)):
                out.append(ev(t + j * 0.03, "piano", p + (12 if p < 55 else 0), min(span, nb * BAR) * 0.95 if not final else span, 0.42, -0.1 + 0.07 * j))
            out.append(ev(t, "cello_sus", pad[0], span, 0.30, -0.3))
            out.append(ev(t, "viola_sus", pad[2], span, 0.26, 0.3))
        t += min(span, nb * BAR) if not final else b - t
        k += 1
    g = TEXTURE_GAIN_DB.get(texture, 0.0)
    for e in out:
        e["gain"] += g
    return out


def accent(t: float, chord: str = "Am9", vel: float = 0.5) -> list[dict]:
    """A downbeat landing: low cello on the root + a rolled harp chord."""
    c = CHORDS[chord]
    out = [ev(t, "cello_sus", max(PAD_MIN_MIDI, c["root"] + 12), 2.4, vel, -0.2)]
    out += [ev(t + j * 0.04, "harp", p + 12, 2.0, vel * 0.8, 0.2) for j, p in enumerate(sorted(c["pad"]))]
    return out


def chapter_windows(tl: dict, duration: float) -> list[tuple[float, float]]:
    chs = tl["chapters"]
    return [(0.0 if i == 0 else c["t0"], duration if i == len(chs) - 1 else chs[i + 1]["t0"]) for i, c in enumerate(chs)]


def arrange(tl: dict, chapter_textures: dict[str, str], duration: float, seed: int = 7) -> list[dict]:
    """Whole-film event table: one texture per chapter (chapter + its breath; first from 0, last to the end),
    accents on the turn chapter and after hushes. Every event carries its chapter index `ch`."""
    rng = np.random.default_rng(seed)
    chs = tl["chapters"]
    wins = chapter_windows(tl, duration)
    events, last = [], None
    for i, (c, (a, b)) in enumerate(zip(chs, wins)):
        tex = chapter_textures.get(c["id"], "curious")
        evs = texture_events(tex, a, b, rng, last)
        if c.get("role") == "turn" and i > 0:
            evs += accent(a, "Am9", 0.5)
        for ha, hb in tl.get("hush", []):
            if a <= hb < b:
                evs += accent(hb, CADENCE[tex], 0.45)            # the line after the silence lands on a chord
        for e in evs:
            e["ch"] = i
        events += evs
    return sorted(events, key=lambda e: (e["t"], e["inst"], e["pitch"]))


def low_shelf(x: np.ndarray, fc: float, gain_db: float) -> np.ndarray:
    A = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * fc / SR
    cw, al = np.cos(w0), np.sin(w0) / 2 * np.sqrt(2)
    b = [A * ((A + 1) - (A - 1) * cw + 2 * np.sqrt(A) * al), 2 * A * ((A - 1) - (A + 1) * cw),
         A * ((A + 1) - (A - 1) * cw - 2 * np.sqrt(A) * al)]
    a = [(A + 1) + (A - 1) * cw + 2 * np.sqrt(A) * al, -2 * ((A - 1) + (A + 1) * cw),
         (A + 1) + (A - 1) * cw - 2 * np.sqrt(A) * al]
    return lfilter(np.array(b) / a[0], np.array(a) / a[0], x, axis=0)


def band_balance_db(x: np.ndarray) -> float:
    """Energy 20-120 Hz relative to 120 Hz-16 kHz (dB). Negative = less bass than mids/highs."""
    m = x.mean(1) if x.ndim == 2 else x
    X = np.abs(np.fft.rfft(m)) ** 2
    f = np.fft.rfftfreq(len(m), 1 / SR)
    lo = X[(f >= 20) & (f < 120)].sum()
    hi = X[(f >= 120) & (f < 16000)].sum()
    return float(10 * np.log10((lo + 1e-12) / (hi + 1e-12)))


def _code_sig() -> str:
    here = Path(__file__).resolve().parent
    txt = "".join((here / f).read_text(encoding="utf-8") for f in ("arrange.py", "sampler.py", "pluck.py"))
    from .sampler import INSTRUMENTS_YAML
    return hashlib.sha1((txt + INSTRUMENTS_YAML.read_text(encoding="utf-8")).encode()).hexdigest()[:16]


def _dry(events: list[dict], n: int, sampler: Sampler, rng: np.random.Generator, skipped: list) -> np.ndarray:
    """Events (times relative to the buffer) -> dry stereo buffer of n samples (+4 s tail)."""
    bus = np.zeros((n + 4 * SR, 2), np.float32)
    for e in events:
        i = int(e["t"] * SR)
        if i >= n:
            continue
        if e["inst"] == "pluck":
            mono = pluck(midi_to_hz(e["pitch"]), e["dur"], e["vel"], rng=rng) * 10 ** ((e["gain"] + PLUCK_GAIN_DB) / 20)
            th = (e["pan"] + 1) * np.pi / 4
            y = np.stack([mono * np.cos(th), mono * np.sin(th)], 1) * np.sqrt(2) * 0.5
        else:
            try:
                y = sampler.note(e["inst"], e["pitch"], e["dur"], e["vel"], e["pan"], e["gain"])
            except (SampleError, KeyError) as err:
                skipped.append(f"{e['inst']}@{e['t']}: {err}")
                continue
        j = min(len(bus), i + len(y))
        bus[i:j] += y[: j - i]
    return bus


def render(events: list[dict], duration: float, sampler: Sampler | None = None, seed: int = 7,
           room_size: float = 0.45, room_mix: float = 0.2, cache_dir: Path | None = None) -> tuple[np.ndarray, dict]:
    """Render the event table to a stereo bus (n, 2). Returns (bus, report). With cache_dir, each chapter's dry
    render is cached under a hash of its own (chapter-relative) events, so only edited chapters re-render."""
    sampler = sampler or Sampler(seed)
    n = int(duration * SR)
    skipped: list = []
    cache = dict(hit=0, miss=0)
    if cache_dir is None or not events or "ch" not in events[0]:
        bus = _dry(events, n, sampler, np.random.default_rng(seed + 1), skipped)
    else:
        cache_dir = Path(cache_dir); cache_dir.mkdir(parents=True, exist_ok=True)
        bus = np.zeros((n + 4 * SR, 2), np.float32)
        sig = _code_sig()
        for ch in sorted({e["ch"] for e in events}):
            evs = [e for e in events if e["ch"] == ch]
            t0 = min(e["t"] for e in evs)
            rel = [dict(e, t=round(e["t"] - t0, 4)) for e in evs]
            nc = int((max(e["t"] + e["dur"] for e in rel) + 0.05) * SR)
            key = hashlib.sha1(json.dumps([rel, nc, seed, ch, sig], sort_keys=True).encode()).hexdigest()[:20]
            f = cache_dir / f"ch{ch}_{key}.npy"
            if f.exists():
                y = np.load(f); cache["hit"] += 1
            else:
                y = _dry(rel, nc, sampler, np.random.default_rng(seed + 1 + ch), skipped)
                np.save(f, y); cache["miss"] += 1
            i = int(t0 * SR)
            j = min(len(bus), i + len(y))
            if j > i:
                bus[i:j] += y[: j - i]
    bus = room(bus[:n], size=room_size, mix=room_mix, predelay=0.015)[:n]
    before = band_balance_db(bus)
    shelf = 0.0
    if before > -3.0:                                            # too much low end: shelf it down to the rule
        shelf = -min(12.0, (before + 3.0) * 1.3)
        bus = low_shelf(bus, 120.0, shelf)
    after = band_balance_db(bus)
    report = dict(events=len(events), skipped=skipped, chapter_cache=cache, low_vs_midhigh_db=dict(before=round(before, 2), after=round(after, 2)),
                  low_shelf_db=round(shelf, 2), instruments=sampler.credits() + ([dict(instrument="pluck", source="Karplus-Strong (kepu)", license="n/a")] if any(e["inst"] == "pluck" for e in events) else []))
    return bus.astype(np.float32), report
