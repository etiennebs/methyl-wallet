"""Visual identity: the red/white Methylphenidat capsule.

* CapsuleView  - the real 3D capsule renderer, spinning in a panel
* IntroScreen  - startup: beads stream into the two halves, the capsule closes,
                 the wordmark fades in (no glitch text, no background clutter)
* big_text     - 3-row block digits for the total balance
* header / footer drawing
"""
import math
import re
import time

import numpy as np

from . import pill_anim as pa

RED = (226, 36, 52)
RED_DIM = (120, 22, 32)
WHITE = (242, 240, 234)
GREY = (138, 136, 146)
DIM = (82, 80, 92)
FAINT = (44, 40, 48)
CHIP_BG = (30, 27, 33)
YELLOW = (246, 204, 70)
BG = (13, 11, 15)
CHROME_COLS = 9          # = gui.CHROME_COLS: room for the window's own minimise / close buttons

# 3x3 block digits (half blocks give round, compact numerals)
DIGITS = {
    "0": ["█▀█", "█ █", "▀▀▀"], "1": ["▀█ ", " █ ", "▀▀▀"], "2": ["▀▀█", "█▀▀", "▀▀▀"],
    "3": ["▀▀█", " ▀█", "▀▀▀"], "4": ["█ █", "▀▀█", "  ▀"], "5": ["█▀▀", "▀▀█", "▀▀▀"],
    "6": ["█▀▀", "█▀█", "▀▀▀"], "7": ["▀▀█", "  █", "  ▀"], "8": ["█▀█", "█▀█", "▀▀▀"],
    "9": ["█▀█", "▀▀█", "▀▀▀"], ".": [" ", " ", "▄"], ",": [" ", " ", "▄"],
    "€": ["▄▀▀", "█▀ ", "▀▀▀"], "$": ["▄█▀", "▀█▄", "▀█▀"], "-": ["   ", "▀▀▀", "   "], " ": [" ", " ", " "],
}

# 5-row wordmark font
FONT5 = {
    "M": ["█▄ ▄█", "█ ▀ █", "█   █", "█   █", "▀   ▀"],
    "E": ["█▀▀▀▀", "█    ", "█▀▀▀ ", "█    ", "▀▀▀▀▀"],
    "T": ["▀▀█▀▀", "  █  ", "  █  ", "  █  ", "  ▀  "],
    "H": ["█   █", "█   █", "█▀▀▀█", "█   █", "▀   ▀"],
    "Y": ["█   █", "▀▄ ▄▀", "  █  ", "  █  ", "  ▀  "],
    "L": ["█    ", "█    ", "█    ", "█    ", "▀▀▀▀▀"],
    "W": ["█   █", "█   █", "█ █ █", "█▄▀▄█", "▀   ▀"],
    "A": ["▄▀▀▀▄", "█   █", "█▀▀▀█", "█   █", "▀   ▀"],
    " ": ["   ", "   ", "   ", "   ", "   "],
}


def big_text(cv, r, c, text, fg):
    x = c
    for ch in text:
        g = DIGITS.get(ch, DIGITS[" "])
        for i, row in enumerate(g):
            cv.put(r + i, x, row, fg)
        x += len(g[0]) + 1
    return x - c


def big_width(text):
    return sum(len(DIGITS.get(ch, DIGITS[" "])[0]) + 1 for ch in text)


def wordmark_rows(text):
    rows = [""] * 5
    for i, ch in enumerate(text):
        for r in range(5):
            rows[r] += FONT5[ch][r] + (" " if i < len(text) - 1 else "")
    return rows


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


