"""Methyl Wallet's own window: draws the character grid with pygame.

* borderless: no OS title bar. The app's own top bar is the drag handle and
  carries minimise + close (no maximise). Moving and resizing are done by the
  app itself, so animations keep running while the window moves (Windows
  freezes a program's loop while the OS drags a framed window).
* bottom-right corner drag resizes; the grid (cols x rows) follows the size
* Ctrl + / Ctrl - / Ctrl 0 zoom the font
* glass: optional frosted look - on Windows the desktop behind the window is
  blurred (DWM acrylic) and the dark background becomes see-through; on other
  systems the window just becomes slightly translucent
* screenshot protection: while a sensitive screen is shown, Windows'
  SetWindowDisplayAffinity(WDA_MONITOR) makes this window appear black in
  screenshots, screen recordings and screen sharing
* confetti: tiny capsules burst when a payment arrives
* same key names as the terminal backend ('up', 'enter', 'esc', 'ctrl-v', chars)
"""
import ctypes
import os
import random
import time

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

BG = (13, 11, 15)
GLASS_BG = (0, 0, 0)             # fully see-through in glass mode (alpha 0)
MARGIN = (14, 8)                 # px left/right, top/bottom around the character grid
# characters drawn as shapes (seamless blocks, connected lines, rounded corners)
SHAPES = set("█▀▄▌▐━─│╭╮╰╯▶◀●•⇢←→↑↓✓")
FALLBACK_FONTS = ["segoeuisymbol", "seguisym", "dejavusansmono", "dejavusans", "notosanssymbols2", "arialunicodems"]
WDA_NONE, WDA_MONITOR = 0x0, 0x1
FONT_CANDIDATES = ["cascadiamono", "cascadiacode", "consolas", "lucidaconsole", "couriernew"]
DISPLAY_FONTS = ["bahnschrift", "segoeuisemibold", "segoeui", "helveticaneue", "dejavusans", "arial"]
CHROME_COLS = 9                  # columns the app leaves free at the top right for the window buttons
GRIP = 18                        # px: bottom-right resize zone
MIN_SIZE = (800, 460)
# level -> (DWM accent state, tint ABGR alpha, tint rgb, fallback window opacity)
#   frost: acrylic blur under a dark smoky tint - still translucent, calmer than glass
#   glass: acrylic blur under a milky, light tint (this was "frosted ice" in 0.4 / 0.5)
GLASS_LEVELS = {"off": None,
                "frost": (4, 0xE0, (20, 18, 24), 0.95),
                "glass": (4, 0xC8, (46, 44, 54), 0.94)}

RED = (226, 36, 52)
WHITE = (242, 240, 234)


# ------------------------------------------------------------------ Windows glass (DWM)
def _win_glass(hwnd, style):
    """Acrylic blur behind a borderless window. Returns True if Windows accepted it."""
    from ctypes import wintypes

    class ACCENT(ctypes.Structure):
        _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                    ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]

    class WCAD(ctypes.Structure):
        _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.POINTER(ACCENT)), ("SizeOfData", ctypes.c_size_t)]

    class MARGINS(ctypes.Structure):
        _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]

    user32 = ctypes.windll.user32
    fn = user32.SetWindowCompositionAttribute
    fn.argtypes = [wintypes.HWND, ctypes.POINTER(WCAD)]
    on = style is not None
    accent, alpha, rgb = (style[0], style[1], style[2]) if on else (0, 0, BG)
    tint = (alpha << 24) | (rgb[2] << 16) | (rgb[1] << 8) | rgb[0]           # AABBGGRR
    ok = False
    for state in ((accent, 3) if on else (0,)):     # 4 = acrylic (Win10 1803+), 3 = plain blur
        acc = ACCENT(state, 2 if on else 0, tint, 0)
        data = WCAD(19, ctypes.pointer(acc), ctypes.sizeof(acc))   # 19 = WCA_ACCENT_POLICY
        if fn(hwnd, ctypes.byref(data)):
            ok = True
            break
    try:
        m = MARGINS(-1, -1, -1, -1) if on else MARGINS(0, 0, 0, 0)
        ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(m))
    except Exception:
        pass
    return ok and on


