"""Gentle convolution room (synthetic IR) shared by the music bus and the SFX library.

room(x, size, mix, predelay, damp): size 0..1 maps to RT60 0.4..3.4 s (same mapping as the reference room());
the IR is decorrelated noise with an exponential decay whose high frequencies die faster (damping), so tails
sound like a soft room rather than a metallic plate. Deterministic (seeded), cached per parameter set.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np
from scipy.signal import butter, fftconvolve, sosfilt

SR = 48000


def rt60(size: float) -> float:
    return 0.4 + 3.0 * float(np.clip(size, 0.0, 1.0))


@lru_cache(maxsize=16)
def impulse(size: float = 0.45, damp: float = 0.5, predelay: float = 0.015, stereo: bool = True, seed: int = 5) -> np.ndarray:
    """Room impulse response (n, 2) or (n,), energy-normalised, starting with `predelay` seconds of silence."""
    T = rt60(size)
    n = int(SR * min(T * 1.1, 4.0))
    t = np.arange(n) / SR
    rng = np.random.default_rng(seed)
    chans = []
    for _ in range(2 if stereo else 1):
        noise = rng.standard_normal(n)
        lo = sosfilt(butter(2, 2500 / (SR / 2), output="sos"), noise)        # dark part decays slowly
        hi = noise - lo                                                        # bright part decays faster (damping)
        env_lo = 10 ** (-3 * t / T)                                            # -60 dB at RT60
        env_hi = 10 ** (-3 * t / (T * (1.0 - 0.7 * damp)))
        ir = lo * env_lo + hi * env_hi
        ir *= np.minimum(1.0, t / 0.004)                                       # no click at the onset
        chans.append(ir / (np.sqrt((ir ** 2).sum()) + 1e-12))
    ir = np.stack(chans, 1) if stereo else chans[0]
    pre = int(SR * predelay)
    pad = np.zeros((pre, 2)) if stereo else np.zeros(pre)
    return np.concatenate([pad, ir], 0)


def room(x: np.ndarray, size: float = 0.45, mix: float = 0.2, predelay: float = 0.015, damp: float = 0.5) -> np.ndarray:
    """Dry/wet mix of x with the room. Mono in -> mono out (wet summed); stereo (n,2) in -> stereo out."""
    if mix <= 0:
        return x
    if x.ndim == 1:
        ir = impulse(size, damp, predelay, stereo=False)
        wet = fftconvolve(x, ir)[: len(x) + len(ir) - 1]
        dry = np.concatenate([x, np.zeros(len(wet) - len(x))])
        g = np.sqrt((x ** 2).sum() / max((wet ** 2).sum(), 1e-12))           # wet level matched to dry energy
        return (1 - mix) * dry + mix * g * wet
    ir = impulse(size, damp, predelay, stereo=True)
    wet = np.stack([fftconvolve(x[:, 0], ir[:, 0]), fftconvolve(x[:, 1], ir[:, 1])], 1)
    dry = np.concatenate([x, np.zeros((len(wet) - len(x), 2))], 0)
    g = np.sqrt((x ** 2).sum() / max((wet ** 2).sum(), 1e-12))
    return (1 - mix) * dry + mix * g * wet
