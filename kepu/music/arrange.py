"""Event-table arranger: chapter textures -> (t, inst, pitch, dur, vel, pan, gain) -> stereo music bus.

Textures (Chapter.music, or by role): suspense (low pizzicato pulse + dark string pad), curious (plucked arpeggio,
harp on chord changes, soft cello), chamber (string trio chords + harp roll), clear (glockenspiel sparkle, high
violins, harp in the upper register), warm (soft upright-piano chords over violas and cellos, ends on the tonic).
Rules: pad notes never below MIDI 48 (small speakers); the bass line is doubled an octave up very softly so its
2nd/3rd harmonics carry it on phones; after rendering, energy 20-120 Hz must sit >= 3 dB below 120 Hz-16 kHz
(a low shelf is applied automatically if not); a gentle room (predelay 15 ms, mix 0.2) glues the bus.
Deterministic for a given timeline + seed.
"""
from __future__ import annotations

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


def ev(t, inst, pitch, dur, vel=0.5, pan=0.0, gain=0.0) -> dict:
    return dict(t=round(float(t), 4), inst=inst, pitch=float(pitch), dur=round(float(dur), 4), vel=float(vel),
                pan=float(pan), gain=float(gain))


def texture_events(texture: str, a: float, b: float, rng: np.random.Generator, last_chord: str | None) -> list[dict]:
    """Events for one chapter span [a, b)."""
    prog, nb = PROGRESSIONS[texture], CHORD_BARS[texture]
    out, t, k = [], a, 0
    while t < b - 0.25:
        name = prog[k % len(prog)]
        if texture == "warm" and t + nb * BAR >= b - 0.25:
            name = "C"                                           # the ending lands on the tonic
        c = CHORDS[name]
        span = min(nb * BAR, b - t)
        pad = [p for p in c["pad"] if p >= PAD_MIN_MIDI]
        if texture == "suspense":
            for p in pad[:2]:
                out.append(ev(t, "cello_sus", p, span, 0.42, -0.3))
            out.append(ev(t, "viola_sus", pad[-1], span, 0.30, 0.3))
            for q in range(int(span / BEAT)):                  # heartbeat pulse on the root (+ soft octave = harmonics)
                tq = t + q * BEAT
                accent = 0.5 if q % 4 == 0 else 0.36
                out.append(ev(tq, "bass_pizz", c["root"] + 12, 0.45, accent, 0.0))
                out.append(ev(tq, "bass_pizz", c["root"] + 24, 0.40, accent * 0.35, 0.1, -4))
        elif texture == "curious":
            out.append(ev(t, "cello_sus", pad[0], span, 0.30, -0.25))
            arp = [pad[0] + 12, pad[1] + 12, pad[2] + 12, pad[3], pad[2] + 12, pad[1] + 12]
            for q in range(int(span / (BEAT / 2))):             # 8th-note plucked arpeggio with breathing rests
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
            for q in range(int(span / BEAT)):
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
                out.append(ev(t + j * 0.03, "piano", p + (12 if p < 55 else 0), span * 0.95, 0.42, -0.1 + 0.07 * j))
            out.append(ev(t, "cello_sus", pad[0], span, 0.30, -0.3))
            out.append(ev(t, "viola_sus", pad[2], span, 0.26, 0.3))
        t += span
        k += 1
    g = TEXTURE_GAIN_DB.get(texture, 0.0)
    for e in out:
        e["gain"] += g
    return out


def arrange(tl: dict, chapter_textures: dict[str, str], duration: float, seed: int = 7) -> list[dict]:
    """Whole-film event table: one texture per chapter (chapter + its breath; first from 0, last to the end)."""
    rng = np.random.default_rng(seed)
    chs = tl["chapters"]
    events, last = [], None
    for i, c in enumerate(chs):
        a = 0.0 if i == 0 else c["t0"]
        b = duration if i == len(chs) - 1 else chs[i + 1]["t0"]
        tex = chapter_textures.get(c["id"], "curious")
        events += texture_events(tex, a, b, rng, last)
    return sorted(events, key=lambda e: e["t"])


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


def render(events: list[dict], duration: float, sampler: Sampler | None = None, seed: int = 7,
           room_size: float = 0.45, room_mix: float = 0.2) -> tuple[np.ndarray, dict]:
    """Render the event table to a stereo bus (n, 2). Returns (bus, report)."""
    sampler = sampler or Sampler(seed)
    rng = np.random.default_rng(seed + 1)
    n = int(duration * SR)
    bus = np.zeros((n + 4 * SR, 2), np.float32)
    skipped = []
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
    bus = room(bus[:n], size=room_size, mix=room_mix, predelay=0.015)[:n]
    before = band_balance_db(bus)
    shelf = 0.0
    if before > -3.0:                                            # too much low end: shelf it down to the rule
        shelf = -min(12.0, (before + 3.0) * 1.3)
        bus = low_shelf(bus, 120.0, shelf)
    after = band_balance_db(bus)
    report = dict(events=len(events), skipped=skipped, low_vs_midhigh_db=dict(before=round(before, 2), after=round(after, 2)),
                  low_shelf_db=round(shelf, 2), instruments=sampler.credits() + ([dict(instrument="pluck", source="Karplus-Strong (kepu)", license="n/a")] if any(e["inst"] == "pluck" for e in events) else []))
    return bus.astype(np.float32), report