# ------------------------------------------------------------------ capsule
class CapsuleView:
    """The 3D capsule, rendered on a background thread so the window (and dragging it) stays
    smooth: grid() returns the newest finished frame immediately."""

    def __init__(self, fps=24):
        self.red = pa.Half(-1.0, 0, 3, "20")
        self.white = pa.Half(1.0, 1, 2, "MPH")
        self.fps = fps
        self.theme = "classic"               # "classic" (red/white) or "blue" (secret)
        self.mode = "capsule"                # "capsule" or "molecule" (Settings > Dashboard panel)
        self._mol = None
        self._cache = None
        self._key = None
        self._want = None
        self._thread = None
        self._lock = __import__("threading").Lock()

    def _render(self, key, t, orient=None):
        w, h, aspect = key[:3]
        if self.mode == "molecule" and orient is None:
            if self._mol is None:
                self._build_molecule()
                return [[None] * w for _ in range(h)]
            return self._mol.render(w, h, 0.6 * t)
        scr = pa.Screen(w, h, aspect=aspect, fit=(4.4, 6.0))
        R = orient if orient is not None else pa.orient(-0.32, 0.55 * t, math.radians(23.5), 1.1 * t)
        g = scr.grid([(*hh.world(0, 0, R), hh.M) for hh in (self.red, self.white)])
        return recolor(g, self.theme)

    def _build_molecule(self):
        if getattr(self, "_building", False):
            return
        self._building = True

        def work():
            from .molecule import MoleculeModel
            self._mol = MoleculeModel()
        import threading
        threading.Thread(target=work, daemon=True, name="molecule").start()

    def _loop(self):
        while True:
            with self._lock:
                key = self._want
            t0 = time.time()
            if key is not None:
                try:
                    g = self._render(key, t0)
                    with self._lock:
                        self._cache, self._key = g, key
                except Exception:
                    pass
            time.sleep(max(0.004, 1.0 / self.fps - (time.time() - t0)))

    def grid(self, w, h, aspect, t=None, orient=None):
        key = (w, h, round(aspect, 2), self.mode)
        if orient is not None or t is not None:          # explicit pose: render synchronously
            return self._render(key, time.time() if t is None else t, orient)
        with self._lock:
            self._want = key
            cached, ckey = self._cache, self._key
        if self._thread is None:
            import threading
            self._thread = threading.Thread(target=self._loop, daemon=True, name="capsule")
            self._thread.start()
        if cached is None or ckey != key:                # first frame / resized: render now
            if self.mode == "molecule" and self._mol is None:
                self._build_molecule()                   # ~2 s of geometry relaxation: never on the UI thread
                return cached if cached is not None else [[None] * w for _ in range(h)]
            cached = self._render(key, time.time())
            with self._lock:
                self._cache, self._key = cached, key
        return cached


def recolor(grid, theme):
    """Secret theme: the red half turns blue."""
    if theme != "blue":
        return grid
    out = []
    for row in grid:
        nr = []
        for cell in row:
            if cell is not None:
                ch, (r, g, b) = cell
                if r > g + 40 and r > b + 40:
                    cell = (ch, (int(b * 0.6), int(r * 0.55), r))
            nr.append(cell)
        out.append(nr)
    return out


