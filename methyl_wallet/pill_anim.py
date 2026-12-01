#!/usr/bin/env python3
"""
pill.py - a red/white capsule rendered as 3D ASCII art in the terminal.

Story (played in REVERSE): the capsule splits open, its little beads pour
out and fly away. Reversed, the beads fly in from everywhere, stream back
into the two halves, and the capsule snaps shut. Then it slants (23.5 deg)
and keeps turning around the vertical axis while spinning around its own
long axis, forever.

Only needs numpy (for the 3D math). Run it in a big terminal window with a
small font for the best resolution. Ctrl+C to quit.
"""
import math
import os
import shutil
import sys
import time

try:
    import numpy as np
except ImportError:
    print(f"numpy is not installed for this Python ({sys.executable}).")
    print("Start the animation with run_pill.bat, or install numpy:  "
          f"\"{sys.executable}\" -m pip install numpy")
    input("Press Enter to close...")
    sys.exit(1)

# ------------------------------------------------------------------ config
FPS = 30
R = 1.0              # capsule radius
L = 1.8              # cylinder length of each half (seam is at x = 0)
N_BEADS = 260
BEAD_R = 0.09
TILT_DEG = 50.5      # how slanted the pill is in the final spin
SPIN_SPEED = 0.07    # spin around its own long axis (radians per frame)
TURN_SPEED = 0.035   # turn around the vertical top-to-bottom axis
VIEW_END = -0.30     # camera looks slightly down on the spinning pill
CAM_D = 9.0          # camera distance
SEED = 7

RAMP = ".,-~:;=!*#$@"          # shell shading, dark -> bright
BEAD_CHARS = ".oO@"            # beads, small -> big on screen
CHARS = RAMP + BEAD_CHARS
NL = len(RAMP)

# materials: base RGB colours
MATERIALS = [
    (225, 30, 45),    # 0 red half
    (240, 240, 232),  # 1 white half
    (70, 70, 85),     # 2 dark ink (imprint on white half)
    (255, 235, 235),  # 3 light ink (imprint on red half)
    (250, 245, 225),  # 4 cream bead
    (255, 185, 185),  # 5 pink bead
]


def _palette():
    pal = []
    for base in MATERIALS:
        for lvl in range(NL):
            k = 0.22 + 0.78 * lvl / (NL - 1)
            w = max(0.0, (lvl - (NL - 3)) / 3) * 0.55      # glossy highlight
            r, g, b = (int(min(255, c * k + (255 - c * k) * w)) for c in base)
            pal.append(f"\x1b[38;2;{r};{g};{b}m")
    return pal


PALETTE = _palette()


def _palette_rgb():
    pal = []
    for base in MATERIALS:
        for lvl in range(NL):
            k = 0.22 + 0.78 * lvl / (NL - 1)
            w = max(0.0, (lvl - (NL - 3)) / 3) * 0.55
            pal.append(tuple(int(min(255, c * k + (255 - c * k) * w)) for c in base))
    return pal


PALETTE_RGB = _palette_rgb()
# window UI: vertically centred shading glyphs (commas/dots at the baseline look ragged)
GRID_CHARS = "··:-=+**#%@@" + "·oO@"

LIGHT = np.array([-0.55, 0.65, -0.55])
LIGHT /= np.linalg.norm(LIGHT)
CAM_POS = np.array([0.0, 0.0, -CAM_D])

# tiny 3x5 font for the imprint
FONT = {
    "M": ["101", "111", "101", "101", "101"],
    "P": ["110", "101", "110", "100", "100"],
    "H": ["101", "101", "111", "101", "101"],
    "2": ["111", "001", "111", "100", "111"],
    "0": ["111", "101", "101", "101", "111"],
}


