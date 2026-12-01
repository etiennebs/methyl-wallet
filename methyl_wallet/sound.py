"""Payment sounds (Settings > Payment sound): a soft two-note chime (default), the pill rattle,
or off.

Synthesised once at first use - no audio file ships with the app: two quick shakes of a
capsule, each a cluster of tiny bead clicks (short bursts of bright noise with a plastic
resonance) over a soft hollow knock of the capsule body.
"""
import math

import numpy as np

RATE = 44100
_cache = {"failed": False}
MODES = ("chime", "rattle", "off")


def chime():
    """Two soft bell-like notes (E6 then B6) with a short tail."""
    n = int(RATE * 0.9)
    t = np.arange(n) / RATE
    out = np.zeros(n)
    for f, start, amp in ((1318.5, 0.0, 0.55), (1975.5, 0.11, 0.45)):
        k = int(start * RATE)
        tt = t[: n - k]
        env = np.exp(-tt * 6.0) * np.minimum(1, tt * 400)
        tone = np.sin(2 * math.pi * f * tt) + 0.25 * np.sin(2 * math.pi * 2 * f * tt) * np.exp(-tt * 10)
        out[k:] += amp * env * tone
    out /= np.abs(out).max()
    st = np.stack([out, out], axis=1) * 0.45 * 32767
    return st.astype(np.int16)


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


def _sound(kind="rattle"):
    if _cache.get(kind) is None and not _cache["failed"]:
        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=RATE, size=-16, channels=2)
            freq, _, ch = pygame.mixer.get_init()
            data = synth() if kind == "rattle" else chime()
            if freq != RATE:                                # mixer opened at another rate: resample
                idx = (np.arange(int(len(data) * freq / RATE)) * RATE / freq).astype(int)
                data = data[np.minimum(idx, len(data) - 1)]
            if ch == 1:
                data = data.mean(axis=1).astype(np.int16)
            _cache[kind] = pygame.mixer.Sound(buffer=np.ascontiguousarray(data).tobytes())
        except Exception:
            _cache["failed"] = True                         # no audio device: stay silent
    return _cache.get(kind)


def mode(app):
    m = app.cfg.get("sound")
    if m in MODES:
        return m
    return "rattle" if app.cfg.get("rattle") else "chime"     # 0.5 had an on/off rattle switch


def play(app, force=None):
    """Play the payment sound chosen in Settings (or `force` = 'chime' / 'rattle' for a preview)."""
    kind = force or mode(app)
    if kind == "off":
        return False
    s = _sound(kind)
    if s is None:
        return False
    try:
        s.play()
        return True
    except Exception:
        return False


def rattle(app, force=False):
    """Back-compat: the pill rattle (0.5 API)."""
    return play(app, "rattle") if force else (mode(app) == "rattle" and play(app))