# ------------------------------------------------------------------ intro
class IntroScreen:
    """Beads stream into the open halves, the capsule closes and turns, the wordmark fades in.
    Full window: no header, no footer - only the capsule and the wordmark."""
    hint = ""
    sensitive = False
    fullscreen = True

    def __init__(self, app, on_done):
        self.app, self.on_done = app, on_done
        rng = np.random.default_rng(pa.SEED)
        self.red = pa.Half(-1.0, 0, 3, "20")
        self.white = pa.Half(1.0, 1, 2, "MPH")
        self.start = (-0.28, 0.35, 0.0)
        self.R0 = pa.orient(*self.start, 0)
        self.seps, self.angs, self.frames, self.bead_mat = pa.simulate(self.R0, rng)
        self.t0 = None
        self.F = len(self.frames)
        self.total = self.F + 12 + 105            # frames: assembly + pause + turn/wordmark

    def draw(self, cv, r0, h):
        if self.t0 is None:
            self.t0 = time.time()
        f = int((time.time() - self.t0) * pa.FPS)
        if f >= self.total:
            self.on_done()
            return
        aspect = self.app.win.aspect if getattr(self.app, "win", None) else 2.0
        logo_h = 9 if h >= 26 else 0
        ph = h - logo_h
        z = pa.ease(max(0, f - self.F) / 60) if f >= self.F else 0.0
        scr = pa.Screen(cv.w, ph, aspect=aspect, fit=(6.6 - 1.2 * z, 9.8 - 2.0 * z))
        if f < self.F:                                       # assembly (story played backwards)
            i = self.F - 1 - f
            sh = [(*hh.world(self.seps[i], self.angs[i], self.R0), hh.M) for hh in (self.red, self.white)]
            g = scr.grid(sh, self.frames[i], self.bead_mat)
        else:
            k = f - self.F
            t = pa.ease(max(0, k - 12) / 70)
            view = self.start[0] + (pa.VIEW_END - self.start[0]) * t
            yaw = self.start[1] + pa.TURN_SPEED * max(0, k - 12) * t
            phi = pa.SPIN_SPEED * max(0, k - 12) * t
            R = pa.orient(view, yaw, math.radians(pa.TILT_DEG) * t, phi)
            g = scr.grid([(*hh.world(0, 0, R), hh.M) for hh in (self.red, self.white)])
        cv.grid(r0, 0, g)
        if logo_h and f >= self.F:
            k = f - self.F - 12
            fade = max(0.0, min(1.0, k / 40))
            if getattr(self.app, "win", None) is not None:
                cv.overlays.append(wordmark_overlay(r0 + ph + 1, fade))
            else:                                            # no window (tests / terminal): block letters
                rows = wordmark_rows("METHYL WALLET")
                split = len(wordmark_rows("METHYL")[0]) + 1
                c0 = max(0, (cv.w - len(rows[0])) // 2)
                for i, row in enumerate(rows):
                    cv.put(r0 + ph + i, c0, row[:split], mix(BG, RED, fade))
                    cv.put(r0 + ph + i, c0 + split, row[split:], mix(BG, WHITE, fade))

    def key(self, k):
        self.on_done()


def _tracked(font, text, rgb, tracking):
    """Text surface with extra letter spacing (tracking in px)."""
    import pygame
    glyphs = [font.render(ch, True, rgb) for ch in text]
    w = sum(g.get_width() for g in glyphs) + tracking * (len(glyphs) - 1)
    out = pygame.Surface((max(1, w), font.get_height()), pygame.SRCALPHA)
    x = 0
    for g in glyphs:
        out.blit(g, (x, 0))
        x += g.get_width() + tracking
    return out


def wordmark_overlay(row, fade):
    """METHYL (red) WALLET (white) in a wide display face, rising + fading in, with a soft red glow
    and a thin red-to-white capsule rule underneath. Drawn in pixels after the character grid."""
    def draw(surf, win):
        import pygame
        W = surf.get_width()
        px = max(26, min(78, W // 15))
        font = win.display_font(px)
        tr = max(3, px // 4)
        left = _tracked(font, "METHYL", RED, tr)
        right = _tracked(font, "WALLET", WHITE, tr)
        gap = px // 2
        total = left.get_width() + gap + right.get_width()
        y = win.cell_rect(row, 0).y + int((1 - fade) * px * 0.35)
        x = (W - total) // 2
        a = int(255 * fade)
        try:                                                   # glow behind the red word
            glow = pygame.transform.gaussian_blur(left, max(2, px // 7))
            glow.set_alpha(int(150 * fade))
            surf.blit(glow, (x, y))
        except Exception:
            pass
        left.set_alpha(a)
        right.set_alpha(a)
        surf.blit(left, (x, y))
        surf.blit(right, (x + left.get_width() + gap, y))
        ry = y + font.get_height() + px // 5                   # the rule grows from the centre
        half = int(total * 0.5 * fade)
        cx = W // 2
        if half > 0:
            pygame.draw.line(surf, mix(BG, RED, fade), (cx - half, ry), (cx, ry), 2)
            pygame.draw.line(surf, mix(BG, WHITE, fade), (cx, ry), (cx + half, ry), 2)
    return draw


class DoseScreen:
    """(secret) The capsule opens, the beads pour out, it closes again in the other colour."""
    hint = ""
    sensitive = False
    fullscreen = True

    def __init__(self, app, on_done):
        self.app, self.on_done = app, on_done
        rng = np.random.default_rng(7)
        self.red = pa.Half(-1.0, 0, 3, "20")
        self.white = pa.Half(1.0, 1, 2, "MPH")
        self.R0 = pa.orient(-0.28, 0.35, 0.0, 0)
        self.seps, self.angs, self.frames, self.bead_mat = pa.simulate(self.R0, rng)
        self.F = len(self.frames)
        self.old = app.capsule.theme
        self.new = "blue" if self.old == "classic" else "classic"
        self.t0 = None
        self.burst = False

    def draw(self, cv, r0, h):
        if self.t0 is None:
            self.t0 = time.time()
        f = int((time.time() - self.t0) * pa.FPS)
        total = 2 * self.F + 75
        if f >= total:
            self.finish()
            return
        aspect = self.app.win.aspect if getattr(self.app, "win", None) else 2.0
        ph = h - 6
        scr = pa.Screen(cv.w, ph, aspect=aspect, fit=(6.6, 9.8))
        if f < self.F:                                   # opening: the story played forward
            i, theme = f, self.old
        elif f < self.F + 30:                            # empty, open - a pause
            i, theme = self.F - 1, self.old
        else:                                            # closing again, new colour
            i, theme = max(0, 2 * self.F + 29 - f), self.new
        sh = [(*hh.world(self.seps[i], self.angs[i], self.R0), hh.M) for hh in (self.red, self.white)]
        cv.grid(r0, 0, recolor(scr.grid(sh, self.frames[i], self.bead_mat), theme))
        if f >= 2 * self.F + 30:
            if not self.burst and getattr(self.app, "win", None) is not None:
                self.burst = True
                self.app.win.confetti.palette = BLUE_PAIR if self.new == "blue" else None
                self.app.win.burst()
            k = min(1.0, (f - 2 * self.F - 30) / 25)
            msg = "night dose: the capsule turned blue" if self.new == "blue" else "back to the classic capsule"
            cv.center(r0 + ph + 2, msg, mix(BG, (120, 170, 255) if self.new == "blue" else RED, k))
            cv.center(r0 + ph + 3, "(same code again switches back)", mix(BG, DIM, k))

    def finish(self):
        app = self.app
        app.capsule.theme = self.new
        app.cfg["capsule"] = self.new
        try:
            from .app import save_config
            save_config(app.cfg)
        except Exception:
            pass
        self.on_done()

    def key(self, k):
        self.finish()


BLUE_PAIR = ((60, 110, 235), (240, 240, 234))


# ------------------------------------------------------------------ chrome
def accent(app):
    """Red normally; blue once the secret capsule colour is on."""
    return BLUE_PAIR[0] if getattr(getattr(app, "capsule", None), "theme", "classic") == "blue" else RED


def header(app, cv):
    w = cv.w
    # capsule glyph + wordmark
    cap = getattr(getattr(app, "capsule", None), "theme", "classic")
    cv.put(0, 2, "▐████", BLUE_PAIR[0] if cap == "blue" else RED)
    cv.put(0, 7, "████▌", WHITE)
    cv.put(0, 14, "METHYL", accent(app))
    cv.put(0, 21, "WALLET", WHITE)
    if w >= 90:
        cv.put(0, 29, "·  Methylphenidat", DIM)
    x = w - 2 - (CHROME_COLS if getattr(app, "win", None) is not None else 0)
    clock = time.strftime("%H:%M")
    x -= len(clock)
    cv.put(0, x, clock, GREY)
    locked = app.seed is None
    lab = " locked " if locked else " unlocked "
    x -= len(lab) + 2
    cv.fill(0, x, x + len(lab), CHIP_BG)
    cv.put(0, x, lab, GREY if locked else (120, 220, 150))
    net = " TESTNET " if app.network == "test" else " MAINNET "
    x -= len(net) + 2
    cv.fill(0, x, x + len(net), (70, 58, 18) if app.network == "test" else RED_DIM)
    cv.put(0, x, net, YELLOW if app.network == "test" else WHITE)
    cv.hline(1, 0, w, FAINT)


_CHIP = re.compile(r"\[([^\]]+)\]\s*([^\[]*)")


def footer(app, cv, hint, status="", status_fg=DIM):
    h, w = cv.h, cv.w
    cv.hline(h - 2, 0, w, FAINT)
    x = 1
    for key, label in _CHIP.findall(hint or ""):
        label = label.strip()
        need = len(key) + 2 + len(label) + 3
        if x + need > w - len(status) - 4:
            break
        cv.fill(h - 1, x, x + len(key) + 2, CHIP_BG)
        cv.put(h - 1, x + 1, key, RED)
        cv.put(h - 1, x + len(key) + 3, label, GREY)
        x += need
    if not _CHIP.findall(hint or "") and hint:
        cv.put(h - 1, 2, hint[: w - len(status) - 6], GREY)
    if status:
        cv.put(h - 1, w - len(status) - 2, status, status_fg)
