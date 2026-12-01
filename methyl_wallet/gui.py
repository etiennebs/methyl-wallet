"""Methyl Wallet's own window: draws the character grid with pygame.

* resizable - the grid (cols x rows) follows the window size
* Ctrl + / Ctrl - / Ctrl 0 zoom the font
* screenshot protection: while a sensitive screen is shown, Windows'
  SetWindowDisplayAffinity(WDA_MONITOR) makes this window appear black in
  screenshots, screen recordings and screen sharing
* same key names as the terminal backend ('up', 'enter', 'esc', 'ctrl-v', chars)
"""
import ctypes
import os
import time

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

BG = (13, 11, 15)
MARGIN = (14, 8)                 # px left/right, top/bottom around the character grid
# characters drawn as shapes (seamless blocks, connected lines, rounded corners)
SHAPES = set("█▀▄▌▐━─│╭╮╰╯")
WDA_NONE, WDA_MONITOR = 0x0, 0x1
FONT_CANDIDATES = ["cascadiamono", "cascadiacode", "consolas", "lucidaconsole", "couriernew"]


class Window:
    def __init__(self, title="Methyl Wallet", size=None, font_px=None, headless=False):
        if headless:
            os.environ["SDL_VIDEODRIVER"] = "dummy"
        os.environ.setdefault("SDL_VIDEO_CENTERED", "1")
        pygame.init()
        pygame.key.set_repeat(350, 35)
        self.headless = headless
        if size is None:
            size = self.default_size()
        if font_px is None:
            font_px = max(13, min(18, round(size[0] / 80)))
        flags = 0 if headless else pygame.RESIZABLE
        self.surface = pygame.display.set_mode(size, flags)
        pygame.display.set_caption(title)
        self._set_icon()
        self.font_path = next((p for p in (pygame.font.match_font(n) for n in FONT_CANDIDATES) if p), None)
        self.font_px = font_px
        self._load_font()
        self.protected = False
        self.pending = []
        self.closed = False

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

    @property
    def aspect(self):
        return self.cell_h / self.cell_w

    def size(self):
        w, h = self.surface.get_size()
        return max(40, (w - 2 * MARGIN[0]) // self.cell_w), max(16, (h - 2 * MARGIN[1]) // self.cell_h)

    def _glyph(self, ch, rgb):
        key = (ch, rgb)
        g = self.glyphs.get(key)
        if g is None:
            g = self.font.render(ch, True, rgb)
            self.glyphs[key] = g
            if len(self.glyphs) > 20000:
                self.glyphs.clear()
        return g

    # ------------------------------------------------------------ drawing
    def draw(self, canvas, bgs=None):
        """canvas: methyl_wallet.term.Canvas. bgs: optional list of (row, col0, col1, rgb) fills."""
        s = self.surface
        s.fill(BG)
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
        if not self.headless:
            pygame.display.flip()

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
            if self.pending:
                return self.pending.pop(0)
            if time.time() >= end:
                return None
            time.sleep(0.005)

    def _map(self, ev):
        if ev.type == pygame.QUIT:
            self.closed = True
            return "quit"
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
