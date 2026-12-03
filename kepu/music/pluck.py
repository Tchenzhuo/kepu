"""Physically modelled plucked string (Karplus-Strong with a decay-tuned loop filter and a small body resonance).
Used for the 'curious' texture: no samples needed, every pluck is slightly different, pitch is exact."""
from __future__ import annotations

import numpy as np
from scipy.signal import butter, lfilter, sosfilt

SR = 48000


def pluck(freq: float, dur: float, vel: float = 0.6, brightness: float = 0.5, decay_s: float = 1.6,
          rng: np.random.Generator | None = None) -> np.ndarray:
    """Mono pluck of `dur` seconds (+ natural ring-out up to decay_s)."""
    rng = rng or np.random.default_rng()
    n = int(SR * (dur + decay_s))
    period = SR / freq
    N = int(period)
    frac = period - N                                       # fractional delay -> all-pass tuning
    burst = rng.uniform(-1, 1, N)
    burst = sosfilt(butter(1, min(0.99, 0.15 + 0.8 * brightness * vel), output="sos"), burst)   # softer pick = darker
    # loop gain from the desired 60 dB decay time
    g = 10 ** (-3 / (decay_s * freq))
    c = (1 - frac) / (1 + frac)                             # first-order all-pass coefficient
    y = np.zeros(n)
    y[:N] = burst
    ap_x = ap_y = 0.0
    for i in range(N, n):
        x = 0.5 * (y[i - N] + y[i - N - 1]) * g if i - N - 1 >= 0 else y[i - N] * g
        ap = c * x + ap_x - c * ap_y                        # all-pass fractional delay
        ap_x, ap_y = x, ap
        y[i] = ap
    body = lfilter(*butter(2, [180 / (SR / 2), 1400 / (SR / 2)], btype="band"), y)
    y = 0.8 * y + 0.35 * body
    env = np.ones(n)
    off = int(SR * dur)
    if off < n:
        env[off:] = np.exp(-np.arange(n - off) / (0.12 * SR))   # damped at note-off
    y *= env * np.minimum(1, np.arange(n) / (0.002 * SR))
    return (vel * y / (np.abs(y).max() + 1e-9)).astype(np.float32)