# ------------------------------------------------------------------ confetti
class Confetti:
    """Small red/white capsules: burst up, tumble down, fade out."""
    LIFE = 2.8

    def __init__(self):
        self.parts = []
        self.sprites = {}
        self.palette = None              # (left, right) colours; None = red / white

    def _sprite(self, size):
        left, right = self.palette or (RED, WHITE)
        s = self.sprites.get((size, left))
        if s is None:
            w, h = size * 2, size
            s = pygame.Surface((w, h), pygame.SRCALPHA)
            r = h // 2
            pygame.draw.rect(s, left, (0, 0, w // 2 + 1, h), border_top_left_radius=r, border_bottom_left_radius=r)
            pygame.draw.rect(s, right, (w // 2, 0, w - w // 2, h), border_top_right_radius=r,
                             border_bottom_right_radius=r)
            pygame.draw.line(s, (255, 255, 255), (max(1, r // 2), max(1, h // 4)), (w // 2 - 1, max(1, h // 4)))
            self.sprites[(size, left)] = s
        return s

    def burst(self, w, h, n=70):
        now = time.time()
        for _ in range(n):
            x = w * random.uniform(0.25, 0.75)
            self.parts.append({
                "x": x, "y": h * random.uniform(0.25, 0.45),
                "vx": random.uniform(-260, 260), "vy": random.uniform(-620, -220),
                "a": random.uniform(0, 360), "spin": random.uniform(-540, 540),
                "size": random.choice((6, 7, 8, 9, 10, 12)), "t0": now + random.uniform(0, 0.25),
            })

    @property
    def active(self):
        return bool(self.parts)

    def draw(self, surf, now=None):
        now = time.time() if now is None else now
        alive = []
        for p in self.parts:
            age = now - p["t0"]
            if age < 0:
                alive.append(p)
                continue
            if age > self.LIFE:
                continue
            alive.append(p)
            x = p["x"] + p["vx"] * age * (1 - 0.25 * age / self.LIFE)
            y = p["y"] + p["vy"] * age + 0.5 * 900 * age * age
            a = p["a"] + p["spin"] * age
            spr = pygame.transform.rotozoom(self._sprite(p["size"]), a, 1.0)
            fade = 1.0 if age < self.LIFE * 0.55 else max(0.0, 1 - (age - self.LIFE * 0.55) / (self.LIFE * 0.45))
            spr.set_alpha(int(255 * fade))
            surf.blit(spr, spr.get_rect(center=(int(x), int(y))))
        self.parts = alive


class Window:
    def __init__(self, title="Methyl Wallet", size=None, font_px=None, headless=False, glass="off"):
        if headless:
            os.environ["SDL_VIDEODRIVER"] = "dummy"
        os.environ.setdefault("SDL_VIDEO_CENTERED", "1")
        os.environ.setdefault("SDL_MOUSE_AUTO_CAPTURE", "1")       # drags keep working outside the window
        pygame.init()
        pygame.key.set_repeat(350, 35)
        self.headless = headless
        if size is None:
            size = self.default_size()
        if font_px is None:
            font_px = max(13, min(18, round(size[0] / 80)))
        flags = 0 if headless else (pygame.RESIZABLE | pygame.NOFRAME)
        self.surface = pygame.display.set_mode(size, flags)
        pygame.display.set_caption(title)
        try:
            import warnings
            with warnings.catch_warnings():         # still the supported way to reach the display window
                warnings.simplefilter("ignore", DeprecationWarning)
                self.win = pygame.Window.from_display_module()
            self.win.minimum_size = MIN_SIZE
        except Exception:
            self.win = None
        self._set_icon()
        self.font_path = next((p for p in (pygame.font.match_font(n) for n in FONT_CANDIDATES) if p), None)
        self.display_font_path = next((p for p in (pygame.font.match_font(n, bold=True) for n in DISPLAY_FONTS)
                                       if p), None)
        self._display_fonts = {}
        self.font_px = font_px
        self._load_font()
        self.protected = False
        self.pending = []
        self.closed = False
        self.drag = None             # ("move" | "size", mouse_desktop_start, window_pos_or_size_start)
        self.hover = None            # "min" | "close" | None
        self.confetti = Confetti()
        self.banners = []            # [(title, text, accent rgb, t0)] in-window notifications
        self.glass = "off"
        self.glass_native = False
        self.set_glass(glass)

    @staticmethod
    def default_size():
        """16:9, about 60 % of the screen width, never taller than 75 % of the screen."""
        try:
            dw, dh = pygame.display.get_desktop_sizes()[0]
        except Exception:
            dw, dh = 1920, 1080
        w = min(1280, int(dw * 0.62))
        h = round(w * 9 / 16)
        if h > dh * 0.75:
            h = int(dh * 0.75)
            w = round(h * 16 / 9)
        return max(960, w), max(540, h)

    # ------------------------------------------------------------ font / grid
    def _load_font(self):
        self.font = pygame.font.Font(self.font_path, self.font_px)
        self.cell_w = self.font.size("M")[0]
        self.cell_h = self.font.get_linesize()
        self.glyphs = {}

    def display_font(self, px):
        f = self._display_fonts.get(px)
        if f is None:
            f = pygame.font.Font(self.display_font_path, px)
            if self.display_font_path is None:
                f.set_bold(True)
            self._display_fonts[px] = f
        return f

    @property
    def aspect(self):
        return self.cell_h / self.cell_w

    def size(self):
        w, h = self.surface.get_size()
        return max(40, (w - 2 * MARGIN[0]) // self.cell_w), max(16, (h - 2 * MARGIN[1]) // self.cell_h)

    def cell_rect(self, r, c, rows=1, cols=1):
        return pygame.Rect(MARGIN[0] + c * self.cell_w, MARGIN[1] + r * self.cell_h, cols * self.cell_w,
                           rows * self.cell_h)

    def _has(self, ch):
        try:
            m = self.font.metrics(ch)
            return bool(m) and m[0] is not None
        except Exception:
            return True

    def _fallback(self):
        f = getattr(self, "_fb", None)
        if f is None or f[0] != self.font_px:
            path = next((p for p in (pygame.font.match_font(n) for n in FALLBACK_FONTS) if p), None)
            f = (self.font_px, pygame.font.Font(path, self.font_px))
            self._fb = f
        return f[1]

    def _glyph(self, ch, rgb):
        key = (ch, rgb)
        g = self.glyphs.get(key)
        if g is None:
            # a character the monospace font lacks would show as a box with a question mark
            g = (self.font if self._has(ch) else self._fallback()).render(ch, True, rgb)
            self.glyphs[key] = g
            if len(self.glyphs) > 20000:
                self.glyphs.clear()
        return g

    # ------------------------------------------------------------ drawing
    def draw(self, canvas, bgs=None, chrome=True):
        """canvas: methyl_wallet.term.Canvas. bgs: optional list of (row, col0, col1, rgb) fills.
        chrome: draw the minimise / close buttons and the resize grip."""
        self.surface = pygame.display.get_surface() or self.surface
        s = self.surface
        s.fill(GLASS_BG if self.glass_native else BG)
        cw, chh = self.cell_w, self.cell_h
        ox, oy = MARGIN
        if bgs:
            for r, c0, c1, rgb in bgs:
                pygame.draw.rect(s, rgb, (ox + c0 * cw, oy + r * chh, (c1 - c0) * cw, chh), border_radius=3)
        jobs = []
        default = (230, 230, 230)
        for r in range(canvas.h):
            y = oy + r * chh
            row_ch, row_fg = canvas.ch[r], canvas.fg[r]
            for c in range(canvas.w):
                ch = row_ch[c]
                if ch == " ":
                    continue
                if ch in SHAPES:
                    self._shape(ch, row_fg[c] or default, ox + c * cw, y)
                else:
                    jobs.append((self._glyph(ch, row_fg[c] or default), (ox + c * cw, y)))
        s.blits(jobs, doreturn=False)
        for fn in getattr(canvas, "overlays", ()):
            fn(s, self)
        self.chrome_visible = chrome
        if chrome:
            self._draw_chrome(s)
        if self.banners:
            self._draw_banners(s)
        if self.confetti.active:
            self.confetti.draw(s)
        if self.glass_native:
            self._glass_alpha(s)
        self._follow_drag()                      # latest mouse position right before the frame shows
        if not self.headless:
            pygame.display.flip()

    def _glass_alpha(self, s):
        """Windows reads the 4th byte of each pixel as (premultiplied) alpha. Background stays 0
        (see-through to the blur); colours get alpha from their brightness, so text is solid
        and dark panels are a light frosted tint."""
        try:
            import numpy as np
            px = pygame.surfarray.pixels2d(s)
            v = px.view(np.uint32) if px.dtype != np.uint32 else px
            r = (v >> 16) & 0xFF
            g = (v >> 8) & 0xFF
            b = v & 0xFF
            a = np.minimum(255, np.maximum(np.maximum(r, g), b) * 3).astype(np.uint32)
            v[...] = (v & 0x00FFFFFF) | (a << 24)
            del px, v
        except Exception:
            pass

    # ------------------------------------------------------------ window chrome
    def _buttons(self):
        w = self.surface.get_width()
        bw, bh = 46, MARGIN[1] + self.cell_h + 4
        close = pygame.Rect(w - bw, 0, bw, bh)
        mini = pygame.Rect(w - 2 * bw, 0, bw, bh)
        return mini, close

    def title_zone(self):
        return pygame.Rect(0, 0, self.surface.get_width(), MARGIN[1] + 2 * self.cell_h)

    def _draw_chrome(self, s):
        mini, close = self._buttons()
        for name, r in (("min", mini), ("close", close)):
            if self.hover == name:
                pygame.draw.rect(s, (196, 43, 28) if name == "close" else (52, 48, 58), r)
            col = (235, 235, 235) if self.hover == name else (150, 148, 158)
            cx, cy = r.center
            if name == "min":
                pygame.draw.line(s, col, (cx - 6, cy), (cx + 5, cy), 1)
            else:
                pygame.draw.aaline(s, col, (cx - 5, cy - 5), (cx + 5, cy + 5))
                pygame.draw.aaline(s, col, (cx - 5, cy + 5), (cx + 5, cy - 5))
        w, h = s.get_size()                       # resize grip: three dots, bottom right
        for i in range(3):
            for j in range(i + 1):
                pygame.draw.rect(s, (70, 66, 78), (w - 5 - 4 * (2 - j), h - 5 - 4 * (i - j), 2, 2))

    def _mouse_desktop(self):
        try:
            return pygame.mouse.get_pos(desktop=True)
        except TypeError:                          # older pygame: window-relative is the best we have
            x, y = pygame.mouse.get_pos()
            wx, wy = self.win.position if self.win else (0, 0)
            return x + wx, y + wy

    def minimize(self):
        if self.win:
            self.win.minimize()
        else:
            pygame.display.iconify()

    def _pointer(self, ev):
        """Mouse: buttons, drag-to-move from the top bar, corner resize. Returns a key or None."""
        if self.headless:
            return None
        if ev.type == pygame.MOUSEMOTION:
            if not self.drag:
                mini, close = self._buttons()
                self.hover = "min" if mini.collidepoint(ev.pos) else "close" if close.collidepoint(ev.pos) else None
            self._follow_drag()
            return None
        if ev.type == pygame.WINDOWLEAVE:
            self.hover = None
            return None
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            mini, close = self._buttons()
            w, h = self.surface.get_size()
            if close.collidepoint(ev.pos) or mini.collidepoint(ev.pos):
                self.drag = ("button", "close" if close.collidepoint(ev.pos) else "min", None)
            elif ev.pos[0] >= w - GRIP and ev.pos[1] >= h - GRIP and self.win:
                self.drag = ("size", self._mouse_desktop(), self.win.size)
            elif self.title_zone().collidepoint(ev.pos) and self.win:
                self.drag = ("move", self._mouse_desktop(), self.win.position)
            return None
        if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
            d, self.drag = self.drag, None
            if d and d[0] == "button":
                mini, close = self._buttons()
                if d[1] == "close" and close.collidepoint(ev.pos):
                    self.closed = True
                    return "quit"
                if d[1] == "min" and mini.collidepoint(ev.pos):
                    self.hover = None
                    self.minimize()
            return None
        return None

    def _follow_drag(self):
        if not self.drag or self.drag[0] not in ("move", "size") or not self.win:
            return
        kind, m0, start = self.drag
        mx, my = self._mouse_desktop()
        dx, dy = mx - m0[0], my - m0[1]
        if kind == "move":
            self.win.position = (start[0] + dx, start[1] + dy)
        else:
            nw, nh = max(MIN_SIZE[0], start[0] + dx), max(MIN_SIZE[1], start[1] + dy)
            if (nw, nh) != tuple(self.win.size):
                self.win.size = (nw, nh)
                self.surface = pygame.display.get_surface() or self.surface

    # ------------------------------------------------------------ glass
    def set_glass(self, level):
        """'off' | 'frost' | 'clear'. Returns True if the native blur is active."""
        level = "glass" if level == "clear" else level           # 0.4 "clear ice" -> glassy ice
        level = level if level in GLASS_LEVELS else "off"
        self.glass = level
        self.glass_native = False
        if self.headless:
            return False
        style = GLASS_LEVELS[level]
        if os.name == "nt":
            try:
                hwnd = pygame.display.get_wm_info()["window"]
                self.glass_native = _win_glass(hwnd, style)
            except Exception:
                self.glass_native = False
        if self.win is not None:
            try:                                     # without a compositor blur: plain translucency
                self.win.opacity = 1.0 if (style is None or self.glass_native) else style[3]
            except Exception:
                pass
        return self.glass_native

    def _shape(self, ch, rgb, x, y):
        s, cw, chh = self.surface, self.cell_w, self.cell_h
        mx, my = x + cw // 2, y + chh // 2
        if ch == "█":
            s.fill(rgb, (x, y, cw, chh))
        elif ch == "▀":
            s.fill(rgb, (x, y, cw, chh // 2))
        elif ch == "▄":
            s.fill(rgb, (x, y + chh // 2, cw, chh - chh // 2))
        elif ch == "▌":
            s.fill(rgb, (x, y, cw // 2, chh))
        elif ch == "▐":
            s.fill(rgb, (x + cw // 2, y, cw - cw // 2, chh))
        elif ch == "━":
            s.fill(rgb, (x, my - 1, cw, 3))
        elif ch == "─":
            s.fill(rgb, (x, my, cw, 1))
        elif ch == "│":
            s.fill(rgb, (mx, y, 1, chh))
        elif ch in "▶◀⇢":                        # pointer / arrow triangles (missing in Consolas & Cascadia)
            hh = max(3, int(chh * 0.30))
            w2 = max(3, int(cw * 0.55))
            x1 = x + (cw - w2) // 2
            if ch == "◀":
                pts = [(x1 + w2, my - hh), (x1 + w2, my + hh), (x1, my)]
            else:
                pts = [(x1, my - hh), (x1, my + hh), (x1 + w2, my)]
            pygame.draw.polygon(s, rgb, pts)
        elif ch in "←→↑↓":                       # thin arrows: shaft + head
            hw = max(2, int(cw * 0.30))
            if ch in "←→":
                x1, x2 = x + 1, x + cw - 2
                pygame.draw.line(s, rgb, (x1, my), (x2, my), 1)
                tip, back = (x1, x1 + hw) if ch == "←" else (x2, x2 - hw)
                pygame.draw.polygon(s, rgb, [(tip, my), (back, my - hw), (back, my + hw)])
            else:
                y1, y2 = y + chh // 5, y + chh - chh // 5
                pygame.draw.line(s, rgb, (mx, y1), (mx, y2), 1)
                tip, back = (y1, y1 + hw) if ch == "↑" else (y2, y2 - hw)
                pygame.draw.polygon(s, rgb, [(mx, tip), (mx - hw, back), (mx + hw, back)])
        elif ch == "✓":
            pygame.draw.lines(s, rgb, False, [(x + cw * 0.15, my), (x + cw * 0.42, my + chh * 0.22),
                                              (x + cw * 0.88, my - chh * 0.28)], 2)
        elif ch in "●•":
            r = max(2, int(min(cw, chh) * (0.32 if ch == "●" else 0.18)))
            pygame.draw.circle(s, rgb, (mx, my), r)
        else:                                    # rounded corners: quarter ellipse between the two edges
            rx, ry = cw - cw // 2, chh // 2
            if ch == "╭":
                pygame.draw.arc(s, rgb, (mx, my, 2 * rx, 2 * ry), 1.5708, 3.1416)
            elif ch == "╮":
                pygame.draw.arc(s, rgb, (mx - 2 * rx, my, 2 * rx, 2 * ry), 0, 1.5708)
            elif ch == "╰":
                pygame.draw.arc(s, rgb, (mx, my - 2 * ry, 2 * rx, 2 * ry), 3.1416, 4.7124)
            elif ch == "╯":
                pygame.draw.arc(s, rgb, (mx - 2 * rx, my - 2 * ry, 2 * rx, 2 * ry), 4.7124, 6.2832)

    def screenshot(self, path):
        pygame.image.save(self.surface, path)

    BANNER_SEC = 6.0

    def banner(self, title, text, accent=(120, 220, 150)):
        self.banners.append((title, text, accent, time.time()))
        self.banners = self.banners[-3:]

    def _draw_banners(self, s):
        """Cards sliding in at the top right, fading after a few seconds."""
        now = time.time()
        self.banners = [b for b in self.banners if now - b[3] < self.BANNER_SEC]
        w = s.get_width()
        f1 = self.display_font(max(14, self.font_px + 1))
        f2 = self.font
        y = MARGIN[1] + 2 * self.cell_h + 8
        for title, text, accent, t0 in self.banners:
            age = now - t0
            slide = min(1.0, age / 0.25)
            fade = 1.0 if age < self.BANNER_SEC - 0.8 else max(0.0, (self.BANNER_SEC - age) / 0.8)
            t1 = f1.render(title, True, (245, 245, 245))
            t2 = f2.render(text[:70], True, (175, 172, 184))
            cw = max(t1.get_width(), t2.get_width()) + 34
            ch = t1.get_height() + t2.get_height() + 20
            card = pygame.Surface((cw, ch), pygame.SRCALPHA)
            pygame.draw.rect(card, (30, 27, 35, 240), card.get_rect(), border_radius=10)
            pygame.draw.rect(card, (*accent, 255), (0, 0, 5, ch), border_top_left_radius=10,
                             border_bottom_left_radius=10)
            card.blit(t1, (18, 8))
            card.blit(t2, (18, 12 + t1.get_height()))
            card.set_alpha(int(255 * fade))
            x = w - cw - 18 + int((1 - slide) * (cw + 30))
            s.blit(card, (x, y))
            y += ch + 8

    def burst(self):
        w, h = self.surface.get_size()
        self.confetti.burst(w, h)

    # ------------------------------------------------------------ protection
    def set_protected(self, on: bool):
        if on == self.protected or self.headless or os.name != "nt":
            self.protected = on
            return
        try:
            hwnd = pygame.display.get_wm_info()["window"]
            ok = ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR if on else WDA_NONE)
            self.protected = on if ok else False
        except Exception:
            self.protected = False

    # ------------------------------------------------------------ input
    def read_key(self, timeout=0.05):
        end = time.time() + timeout
        while True:
            if self.pending:
                return self.pending.pop(0)
            for ev in pygame.event.get():
                k = self._map(ev)
                if k is not None:
                    self.pending.append(k)
            self._follow_drag()                  # smooth move even between motion events
            if self.pending:
                return self.pending.pop(0)
            if time.time() >= end:
                return None
            time.sleep(0.005)

    def _map(self, ev):
        if ev.type == pygame.QUIT:
            self.closed = True
            return "quit"
        if ev.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.WINDOWLEAVE):
            return self._pointer(ev)
        if ev.type != pygame.KEYDOWN:
            return None
        ctrl = ev.mod & pygame.KMOD_CTRL
        k = ev.key
        names = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left", pygame.K_RIGHT: "right",
                 pygame.K_RETURN: "enter", pygame.K_KP_ENTER: "enter", pygame.K_ESCAPE: "esc",
                 pygame.K_BACKSPACE: "backspace", pygame.K_TAB: "tab", pygame.K_DELETE: "delete",
                 pygame.K_HOME: "home", pygame.K_END: "end", pygame.K_PAGEUP: "pgup", pygame.K_PAGEDOWN: "pgdn"}
        if ctrl:
            if k in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS):
                self.zoom(+2)
                return None
            if k in (pygame.K_MINUS, pygame.K_KP_MINUS):
                self.zoom(-2)
                return None
            if k in (pygame.K_0, pygame.K_KP0):
                self.font_px = 18
                self._load_font()
                return None
            if k == pygame.K_v:
                return "ctrl-v"
            if k == pygame.K_c:
                return "ctrl-c"
            return None
        if k in names:
            return names[k]
        if ev.unicode and ev.unicode.isprintable():
            return ev.unicode
        return None

    def zoom(self, d):
        self.font_px = max(10, min(40, self.font_px + d))
        self._load_font()

    # ------------------------------------------------------------ clipboard
    @staticmethod
    def copy(text):
        try:
            pygame.scrap.init()
            pygame.scrap.put_text(text)
            return True
        except Exception:
            from .term import copy_to_clipboard
            return copy_to_clipboard(text)

    @staticmethod
    def paste():
        try:
            pygame.scrap.init()
            t = pygame.scrap.get_text()
            if t:
                return t
        except Exception:
            pass
        from .term import clipboard_text
        return clipboard_text()

    def close(self):
        self.set_protected(False)
        pygame.quit()

    def _set_icon(self):
        import sys
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(base, "assets", "icon_32.png")
        if os.path.isfile(path):
            try:
                pygame.display.set_icon(pygame.image.load(path))
                return
            except pygame.error:
                pass
        icon = pygame.Surface((32, 32), pygame.SRCALPHA)        # fallback: drawn capsule
        pygame.draw.rect(icon, (225, 30, 45), (2, 9, 15, 14), border_top_left_radius=7, border_bottom_left_radius=7)
        pygame.draw.rect(icon, (240, 240, 232), (16, 9, 14, 14), border_top_right_radius=7, border_bottom_right_radius=7)
        pygame.display.set_icon(icon)