# ------------------------------------------------------------------ math
def rx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def ry(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def orient(view, yaw, slant, phi):
    """Camera tilt `view`, turn `yaw` around the vertical axis, pill slanted
    by `slant`, and spun by `phi` around its own long axis."""
    return rx(view) @ ry(yaw) @ rz(slant) @ rx(phi)


def ease(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ------------------------------------------------------------------ geometry
def ink_mask(x, th, text, x0, x1, dth=0.22):
    cols = 4 * len(text) - 1
    bitmap = np.zeros((5, cols), bool)
    for i, ch in enumerate(text):
        for r, row in enumerate(FONT[ch]):
            for c, bit in enumerate(row):
                bitmap[r, 4 * i + c] = bit == "1"
    du = (x1 - x0) / cols
    ci = np.floor((x - x0) / du).astype(int)
    ri = np.floor((-np.pi / 2 + 2.5 * dth - th) / dth).astype(int)
    ok = (ci >= 0) & (ci < cols) & (ri >= 0) & (ri < 5)
    mask = np.zeros(x.shape, bool)
    mask[ok] = bitmap[ri[ok], ci[ok]]
    return mask


class Half:
    def __init__(self, sign, mat, ink_mat, text):
        self.sign = sign
        nth = 260
        th = np.linspace(-np.pi, np.pi, nth, endpoint=False)

        # cylinder
        u = np.linspace(0, L, int(L * 45))
        U, T = np.meshgrid(u, th)
        X = sign * U
        cyl_p = np.stack([X, R * np.cos(T), R * np.sin(T)], -1).reshape(-1, 3)
        cyl_n = np.stack([np.zeros_like(T), np.cos(T), np.sin(T)], -1).reshape(-1, 3)
        x0, x1 = sorted((sign * 0.12 * L, sign * 0.92 * L))
        ink = ink_mask(X, T, text, x0, x1).reshape(-1)

        # hemispherical end cap
        ph = np.linspace(0, np.pi / 2, 70)
        PH, T2 = np.meshgrid(ph, th)
        cap_n = np.stack([sign * np.cos(PH), np.sin(PH) * np.cos(T2),
                          np.sin(PH) * np.sin(T2)], -1).reshape(-1, 3)
        cap_p = cap_n * R + np.array([sign * L, 0, 0])

        self.P = np.vstack([cyl_p, cap_p])
        self.N = np.vstack([cyl_n, cap_n])
        self.M = np.concatenate([np.where(ink, ink_mat, mat),
                                 np.full(len(cap_p), mat)])

    def world(self, sep, ang, Rm):
        s = self.sign
        Rz = rz(s * ang)
        piv = np.array([s * L / 2, 0, 0])
        P = (self.P - piv) @ Rz.T + piv + np.array([s * sep, 0, 0])
        return P @ Rm.T, self.N @ (Rm @ Rz).T


def attached_beads(home, side, sep, ang, Rm):
    out = np.empty_like(home)
    for s in (-1.0, 1.0):
        m = side == s
        Rz = rz(s * ang)
        piv = np.array([s * L / 2, 0, 0])
        out[m] = (home[m] - piv) @ Rz.T + piv + np.array([s * sep, 0, 0])
    return out @ Rm.T


# ------------------------------------------------------------------ simulation
def simulate(R0, rng, F=180):
    """Forward story: pill opens, beads pour out, then fly away."""
    rin = R - 0.2
    home = []
    while len(home) < N_BEADS:
        p = rng.uniform([-(L + rin), -rin, -rin], [L + rin, rin, rin])
        ex = max(abs(p[0]) - L, 0)
        if ex * ex + p[1] ** 2 + p[2] ** 2 < rin * rin:
            home.append(p)
    home = np.array(home)
    side = np.where(home[:, 0] < 0, -1.0, 1.0)
    bead_mat = np.where(rng.random(N_BEADS) < 0.75, 4, 5)

    order = np.argsort(np.abs(home[:, 0]) + rng.random(N_BEADS) * 0.6)
    release = np.empty(N_BEADS)
    release[order] = 26 + np.linspace(0, 45, N_BEADS)
    fly = 95 + rng.random(N_BEADS) * 30
    dirs = rng.normal(size=(N_BEADS, 3))
    dirs[:, 1] += 0.5
    dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)

    seps = 1.7 * ease((np.arange(F) - 12) / 30)
    angs = 0.38 * ease((np.arange(F) - 18) / 30)

    pos = attached_beads(home, side, 0, 0, R0)
    vel = np.zeros_like(pos)
    released = np.zeros(N_BEADS, bool)
    push = np.stack([-side * 0.035, np.full(N_BEADS, -0.005),
                     np.zeros(N_BEADS)], 1) @ R0.T
    g = np.array([0, -0.0008, 0])
    frames = []
    for f in range(F):
        hp = attached_beads(home, side, seps[f], angs[f], R0)
        just = ~released & (f >= release)
        vel[just] = (hp[just] - pos[just]) + push[just] + rng.normal(0, 0.008, (just.sum(), 3))
        released |= just
        flying = released & (f >= fly)
        falling = released & ~flying
        vel[released] += g
        vel[falling] *= 0.97
        vel[flying] += dirs[flying] * 0.007
        pos[released] += vel[released]
        pos[~released] = hp[~released]
        frames.append(pos.copy())
    return seps, angs, frames, bead_mat


# ------------------------------------------------------------------ renderer
class Screen:
    def __init__(self, W=None, H=None, aspect=2.0, fit=(6.6, 9.8)):
        """W,H in cells (default: terminal size). aspect = cell height / cell width.
        fit = (world height, world width) that must fit into the area."""
        if W is None:
            cols, rows = shutil.get_terminal_size((100, 40))
            W, H = max(40, min(cols, 220)), max(20, min(rows - 1, 80))
        self.W, self.H = W, H
        self.sy = min(0.92 * self.H / fit[0], 0.95 * self.W / (aspect * fit[1]))
        self.sx = aspect * self.sy

    def project(self, P):
        zc = P[:, 2] + CAM_D
        ok = zc > 0.4
        k = CAM_D / np.where(ok, zc, 1)
        col = np.rint(self.W / 2 + P[:, 0] * k * self.sx).astype(int)
        row = np.rint(self.H / 2 - P[:, 1] * k * self.sy).astype(int)
        ok &= (col >= 0) & (col < self.W) & (row >= 0) & (row < self.H)
        return row * self.W + col, zc, k, ok

    def grid(self, shells, beads=None, bead_mat=None):
        """Rows of (char, (r,g,b)) or None - for the windowed UI."""
        cbuf, pbuf = self.buffers(shells, beads, bead_mat)
        rows = []
        for r in range(self.H):
            cb = cbuf[r * self.W:(r + 1) * self.W].tolist()
            pb = pbuf[r * self.W:(r + 1) * self.W].tolist()
            rows.append([None if c < 0 else (GRID_CHARS[c], PALETTE_RGB[p]) for c, p in zip(cb, pb)])
        return rows

    def frame(self, shells, beads=None, bead_mat=None):
        cbuf, pbuf = self.buffers(shells, beads, bead_mat)
        return self._ansi(cbuf, pbuf)

    def buffers(self, shells, beads=None, bead_mat=None):
        cells, depth, chars, pals = [], [], [], []
        for P, N, M in shells:
            cell, zc, _, ok = self.project(P)
            V = CAM_POS - P
            V /= np.linalg.norm(V, axis=1, keepdims=True)
            facing = np.einsum("ij,ij->i", N, V) > 0
            Nf = np.where(facing[:, None], N, -N)
            diff = np.clip(Nf @ LIGHT, 0, 1)
            Hv = LIGHT + V
            Hv /= np.linalg.norm(Hv, axis=1, keepdims=True)
            spec = np.clip(np.einsum("ij,ij->i", Nf, Hv), 0, 1) ** 40
            lum = np.where(facing, 0.10 + 0.70 * diff + 0.55 * spec, 0.04 + 0.22 * diff)
            lvl = np.clip((lum * NL).astype(int), 0, NL - 1)
            cells.append(cell[ok]); depth.append(zc[ok])
            chars.append(lvl[ok]); pals.append((M * NL + lvl)[ok])
        if beads is not None:
            cell, zc, k, ok = self.project(beads)
            size = BEAD_R * k * self.sx
            ci = np.digitize(size, [0.75, 1.35, 2.1])
            cells.append(cell[ok]); depth.append((zc - BEAD_R)[ok])
            chars.append((NL + ci)[ok]); pals.append((bead_mat * NL + NL - 2)[ok])

        cell = np.concatenate(cells); depth = np.concatenate(depth)
        ch = np.concatenate(chars); pal = np.concatenate(pals)
        # z-buffer: keep nearest point per cell
        order = np.lexsort((depth, cell))
        cs = cell[order]
        first = np.ones(len(cs), bool)
        first[1:] = cs[1:] != cs[:-1]
        sel = order[first]
        cbuf = np.full(self.W * self.H, -1)
        pbuf = np.zeros(self.W * self.H, int)
        cbuf[cell[sel]] = ch[sel]
        pbuf[cell[sel]] = pal[sel]
        return cbuf, pbuf

    def _ansi(self, cbuf, pbuf):

        lines = []
        for r in range(self.H):
            cb = cbuf[r * self.W:(r + 1) * self.W].tolist()
            pb = pbuf[r * self.W:(r + 1) * self.W].tolist()
            last, out = -1, []
            for c, p in zip(cb, pb):
                if c < 0:
                    out.append(" ")
                    continue
                if p != last:
                    out.append(PALETTE[p])
                    last = p
                out.append(CHARS[c])
            lines.append("".join(out))
        return "\x1b[H" + "\x1b[0m\n".join(lines) + "\x1b[0m"


# ------------------------------------------------------------------ main
def main():
    rng = np.random.default_rng(SEED)
    scr = Screen()
    red = Half(-1.0, 0, 3, "20")
    white = Half(1.0, 1, 2, "MPH")

    start = (-0.28, 0.35, 0.0)                       # view, yaw, slant during assembly
    R0 = orient(*start, 0)
    seps, angs, frames, bead_mat = simulate(R0, rng)

    def draw(sep, ang, Rm, beads=None):
        shells = []
        for h in (red, white):
            P, N = h.world(sep, ang, Rm)
            shells.append((P, N, h.M))
        sys.stdout.write(scr.frame(shells, beads, bead_mat))
        sys.stdout.flush()

    os.system("")                       # enables ANSI escape codes on Windows
    sys.stdout.write("\x1b[?25l\x1b[2J")
    dt = 1.0 / FPS
    nxt = time.perf_counter()

    def tick():
        nonlocal nxt
        nxt += dt
        wait = nxt - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        else:
            nxt = time.perf_counter()

    try:
        # 1) the split-and-fly-away story, played backwards
        for f in reversed(range(len(frames))):
            draw(seps[f], angs[f], R0, frames[f]); tick()
        # 2) closed pill, short pause
        for _ in range(20):
            draw(0, 0, R0); tick()
        # 3) slant the pill while both rotations speed up
        phi, yaw, T = 0.0, start[1], 60
        for i in range(T):
            t = float(ease(i / (T - 1)))
            view = start[0] + (VIEW_END - start[0]) * t
            slant = math.radians(TILT_DEG) * t
            phi += SPIN_SPEED * t
            yaw += TURN_SPEED * t
            draw(0, 0, orient(view, yaw, slant, phi)); tick()
        # 4) forever: turn around the vertical axis + spin around own axis
        slant = math.radians(TILT_DEG)
        while True:
            phi += SPIN_SPEED
            yaw += TURN_SPEED
            draw(0, 0, orient(VIEW_END, yaw, slant, phi)); tick()
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
