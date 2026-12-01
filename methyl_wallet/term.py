"""Tiny terminal toolkit: canvas with 24-bit colour, boxes, keyboard input.

Windows uses msvcrt; other systems fall back to termios. Output goes to the
alternate screen buffer, so the user's terminal is restored on exit.
"""
import os
import shutil
import sys
import time

if os.name == "nt":
    import msvcrt
else:
    import select
    import termios
    import tty

# --------------------------------------------------------------- theme
RED = (230, 38, 55)
DARKRED = (120, 18, 30)
WHITE = (240, 240, 235)
GREY = (125, 125, 140)
DIM = (75, 75, 90)
CYAN = (70, 220, 240)
GREEN = (90, 230, 120)
YELLOW = (250, 210, 60)
BLUE = (70, 120, 255)

BOX = {"tl": "╭", "tr": "╮", "bl": "╰", "br": "╯", "h": "─", "v": "│"}


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.ch = [[" "] * w for _ in range(h)]
        self.fg = [[None] * w for _ in range(h)]
        self.bgs = []                      # (row, col0, col1, rgb) background fills (window UI)
        self.overlays = []                 # callables(surface, window): pixel drawing after the grid

    def fill(self, r, c0, c1, rgb):
        if 0 <= r < self.h:
            self.bgs.append((r, max(0, c0), min(self.w, c1), rgb))

    def put(self, r, c, text, fg=WHITE):
        if not 0 <= r < self.h:
            return
        for i, ch in enumerate(text):
            x = c + i
            if 0 <= x < self.w:
                self.ch[r][x] = ch
                self.fg[r][x] = fg

    def center(self, r, text, fg=WHITE, c0=0, width=None):
        width = self.w if width is None else width
        self.put(r, c0 + max(0, (width - len(text)) // 2), text, fg)

    def box(self, r, c, h, w, title="", fg=DIM, title_fg=RED):
        self.put(r, c, BOX["tl"] + BOX["h"] * (w - 2) + BOX["tr"], fg)
        for i in range(1, h - 1):
            self.put(r + i, c, BOX["v"], fg)
            self.put(r + i, c + w - 1, BOX["v"], fg)
        self.put(r + h - 1, c, BOX["bl"] + BOX["h"] * (w - 2) + BOX["br"], fg)
        if title:
            self.put(r, c + 2, f" {title} ", title_fg)

    def hline(self, r, c0, c1, fg=DIM, ch="─"):
        self.put(r, c0, ch * max(0, c1 - c0), fg)

    def grid(self, r, c, grid):
        """Blit a list of rows of (char, rgb) / None."""
        for i, row in enumerate(grid):
            for j, cell in enumerate(row):
                if cell is not None:
                    self.put(r + i, c + j, cell[0], cell[1])

    def render(self):
        out = ["\x1b[?2026h\x1b[H"]
        for r in range(self.h):
            last = -1
            for ch, fg in zip(self.ch[r], self.fg[r]):
                if ch != " " and fg != last:
                    out.append("\x1b[38;2;%d;%d;%dm" % fg if fg else "\x1b[39m")
                    last = fg
                out.append(ch)
            if r < self.h - 1:
                out.append("\n")
        out.append("\x1b[0m\x1b[?2026l")
        return "".join(out)


class Terminal:
    def __enter__(self):
        if os.name == "nt":
            os.system("")
        else:
            self._old = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        sys.stdout.flush()
        return self

    def __exit__(self, *exc):
        sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        if os.name != "nt":
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self._old)

    @staticmethod
    def size():
        c, r = shutil.get_terminal_size((120, 40))
        return max(80, c), max(28, r - 1)

    @staticmethod
    def draw(canvas):
        sys.stdout.write(canvas.render())
        sys.stdout.flush()


_WIN_KEYS = {"H": "up", "P": "down", "K": "left", "M": "right", "G": "home", "O": "end",
             "S": "delete", "I": "pgup", "Q": "pgdn"}


def read_key(timeout=0.1):
    """Return a key name ('up', 'enter', 'esc', 'backspace', 'tab', ...) or a character, or None."""
    end = time.time() + timeout
    if os.name == "nt":
        while time.time() < end:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):
                    return _WIN_KEYS.get(msvcrt.getwch(), None)
                return {"\r": "enter", "\x1b": "esc", "\x08": "backspace", "\t": "tab",
                        "\x03": "ctrl-c", "\x16": "ctrl-v"}.get(ch, ch)
            time.sleep(0.01)
        return None
    r, _, _ = select.select([sys.stdin], [], [], timeout)
    if not r:
        return None
    ch = sys.stdin.read(1)
    if ch == "\x1b":
        r, _, _ = select.select([sys.stdin], [], [], 0.02)
        if r and sys.stdin.read(1) == "[":
            return {"A": "up", "B": "down", "C": "right", "D": "left"}.get(sys.stdin.read(1))
        return "esc"
    return {"\n": "enter", "\x7f": "backspace", "\t": "tab", "\x03": "ctrl-c"}.get(ch, ch)


def clipboard_text():
    """Paste support for long addresses (Windows: via tkinter, which ships with Python)."""
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        txt = root.clipboard_get()
        root.destroy()
        return txt
    except Exception:
        return ""


def copy_to_clipboard(text):
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:
        return False
