"""Pill-rattle sound for incoming payments (Settings > Rattle sound, off by default).

Synthesised once at first use - no audio file ships with the app: two quick shakes of a
capsule, each a cluster of tiny bead clicks (short bursts of bright noise with a plastic
resonance) over a soft hollow knock of the capsule body.
"""
import math

import numpy as np

RATE = 44100
_cache = {"sound": None, "failed": False}


def synth(seed=20):
    rng = np.random.default_rng(seed)
    n = int(RATE * 0.75)
    out = np.zeros((n, 2))
    t_click = np.arange(int(RATE * 0.012)) / RATE
    for shake_at, strength in ((0.02, 1.0), (0.30, 0.8)):
        k = int(RATE * shake_at)                           # capsule body: hollow knock
        tb = np.arange(int(RATE * 0.09)) / RATE
        knock = np.sin(2 * math.pi * 520 * tb) * np.exp(-tb * 55) * 0.18 * strength
        out[k:k + len(tb), :] += knock[:, None]
        for _ in range(int(14 * strength)):                 # the beads
            start = int(RATE * (shake_at + abs(rng.normal(0.035, 0.03))))
            f = rng.uniform(2800, 5200)
            env = np.exp(-t_click * rng.uniform(450, 900))
            noise = rng.normal(0, 1, len(t_click))
            tone = np.sin(2 * math.pi * f * t_click + rng.uniform(0, 6.28))
            click = (0.55 * noise + 0.45 * tone) * env * rng.uniform(0.08, 0.22) * strength
            pan = rng.uniform(0.25, 0.75)
            end = min(n, start + len(click))
            out[start:end, 0] += click[: end - start] * (1 - pan) * 2
            out[start:end, 1] += click[: end - start] * pan * 2
    fade = np.ones(n)
    fade[-2000:] = np.linspace(1, 0, 2000)
    out *= fade[:, None]
    peak = np.abs(out).max() or 1
    return (out / peak * 0.6 * 32767).astype(np.int16)


def _sound():
    if _cache["sound"] is None and not _cache["failed"]:
        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=RATE, size=-16, channels=2)
            freq, _, ch = pygame.mixer.get_init()
            data = synth()
            if freq != RATE:                                # mixer opened at another rate: resample
                idx = (np.arange(int(len(data) * freq / RATE)) * RATE / freq).astype(int)
                data = data[np.minimum(idx, len(data) - 1)]
            if ch == 1:
                data = data.mean(axis=1).astype(np.int16)
            _cache["sound"] = pygame.mixer.Sound(buffer=np.ascontiguousarray(data).tobytes())
        except Exception:
            _cache["failed"] = True                         # no audio device: stay silent
    return _cache["sound"]


def rattle(app, force=False):
    """Play the rattle if the setting is on (or force for the preview)."""
    if not (force or app.cfg.get("rattle", False)):
        return False
    s = _sound()
    if s is None:
        return False
    try:
        s.play()
        return True
    except Exception:
        return False
