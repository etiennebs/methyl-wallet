"""Startup intro: the capsule assembles from its beads, spins, and the
METHYL WALLET logo decodes over it. Any key skips."""
import math
import random
import sys
import time

import numpy as np

from . import pill_anim as pa
from .term import read_key

FONT5 = {
    "M": ["#...#", "##.##", "#.#.#", "#...#", "#...#"],
    "E": ["#####", "#....", "####.", "#....", "#####"],
    "T": ["#####", "..#..", "..#..", "..#..", "..#.."],
    "H": ["#...#", "#...#", "#####", "#...#", "#...#"],
    "Y": ["#...#", ".#.#.", "..#..", "..#..", "..#.."],
    "L": ["#....", "#....", "#....", "#....", "#####"],
    "W": ["#...#", "#...#", "#.#.#", "##.##", "#...#"],
    "A": [".###.", "#...#", "#####", "#...#", "#...#"],
    " ": [".....", ".....", ".....", ".....", "....."],
}
GLITCH = "!@#$%&*?/\\<>=+"


def logo_rows(text="METHYL WALLET"):
    rows = [""] * 5
    for i, ch in enumerate(text):
        for r in range(5):
            rows[r] += FONT5[ch][r] + ("." if i < len(text) - 1 else "")
    return rows


LOGO = logo_rows()


def _overlay_logo(W, H, reveal, f):
    """ANSI string drawing the logo (bottom area) with a decode effect."""
    w = len(LOGO[0])
    if W < w + 2:
        txt = "METHYL WALLET"[: max(0, int(reveal / 5))]
        return f"\x1b[{H - 2};{(W - len(txt)) // 2 + 1}H\x1b[1;38;2;240;240;235m{txt}\x1b[0m"
    out = []
    r0 = H - 7
    c0 = (W - w) // 2
    for r in range(5):
        out.append(f"\x1b[{r0 + r + 1};{c0 + 1}H")
        for c in range(w):
            if c > reveal + 6:
                out.append(" ")
            elif c > reveal:
                out.append("\x1b[38;2;120;120;140m" + random.choice(GLITCH))
            elif LOGO[r][c] == "#":
                # left half red, right half white - like the capsule
                if c < w * 6 // 13:
                    k = 0.8 + 0.2 * math.sin(c * 0.3 - f * 0.25)
                    out.append("\x1b[38;2;%d;%d;%dm#" % (int(230 * k), int(38 * k), int(55 * k)))
                else:
                    k = 0.85 + 0.15 * math.sin(c * 0.3 - f * 0.25)
                    v = int(240 * k)
                    out.append("\x1b[38;2;%d;%d;%dm#" % (v, v, v - 5))
            else:
                out.append(" ")
    sub = "C14H19NO2  ::  private multi-chain wallet"
    out.append(f"\x1b[{r0 + 7};{(W - len(sub)) // 2 + 1}H\x1b[38;2;125;125;140m"
               + sub[: max(0, int(reveal * 0.7))])
    out.append("\x1b[0m")
    return "".join(out)


def run(max_spin_frames=150):
    """Play the intro. Returns early when a key is pressed."""
    rng = np.random.default_rng(pa.SEED)
    scr = pa.Screen()
    scr.H = max(16, scr.H - 8)             # leave room under the pill for the logo
    scr.sy = min(0.92 * scr.H / 6.6, 0.95 * scr.W / (2 * 9.8))
    scr.sx = 2.0 * scr.sy
    red = pa.Half(-1.0, 0, 3, "20")
    white = pa.Half(1.0, 1, 2, "MPH")
    start = (-0.28, 0.35, 0.0)
    R0 = pa.orient(*start, 0)
    seps, angs, frames, bead_mat = pa.simulate(R0, rng)
    full_h = scr.H + 8

    dt = 1.0 / pa.FPS
    nxt = time.perf_counter()

    def frame(sep, ang, Rm, beads=None, logo=None):
        nonlocal nxt
        shells = [(*h.world(sep, ang, Rm), h.M) for h in (red, white)]
        s = scr.frame(shells, beads, bead_mat)
        if logo is not None:
            s += _overlay_logo(scr.W, full_h, *logo)
        sys.stdout.write("\x1b[?2026h" + s + "\x1b[?2026l")
        sys.stdout.flush()
        nxt += dt
        wait = nxt - time.perf_counter()
        if wait > 0:
            if read_key(wait) is not None:
                return True
        else:
            nxt = time.perf_counter()
        return False

    sys.stdout.write("\x1b[2J")
    for f in reversed(range(len(frames))):
        if frame(seps[f], angs[f], R0, frames[f]):
            return
    for _ in range(12):
        if frame(0, 0, R0):
            return
    phi, yaw = 0.0, start[1]
    for i in range(max_spin_frames):
        t = float(pa.ease(i / 60))
        view = start[0] + (pa.VIEW_END - start[0]) * t
        phi += pa.SPIN_SPEED * t
        yaw += pa.TURN_SPEED * t
        if frame(0, 0, pa.orient(view, yaw, math.radians(pa.TILT_DEG) * t, phi), logo=(i * 1.6, i)):
            return
