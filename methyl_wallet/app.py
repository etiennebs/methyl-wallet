"""Methyl Wallet - terminal application.

Phase 1: vault, receive, addresses, balances, settings, restore scan,
integrity-sealed forward policy.
Phase 2: BTC/LTC payment monitor + reports, send, auto-forward (chainmon.py, ui_send.py).
Phase 3: SOL + USDC-SPL monitor, send, auto-forward, gas tank (solchain.py).
Phase 4: ETH + USDC-ERC20 monitor, send, auto-forward, staged gas-tank top-ups (ethchain.py).
"""
import json
import os
import random
import sys
import threading
import time

import segno

from . import balances, derive, payreq, recovery, sound, term, vault
from . import look
from .net import EXPLORERS, Http
from .prices import SOURCE as PRICE_SOURCE, Prices
from .store import GAP_LIMIT, AddressRec, Store, StoreLocked, seal_key, to_units
from .term import (BLUE, CYAN, DIM, GREEN, GREY, RED, WHITE, YELLOW, Canvas)
from .validate import validate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if getattr(sys, "frozen", False):
    # installed build: Program Files is read-only -> keep wallet data per user in %APPDATA%
    DATA = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Methyl Wallet", "data")
else:
    DATA = os.path.join(ROOT, "data")                 # running from source
CONFIG = os.path.join(DATA, "config.json")
MAINNET_ENABLED = False          # build-wide override; normally the testnet checklist unlocks mainnet

ASSET_INFO = {
    "BTC": ("Bitcoin", (247, 147, 26)),
    "LTC": ("Litecoin", (191, 191, 191)),
    "ETH": ("Ethereum", (130, 140, 255)),
    "USDC-ETH": ("USDC on Ethereum", (39, 117, 202)),
    "SOL": ("Solana", (153, 69, 255)),
    "USDC-SOL": ("USDC on Solana", (39, 117, 202)),
}
REFRESH_SEC = 20                 # how often the chains are checked (notifications arrive within this)
FRAME_SEC = 1 / 60
STALE_SEC = 3 * REFRESH_SEC + 30


def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"network": "test"}


def save_config(cfg):
    vault.atomic_write(CONFIG, json.dumps(cfg, indent=2))


def qr_rows(text):
    """QR code as half-block rows (light modules drawn, dark = terminal background)."""
    q = segno.make(text, error="m")
    m = [[not bool(v) for v in row] for row in q.matrix_iter(scale=1, border=2)]
    if len(m) % 2:
        m.append([True] * len(m[0]))
    rows = []
    for y in range(0, len(m), 2):
        line = ""
        for top, bot in zip(m[y], m[y + 1]):
            line += "█" if top and bot else "▀" if top else "▄" if bot else " "
        rows.append(line)
    return rows


def qr_overlay(text, row, col, rows, cols):
    """QR as crisp pixels on a rounded light card, a tiny capsule in the middle (error level H
    keeps it scannable)."""
    q = segno.make(text, error="h")
    m = [[bool(v) for v in r] for r in q.matrix_iter(scale=1, border=0)]
    n = len(m)

    def draw(surf, win):
        import pygame
        box = win.cell_rect(row, col, rows=rows, cols=cols)
        side = min(box.w, box.h)
        pad = max(6, side // 14)
        mod = max(1, (side - 2 * pad) // n)
        size = mod * n + 2 * pad
        x0 = box.x + (box.w - size) // 2
        y0 = box.y + (box.h - size) // 2
        pygame.draw.rect(surf, (236, 234, 228), (x0, y0, size, size), border_radius=max(4, pad))
        ink = (22, 20, 26)
        for yy, r in enumerate(m):
            for xx, v in enumerate(r):
                if v:
                    surf.fill(ink, (x0 + pad + xx * mod, y0 + pad + yy * mod, mod, mod))
        cw, ch = mod * 7, mod * 3                         # capsule logo, centred
        cx, cy = x0 + size // 2 - cw // 2, y0 + size // 2 - ch // 2
        pygame.draw.rect(surf, (236, 234, 228), (cx - mod, cy - mod, cw + 2 * mod, ch + 2 * mod), border_radius=mod * 2)
        pygame.draw.rect(surf, look.RED, (cx, cy, cw // 2 + 1, ch), border_top_left_radius=ch // 2,
                         border_bottom_left_radius=ch // 2)
        pygame.draw.rect(surf, (200, 198, 192), (cx + cw // 2, cy, cw - cw // 2, ch), border_top_right_radius=ch // 2,
                         border_bottom_right_radius=ch // 2)
    return draw


def short(a, n=10):
    return a if len(a) <= 2 * n + 1 else a[:n] + "…" + a[-n:]


def fiat(x, cur="€"):
    return "-" if x is None else f"{cur}{x:,.2f}"


# =============================================================== screens
class Screen:
    app = None
    hint = ""

    def draw(self, cv, r0, h):
        pass

    def key(self, k):
        pass


class Message(Screen):
    def __init__(self, title, lines, then, color=WHITE):
        self.title, self.lines, self.then, self.color = title, lines, then, color
        self.hint = "[Enter] continue"

    def draw(self, cv, r0, h):
        w = min(cv.w - 4, max(60, max(len(x) for x in self.lines) + 6))
        c0 = (cv.w - w) // 2
        cv.box(r0 + 2, c0, len(self.lines) + 4, w, self.title, DIM, self.color)
        for i, ln in enumerate(self.lines):
            cv.put(r0 + 4 + i, c0 + 3, ln, WHITE)

    def key(self, k):
        if k in ("enter", "esc", " "):
            self.app.goto(self.then() if callable(self.then) else self.then)


class Prompt(Screen):
    """Single-line input. validator(text) -> (ok, value, message).
    A message starting with 'WARN:' needs a second Enter to accept."""

    def __init__(self, title, label, on_ok, on_cancel=None, mask=False, validator=None,
                 info=(), initial="", picks=None):
        self.title, self.label, self.on_ok, self.on_cancel = title, label, on_ok, on_cancel
        self.mask, self.validator, self.info = mask, validator, list(info)
        self.text = initial
        self.err = ""
        self.warned_for = None
        self.picks = picks or []          # [(name, address)] from the address book: [Tab] opens them
        self.hint = "[Enter] ok   [Esc] back   [Ctrl+V] paste" + ("   [Tab] address book" if self.picks else "")

    def draw(self, cv, r0, h):
        w = min(cv.w - 4, 100)
        c0 = (cv.w - w) // 2
        hh = 9 + len(self.info)
        cv.box(r0 + 2, c0, hh, w, self.title, DIM, RED)
        for i, ln in enumerate(self.info):
            cv.put(r0 + 4 + i, c0 + 3, ln, GREY)
        y = r0 + 4 + len(self.info) + (1 if self.info else 0)
        cv.put(y, c0 + 3, self.label, WHITE)
        shown = "•" * len(self.text) if self.mask else self.text
        shown = shown[-(w - 8):]
        cv.put(y + 1, c0 + 3, "> " + shown + ("█" if int(time.time() * 2) % 2 else " "), CYAN)
        if self.err:
            cv.put(y + 3, c0 + 3, self.err[: w - 6], YELLOW)
        name = Screen.app.store.contact_name(self.text.strip()) if self.text.strip() and Screen.app.store else None
        if name and not self.err:
            cv.put(y + 3, c0 + 3, f"address book: {name}", GREEN)

    def _pick(self):
        app = Screen.app

        def use(addr):
            self.text, self.err, self.warned_for = addr, "", None
            app.goto(self)
        items = [(n, lambda a=a: use(a), short(a, 10)) for n, a in self.picks]
        app.goto(Menu("ADDRESS BOOK", items, lambda: app.goto(self)))

    def key(self, k):
        if k == "tab" and self.picks:
            self._pick()
            return
        if k == "enter":
            if self.validator:
                ok, val, msg = self.validator(self.text)
                if not ok:
                    self.err = msg
                    return
                if msg.startswith("WARN:") and self.warned_for != self.text:
                    self.warned_for = self.text
                    self.err = msg[5:].strip() + "   - press Enter again to accept"
                    return
            else:
                val = self.text
            self.on_ok(val)
        elif k == "esc":
            if self.on_cancel:
                self.on_cancel()
        elif k == "backspace":
            self.text = self.text[:-1]
            self.err = ""
        elif k == "ctrl-v":
            self.text += Screen.app.paste().strip()
        elif isinstance(k, str) and len(k) == 1 and k.isprintable():
            self.text += k
            self.err = ""


class Menu(Screen):
    """Vertical list of (label, callback, detail)."""

    def __init__(self, title, items, on_back, info=()):
        self.title, self.items, self.on_back, self.info = title, items, on_back, list(info)
        self.sel = 0
        self.hint = "[↑↓] choose   [Enter] select   [Esc] back"

    def draw(self, cv, r0, h):
        w = min(cv.w - 4, 96)
        c0 = (cv.w - w) // 2
        cv.box(r0 + 1, c0, len(self.items) + 4 + len(self.info), w, self.title, DIM, RED)
        for i, ln in enumerate(self.info):
            cv.put(r0 + 3 + i, c0 + 3, ln, GREY)
        y0 = r0 + 3 + len(self.info)
        for i, it in enumerate(self.items):
            label, detail = it[0], (it[2] if len(it) > 2 else "")
            cyc = len(it) > 3 and it[3] is not None
            sel = i == self.sel
            cv.put(y0 + i, c0 + 3, ("▶ " if sel else "  ") + label, RED if sel else WHITE)
            if detail:
                if cyc and sel:                             # ←/→ changes this value directly
                    txt = str(detail)[: w - 46]
                    cv.put(y0 + i, c0 + 36, "◀", RED)
                    cv.put(y0 + i, c0 + 38, txt, CYAN)
                    cv.put(y0 + i, c0 + 39 + len(txt), "▶", RED)
                else:
                    cv.put(y0 + i, c0 + 36, str(detail)[: w - 40], CYAN if sel else GREY)
        if any(len(it) > 3 and it[3] is not None for it in self.items):
            self.hint = "[↑↓] choose   [←→] change   [Enter] select   [Esc] back"
        if getattr(self, "note", ""):
            cv.put(r0 + len(self.items) + 6 + len(self.info), c0 + 3, self.note[: w - 6], CYAN)

    def key(self, k):
        if k == "up":
            self.sel = (self.sel - 1) % len(self.items)
        elif k == "down":
            self.sel = (self.sel + 1) % len(self.items)
        elif k in ("left", "right"):
            it = self.items[self.sel]
            if len(it) > 3 and it[3] is not None:
                it[3](-1 if k == "left" else 1)
        elif k == "enter":
            self.items[self.sel][1]()
        elif k == "esc" and self.on_back:
            self.on_back()


class Delegate(Screen):
    """Screen that shows an inner (changing) prompt."""
    inner = None

    @property
    def hint(self):
        return self.inner.hint

    def draw(self, cv, r0, h):
        self.inner.draw(cv, r0, h)

    def key(self, k):
        self.inner.key(k)


# ---------------------------------------------------------------- setup
class Welcome(Menu):
    def __init__(self):
        super().__init__("WELCOME", [
            ("Create a new wallet", lambda: self.app.goto(ShowSeed(derive.new_mnemonic()))),
            ("Restore from 12/24 words", lambda: self.app.goto(RestoreWords())),
            ("Quit", lambda: self.app.quit()),
        ], None, info=["No wallet found on this network. Everything stays on this PC."])


class RestoreWords(Delegate):
    sensitive = True                       # typed words are hidden from screenshots

    def __init__(self, initial=""):
        self.inner = Prompt("RESTORE", "Enter your recovery words, separated by spaces:", self._ok,
                            lambda: self.app.goto(Welcome()), initial=initial,
                            validator=lambda t: (derive.is_valid_mnemonic(t.lower()), t,
                                                 "not a valid BIP39 phrase (check words and order)"))

    def _ok(self, words):
        words = " ".join(words.split()).lower()
        self.app.goto(SetPassword(words, restored=True,
                                  back=lambda: self.app.goto(RestoreWords(words))))


class ShowSeed(Screen):
    sensitive = True                       # window turns black in screenshots / screen sharing

    def __init__(self, words):
        self.words = words.split()
        self.hint = "[Enter] I wrote them down   [Esc] cancel setup"

    def draw(self, cv, r0, h):
        w = min(cv.w - 4, 88)
        c0 = (cv.w - w) // 2
        cv.box(r0 + 1, c0, 17, w, "YOUR RECOVERY PHRASE", DIM, RED)
        cv.put(r0 + 3, c0 + 3, "Write these 24 words on paper, in order. They ARE your money:", WHITE)
        cv.put(r0 + 4, c0 + 3, "anyone with them can take everything; without them a lost PC = lost funds.", GREY)
        colw = (w - 8) // 3
        for i, wd in enumerate(self.words):
            col, row = divmod(i, 8)
            x = c0 + 5 + col * colw
            cv.put(r0 + 6 + row, x, f"{i + 1:>2}", DIM)
            cv.put(r0 + 6 + row, x + 4, wd, WHITE)
        cv.put(r0 + 15, c0 + 3, "Screenshots of this window come out black. Never photograph these words."[: w - 6], RED)

    def key(self, k):
        if k == "enter":
            self.app.goto(VerifySeed(self.words))
        elif k == "esc":
            self.app.goto(Welcome())


class VerifySeed(Delegate):
    N_CHECK = 4
    sensitive = True

    def __init__(self, words):
        self.words = words
        self.ask = sorted(random.sample(range(len(words)), self.N_CHECK))
        self.step = 0
        self.inner = self._make()

    def _make(self):
        n = self.ask[self.step]
        return Prompt("CHECK YOUR BACKUP", f"Type word #{n + 1}  ({self.step + 1}/{self.N_CHECK}):", self._ok,
                      lambda: self.app.goto(ShowSeed(" ".join(self.words))),
                      validator=lambda t: (t.strip().lower() == self.words[n], t,
                                           "that is not the right word - [Esc] shows the words again"))

    def _ok(self, _):
        self.step += 1
        if self.step == len(self.ask):
            self.app.goto(SetPassword(" ".join(self.words),
                                      back=lambda: self.app.goto(ShowSeed(" ".join(self.words)))))
        else:
            self.inner = self._make()


class SetPassword(Delegate):
    """Esc steps back: on 'repeat' -> edit the first password (pre-filled);
    on the first password -> back to the words. Setup is never silently thrown away."""

    def __init__(self, words, restored=False, back=None):
        self.words, self.restored, self.back = words, restored, back
        self.first = ""
        self._ask_first()

    def _ask_first(self):
        self.inner = Prompt("SET PASSWORD",
                            f"Password (min {vault.MIN_PASSWORD_LEN} characters) - encrypts the seed on this PC:",
                            self._got1, self._back_out, mask=True, initial=self.first,
                            validator=lambda t: (len(t) >= vault.MIN_PASSWORD_LEN, t, "too short"),
                            info=["[Esc] goes back one step."])

    def _back_out(self):
        if self.back:
            self.back()
        else:
            self.app.goto(Welcome())

    def _got1(self, pw):
        self.first = pw
        self.inner = Prompt("SET PASSWORD", "Repeat the password:", self._got2, self._ask_first, mask=True,
                            validator=lambda t: (t == self.first, t,
                                                 "does not match - type it again, or [Esc] to edit the first one"),
                            info=["[Esc] edits the first password."])

    def _got2(self, pw):
        self.app.goto(Message("WORKING", ["Encrypting the vault (scrypt, ~1 s)…"], lambda: Dashboard()))
        self.app.redraw()
        try:
            vault.create(self.app.vault_path, self.words, pw)
        except vault.VaultError as e:
            self.app.goto(Message("ERROR", [str(e)], Welcome(), YELLOW))
            return
        self.app.unlocked(self.words, restored=self.restored)


class Unlock(Delegate):
    def __init__(self):
        self.fails = 0
        self.inner = Prompt("UNLOCK", "Password:", self._try, lambda: self.app.quit(), mask=True,
                            info=["Methyl Wallet is locked."])

    def _try(self, pw):
        try:
            words = vault.unlock(self.app.vault_path, pw)
        except vault.WrongPassword:
            self.fails += 1
            time.sleep(min(8, 2 ** self.fails / 4))
            self.inner.text, self.inner.err = "", f"wrong password or damaged vault ({self.fails})"
            return
        except vault.VaultError as e:
            self.inner.err = str(e)
            return
        self.app.unlocked(words)


class IntegrityReview(Screen):
    """Shown when the forward policy / address list is not covered by a valid seal."""

    def __init__(self, foreign, missing_seal):
        self.foreign, self.missing_seal = foreign, missing_seal
        self.hint = "[A] I checked everything - approve & seal   [Esc] continue with auto-forward disabled"

    def draw(self, cv, r0, h):
        app = self.app
        s = app.store
        cv.box(r0, 1, h, cv.w - 2, "INTEGRITY CHECK FAILED" if not self.missing_seal else "REVIEW WALLET DATA", DIM, YELLOW)
        y = r0 + 2
        msg = ("wallet.json has no integrity seal yet (created by an older version)." if self.missing_seal else
               "wallet.json was changed while the wallet was locked (or by another program).")
        cv.put(y, 4, msg, YELLOW)
        cv.put(y + 1, 4, "Auto-forward stays OFF until you confirm that these forward targets are yours:", WHITE)
        y += 3
        cv.put(y, 4, "default forward targets", DIM)
        for i, a in enumerate(derive.ASSETS):
            cv.put(y + 1 + i, 6, f"{a:<10}", GREY)
            cv.put(y + 1 + i, 17, s.settings["default_forward"].get(a) or "not set", WHITE)
        y += 8
        cv.put(y, 4, f"auto-forward: {'ON' if s.settings['autoforward'] else 'OFF'}   "
                     f"fee cap: {s.settings['fee_cap_pct']} %", GREY)
        y += 2
        cv.put(y, 4, "addresses with their own forward target", DIM)
        own = [a for a in s.addresses if a.forward_to]
        for i, a in enumerate(own[: max(0, h - (y - r0) - 8)]):
            cv.put(y + 1 + i, 6, f"{a.asset:<10}#{a.index:<5}{short(a.address, 12)}  →  {a.forward_to}", WHITE)
        if not own:
            cv.put(y + 1, 6, "none", GREY)
        if self.foreign:
            yy = r0 + h - 3 - min(3, len(self.foreign))
            cv.put(yy, 4, f"{len(self.foreign)} address(es) do NOT belong to your seed - they are marked FOREIGN, never use them:", RED)
            for i, a in enumerate(self.foreign[:3]):
                cv.put(yy + 1 + i, 6, f"{a.asset} #{a.index} {a.address}", RED)

    def key(self, k):
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if k == "a" and not self.foreign:
            self.app.store.approve_and_seal()
            self.app.integrity_ok = True
            self.app.goto(Dashboard())
        elif k == "a":
            self.app.goto(Message("CANNOT APPROVE", ["Foreign addresses were found in wallet.json.",
                                                    "Remove data/<network>/wallet.json and restore from your words",
                                                    "(the restore scan finds all your real addresses)."],
                                  Dashboard(), RED))
        elif k == "esc":
            self.app.goto(Dashboard())


class RestoreScan(Screen):
    hint = "scanning the blockchains for addresses this seed used before…"

    def __init__(self):
        self.msg = "starting"
        self.done = None
        self.started = False

    def draw(self, cv, r0, h):
        if not self.started:
            self.started = True
            threading.Thread(target=self._run, daemon=True).start()
        w = 90
        c0 = (cv.w - w) // 2
        cv.box(r0 + 2, c0, 9, w, "RESTORE SCAN", DIM, RED)
        cv.put(r0 + 4, c0 + 3, "Looking for addresses your seed used before, so none is handed out twice.", WHITE)
        cv.put(r0 + 5, c0 + 3, f"Stops after {GAP_LIMIT} unused addresses in a row per chain.", GREY)
        cv.put(r0 + 7, c0 + 3, self.msg[: w - 6], CYAN)
        if self.done:
            cv.put(r0 + 8, c0 + 3, "[Enter] continue", GREEN)

    def _run(self):
        app = self.app
        # capture everything up front: a lock / network switch during the scan must not
        # make this worker write into another network's store (Codex re-review N3)
        gen, seed, network, http, s = app.gen, app.seed, app.network, app.http, app.store
        found, nxt, errors = recovery.scan(seed, network, http, progress=lambda m: setattr(self, "msg", m))
        with s.lock:
            if app.gen != gen:
                self.msg = "scan abandoned (wallet locked or network switched) - it restarts on next unlock"
                return
            for rec in found:
                if not s.find_address(rec.address, rec.asset):
                    s.addresses.append(rec)
            for c, i in nxt.items():
                if c.endswith("/change"):
                    ch = c.split("/")[0]
                    s.next_change[ch] = max(s.next_change[ch], i)
                else:
                    s.next_index[c] = max(s.next_index[c], i)
            if not any("scan stopped" in e for e in errors):       # unknown runs / max index keep it pending
                s.restore_pending = False
                if found and network == "test":                     # checklist: the seed restore works
                    s.milestones["restore"] = time.time()
            s.save()
        if s.restore_pending:
            self.msg = (f"found {len(found)} so far, but the network failed - receiving stays blocked "
                        "until Settings > Rescan completes")
        else:
            self.msg = (f"found {len(found)} used address record(s); new addresses continue after the highest used index"
                        + (f"   ({len(errors)} lookups needed retries)" if errors else ""))
        self.done = True
        app.refresh_now()

    def key(self, k):
        if self.done and k == "enter":
            self.app.goto(Dashboard())


# ---------------------------------------------------------------- first start
class LookPicker(Screen):
    """First start: choose the window look. ←/→ applies it live, Enter keeps it."""
    OPTIONS = [
        ("off", "OPAQUE", ["solid near-black", "best contrast", "classic look"]),
        ("frost", "FROSTED ICE", ["dark smoky glass", "desktop is a dim glow", "calm, translucent"]),
        ("glass", "GLASSY ICE", ["milky blurred glass", "desktop is a soft glow", "brightest look"]),
    ]

    def __init__(self, then):
        self.then = then
        cur = self.app.cfg.get("glass", "off")
        self.sel = next((i for i, o in enumerate(self.OPTIONS) if o[0] == cur), 0)
        self.hint = "[←→] try a look   [Enter] keep it"
        self._apply()

    def _apply(self):
        if self.app.win is not None:
            self.app.win.set_glass(self.OPTIONS[self.sel][0])

    def draw(self, cv, r0, h):
        cv.center(r0 + 2, "PICK YOUR LOOK", RED)
        cv.center(r0 + 3, "you can change it any time in Settings  ·  Glass look", look.DIM)
        n = len(self.OPTIONS)
        cw = min(30, (cv.w - 8) // n)
        gap = 3
        x0 = (cv.w - (n * cw + (n - 1) * gap)) // 2
        y = r0 + 6
        for i, (key, name, lines) in enumerate(self.OPTIONS):
            x = x0 + i * (cw + gap)
            on = i == self.sel
            cv.box(y, x, 9, cw, "", RED if on else DIM)
            cv.center(y + 1, name, WHITE if on else GREY, x, cw)
            shade = {"off": (13, 11, 15), "frost": (34, 32, 40), "glass": (58, 56, 66)}[key]
            for r in (2, 3):                             # little swatch of the surface
                cv.fill(y + r, x + 3, x + cw - 3, shade)
            cv.center(y + 3, "▐████████▌" if key == "off" else "░░▒▒▓▓▒▒░░" if key == "glass" else "░░░▒▒▒░░░░",
                      (200, 200, 210) if key != "frost" else (150, 148, 160), x, cw)
            for j, ln in enumerate(lines):
                cv.center(y + 5 + j, ln, GREY if not on else WHITE, x, cw)
            if on:
                cv.center(y + 9, "▲ selected", RED, x, cw)
        if self.app.win is not None and self.sel and not self.app.win.headless and not self.app.win.glass_native:
            cv.center(y + 12, "(no blur on this system - shown as plain transparency)", YELLOW)

    def key(self, k):
        if k in ("left", "right"):
            self.sel = (self.sel + (1 if k == "right" else -1)) % len(self.OPTIONS)
            self._apply()
        elif k == "enter":
            self.app.cfg["glass"] = self.OPTIONS[self.sel][0]
            save_config(self.app.cfg)
            self.then()


# ---------------------------------------------------------------- dashboard
class Dashboard(Screen):
    hint = "[R] receive [S] send [A] addresses [T] activity [G] settings [L] lock [Q] quit"

    def draw(self, cv, r0, h):
        app = self.app
        W = cv.w
        wide = W >= 118 and h >= 24
        pw = max(44, int(W * 0.40)) if wide else 0          # capsule column
        lw = W - pw - 3
        x0 = 2

        # ---- total
        tot_e = tot_u = 0.0
        rows = []
        for asset in derive.ASSETS:
            bal, stale = app.total_balance(asset)
            e, u = app.prices.value(asset, bal, "eur"), app.prices.value(asset, bal, "usd")
            tot_e += e or 0
            tot_u += u or 0
            rows.append((asset, bal, stale, e))
        y = r0 + 1
        cv.put(y, x0, "TOTAL BALANCE", DIM)
        cv.put(y, x0 + 15, "estimate" if app.prices.stamp else "prices loading…", look.DIM)
        txt = f"€{tot_e:,.2f}"
        if look.big_width(txt) <= lw:
            look.big_text(cv, y + 2, x0, txt, look.WHITE)
            y += 5
        else:
            cv.put(y + 2, x0, txt, look.WHITE)
            y += 3
        sub = f"≈ ${tot_u:,.2f}"
        if app.prices.stamp:
            sub += f"   ·   CoinGecko {time.strftime('%H:%M', time.localtime(app.prices.stamp))}"
        cv.put(y, x0, sub, GREY)
        if app.network == "test":
            cv.put(y + 1, x0, "testnet coins have no value - shown at mainnet prices", look.DIM)
        if not app.integrity_ok:
            cv.put(y + 1, x0, "wallet data needs review - auto-forward is paused  ([G] settings)", YELLOW)
        elif app.update:
            cv.put(y + 1, x0, f"⇢ update {app.update['version']} available  -  Settings › Updates", CYAN)

        # ---- assets
        y += 3
        cv.put(y, x0, "ASSETS", DIM)
        cv.hline(y, x0 + 8, x0 + lw - 1, look.FAINT)
        y += 1
        barw = max(0, min(18, lw - 66))
        for asset, bal, stale, e in rows:
            name, col = ASSET_INFO[asset]
            cv.put(y, x0, "●", col)
            cv.put(y, x0 + 2, f"{asset:<9}", WHITE if bal else GREY)
            cv.put(y, x0 + 12, name[:18], look.DIM)
            amt = balances.fmt_amount(asset, bal) + ("?" if stale else " ")
            cv.put(y, x0 + 31, f"{amt:>18}", WHITE if bal else look.DIM)
            cv.put(y, x0 + 51, f"{fiat(e) if bal else '':>12}", GREY)
            if barw and tot_e:
                n = int(round(barw * (e or 0) / tot_e))
                cv.put(y, x0 + 65, "━" * n, look.accent(app))
                cv.put(y, x0 + 65 + n, "━" * (barw - n), look.FAINT)
            y += 1

        # ---- activity
        y += 1
        cv.put(y, x0, "RECENT ACTIVITY", DIM)
        cv.hline(y, x0 + 17, x0 + lw - 1, look.FAINT)
        y += 1
        live = app.store.live_plans()
        for p in live[:2]:
            cv.put(y, x0, "⇢", YELLOW)
            cv.put(y, x0 + 2, f"{p.kind} {balances.fmt_amount(p.asset, p.outputs[0]['value'])} {p.asset} "
                              f"→ {short(p.outputs[0]['address'], 8)}  ·  {p.state}", GREY)
            y += 1
        txs = sorted(app.store.txs, key=lambda t: t.time or 0, reverse=True)
        room = r0 + h - y - 1
        if not txs and not live:
            n = len(app.store.addresses)
            cv.put(y, x0, f"No transactions yet  ·  {n} address{'es' if n != 1 else ''} generated", GREY)
            cv.put(y + 1, x0, "Press R for a fresh, never-used address.", look.DIM)
        for t in txs[:max(0, room)]:
            inbound = t.direction == "in"
            cv.put(y, x0, "↓" if inbound else "↑", GREEN if inbound else look.RED)
            cv.put(y, x0 + 2, time.strftime("%d %b %H:%M", time.localtime(t.time)) if t.time else "", look.DIM)
            cv.put(y, x0 + 16, f"{('+' if inbound else '-')}{balances.fmt_amount(t.asset, t.amount)} {t.asset}",
                   WHITE)
            cv.put(y, x0 + 40, t.status, GREEN if t.status == "confirmed" else YELLOW)
            if lw > 70:
                cv.put(y, x0 + 52, short(t.txid, 8), look.DIM)
            y += 1

        # ---- capsule column
        if wide:
            px = W - pw - 1
            cap_h = h - 5
            grid = app.capsule.grid(pw, cap_h, app.aspect)
            cv.grid(r0, px, grid)
            cv.center(r0 + cap_h + 1, "Methylphenidat", look.WHITE, px, pw)
            cv.center(r0 + cap_h + 2, "C14H19NO2  ·  233.31 g/mol", look.DIM, px, pw)
            af = app.store.settings["autoforward"] and app.integrity_ok
            lab = " auto-forward on " if af else " auto-forward off "
            cx = px + (pw - len(lab)) // 2
            cv.fill(r0 + cap_h + 3, cx, cx + len(lab), (24, 52, 34) if af else look.CHIP_BG)
            cv.put(r0 + cap_h + 3, cx, lab, (120, 220, 150) if af else GREY)

    def key(self, k):
        app = self.app
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if k == "r":
            app.goto(ReceivePick())
        elif k == "a":
            app.goto(AddressList())
        elif k == "t":
            from .ui_send import ActivityList
            app.goto(ActivityList())
        elif k == "s":
            from .ui_send import SendFlow
            SendFlow(app).start()
        elif k == "g":
            app.goto(Settings())
        elif k == "u":
            app.refresh_now()
        elif k == "l":
            app.lock()
        elif k in ("q", "esc"):
            app.quit()
        if isinstance(k, str) and len(k) == 1 and (k.isdigit() or k == "."):
            self.typed = (getattr(self, "typed", "") + k)[-8:]
            if self.typed.replace(".", "").endswith("23331"):
                self.typed = ""
                app.goto(look.DoseScreen(app, lambda: app.goto(Dashboard())))


class Activity(Screen):
    hint = "[Esc] back"

    def draw(self, cv, r0, h):
        cv.box(r0, 1, h, cv.w - 2, "ACTIVITY", DIM, RED)
        txs = sorted(self.app.store.txs, key=lambda t: t.time or 0, reverse=True)
        if not txs:
            cv.put(r0 + 2, 4, "Nothing yet. Incoming payments appear here live (phase 2 monitor).", GREY)
        for i, t in enumerate(txs[: h - 3]):
            cv.put(r0 + 2 + i, 4, f"{t.direction:<4}{t.asset:<10}{balances.fmt_amount(t.asset, t.amount):>18}  "
                                  f"{t.txid}  {t.status}", WHITE)

    def key(self, k):
        if k in ("esc", "enter"):
            self.app.goto(Dashboard())


# ---------------------------------------------------------------- receive
def contact_picks(app, chain):
    return [(c["name"], c["address"]) for c in app.store.contacts_for(chain)]


def forward_validator(app, chain):
    """Enter = default (None), 'none' = off (""), else a validated address that is not our own."""
    def val(t):
        t = t.strip()
        if not t:
            return True, None, ""
        if t.lower() == "none":
            return True, "", ""
        ok, norm, msg = validate(chain, t, app.network, app.http)
        if ok and app.store.find_address(norm):
            return False, t, "that is one of this wallet's own receive addresses - forwarding there makes no sense"
        return ok, norm, msg
    return val


class ReceivePick(Menu):
    def __init__(self):
        app = Screen.app
        items = []
        for a in derive.ASSETS:
            d = app.store.settings["default_forward"].get(a)
            items.append((f"{a:<10} {ASSET_INFO[a][0]}", lambda a=a: self.pick(a),
                          f"forward → {short(d, 8)}" if d else ""))
        super().__init__("RECEIVE - choose coin", items, lambda: app.goto(Dashboard()),
                         info=["Each request gets a brand-new address that has never been used."])

    def pick(self, asset):
        app = self.app
        chain = derive.chain_of(asset)
        if app.store.restore_pending:
            app.goto(Message("RESTORE SCAN NOT FINISHED", [
                "New addresses are blocked until the restore scan has completed,",
                "otherwise an address you used before could be handed out again.",
                "Run Settings > Rescan used addresses."], Dashboard(), YELLOW))
            return
        tail = app.store.unused_tail(chain)
        go = lambda: app.goto(Prompt("RECEIVE " + asset, "Label for this payment (optional, only stored locally):",
                                     lambda label: self.forward(asset, label.strip()),
                                     lambda: app.goto(ReceivePick())))
        if tail >= GAP_LIMIT:
            app.goto(Prompt("GAP WARNING", "Type YES to create another unused address anyway:",
                            lambda v: go(), lambda: app.goto(ReceivePick()),
                            validator=lambda t: (t.strip().upper() == "YES", t, "type YES or press Esc"),
                            info=[f"You already have {tail} {chain} addresses in a row that never received anything.",
                                  "Other wallets restoring your words stop looking after 20 unused addresses,",
                                  "so funds sent to later addresses might not show up there (Methyl Wallet's own",
                                  "restore scan has the same limit). Consider reusing a fresh one from [A]ddresses."]))
        else:
            go()

    def forward(self, asset, label):
        app = self.app
        default = app.store.settings["default_forward"].get(asset)
        app.goto(Prompt("RECEIVE " + asset, "Forward target for this address:",
                        lambda v: self.create(asset, label, v), lambda: app.goto(ReceivePick()),
                        validator=forward_validator(app, derive.chain_of(asset)),
                        picks=contact_picks(app, derive.chain_of(asset)),
                        info=[f"Enter = use default ({short(default, 12) if default else 'none set'}),",
                              "'none' = keep funds on this address, or paste another address."]))

    def create(self, asset, label, fwd):
        app = self.app
        chain = derive.chain_of(asset)
        idx = app.store.reserve_index(chain)                 # persisted before it is shown
        k = derive.derive(app.seed, chain, idx, app.network == "test")
        rec = AddressRec(asset=asset, chain=chain, index=idx, address=k.address, path=k.path,
                         created=time.time(), label=label, forward_to=fwd)
        app.store.add_address(rec)
        app.goto(AddressDetail(rec, back=Dashboard))


# ---------------------------------------------------------------- addresses
class AddressList(Screen):
    def __init__(self):
        self.filter = None
        self.sel = 0
        self.hint = "[↑↓] select  [←→] filter coin  [Enter] details  [Esc] back"

    def rows(self):
        return sorted(self.app.store.addresses_for(self.filter), key=lambda a: a.created, reverse=True)

    def draw(self, cv, r0, h):
        app = self.app
        cv.box(r0, 1, h, cv.w - 2, "ADDRESSES", DIM, RED)
        x = 4
        for t in ["ALL"] + derive.ASSETS:
            on = (t == "ALL" and self.filter is None) or t == self.filter
            cv.put(r0 + 1, x, f"[{t}]" if on else f" {t} ", RED if on else GREY)
            x += len(t) + 3
        cv.put(r0 + 3, 4, f"{'coin':<10}{'#':>4}  {'address':<46}{'balance':>18}  {'status':<10} label", DIM)
        rows = self.rows()
        self.sel = min(self.sel, max(0, len(rows) - 1))
        if not rows:
            cv.put(r0 + 5, 4, "No addresses yet - press Esc, then [R] to create one.", GREY)
        top = max(0, self.sel - (h - 7))
        for i, a in enumerate(rows[top: top + h - 6]):
            y = r0 + 4 + i
            on = top + i == self.sel
            bal, stale = app.cached_balance(a)
            foreign = a.address in app.foreign
            status = "FOREIGN" if foreign else a.status
            col = RED if foreign else {"fresh": GREY, "paid": GREEN, "forwarded": CYAN, "empty": DIM}.get(a.status, WHITE)
            cv.put(y, 2, "▶" if on else " ", RED)
            cv.put(y, 4, f"{a.asset:<10}{a.index:>4}  {short(a.address, 21):<46}"
                         f"{balances.fmt_amount(a.asset, bal) + ('?' if stale else ' '):>18}  ", WHITE if on else GREY)
            cv.put(y, 86, f"{status:<10}", col)
            cv.put(y, 97, a.label[: max(0, cv.w - 100)], GREY)

    def key(self, k):
        tabs = [None] + derive.ASSETS
        rows = self.rows()
        if k == "up":
            self.sel = max(0, self.sel - 1)
        elif k == "down":
            self.sel = min(len(rows) - 1, self.sel + 1)
        elif k in ("left", "right"):
            self.filter = tabs[(tabs.index(self.filter) + (1 if k == "right" else -1)) % len(tabs)]
            self.sel = 0
        elif k == "enter" and rows:
            self.app.goto(AddressDetail(rows[self.sel], back=AddressList))
        elif k == "esc":
            self.app.goto(Dashboard())


class AddressDetail(Screen):
    def __init__(self, rec, back):
        self.rec, self.back = rec, back
        self.note = ""
        self.show_qr = True
        self.request = None                # (uri, amount_units, note) while a payment request is shown
        self.hint = ("[P] request amount  [C] copy  [Q] QR  [F] forward  [N] label  [S] send  [E] explorer  "
                     "[Esc] back")

    def draw(self, cv, r0, h):
        a, app = self.rec, self.app
        foreign = a.address in app.foreign
        cv.box(r0, 1, h, cv.w - 2, f"{a.asset} ADDRESS #{a.index}", DIM, RED)
        name, col = ASSET_INFO[a.asset]
        # ---- QR card (right): real pixels in the window, small blocks in a terminal
        qx = cv.w - 3
        if not foreign and self.show_qr:
            q_rows = max(8, min(13, h - 6))
            if getattr(cv, "pixel", False) and app.win is not None:
                q_cols = int(q_rows * app.win.cell_h / app.win.cell_w + 0.999)
                qx = cv.w - q_cols - 5
                cv.overlays.append(qr_overlay(self.request[0] if self.request else a.address, r0 + 2, qx,
                                              q_rows, q_cols))
                cv.center(r0 + 3 + q_rows, "scan to pay" if not self.request else "payment request", look.DIM, qx,
                          q_cols)
                if self.request and self.request[1]:
                    cv.center(r0 + 4 + q_rows, f"{balances.fmt_amount(a.asset, self.request[1])} {a.asset}",
                              YELLOW, qx, q_cols)
            else:
                qr = qr_rows(a.address)
                qx = cv.w - len(qr[0]) - 4
                for i, row in enumerate(qr[: h - 2]):
                    cv.put(r0 + 1 + i, qx, row, WHITE)
        tw = max(30, qx - 8)                                    # text column width
        y = r0 + 2
        cv.put(y, 4, "●", col)
        cv.put(y, 6, name.upper(), WHITE)
        cv.put(y, 7 + len(name), f"·  {'testnet' if app.network == 'test' else 'MAINNET'}", look.DIM)
        # ---- address: groups of 4, alternating brightness, wrapped
        groups = [a.address[i:i + 4] for i in range(0, len(a.address), 4)]
        per = max(1, (tw + 1) // 5)
        y += 2
        cv.put(y, 4, "ADDRESS", DIM)
        y += 1
        for li in range(0, len(groups), per):
            x = 4
            for gi, g in enumerate(groups[li:li + per]):
                c = RED if foreign else (look.WHITE if (li + gi) % 2 == 0 else YELLOW)
                cv.put(y, x, g, c)
                x += 5
            y += 1
        if foreign:
            cv.put(y, 4, "FOREIGN: this address is NOT derived from your seed. Never use it.", RED)
            y += 1
        elif a.asset == "USDC-SOL":
            cv.put(y, 4, "senders' wallets deliver USDC to this owner's token account automatically", look.DIM)
            y += 1
        elif a.asset == "USDC-ETH":
            cv.put(y, 4, "only USDC on Ethereum - other tokens sent here are not shown", look.DIM)
            y += 1
        if self.request:
            uri, amt, note = self.request
            y += 1
            cv.put(y, 4, "REQUEST", RED)
            cv.put(y, 12, (f"{balances.fmt_amount(a.asset, amt)} {a.asset}" if amt else "any amount")
                   + (f"  ·  {note}" if note else ""), WHITE)
            y += 1
            cv.put(y, 12, uri[: tw - 8], look.DIM)
            if note and not payreq.note_in_qr(a.asset):
                y += 1
                cv.put(y, 12, "(Ethereum payment links carry no note - tell the payer separately)", look.DIM)
            y += 1
            cv.put(y, 12, "[U] copy payment link   [P] change   [Esc] back to the plain address", GREY)
            y += 1
        bal, stale = app.cached_balance(a)
        y += 1
        rows = [
            ("status", a.status),
            ("balance", f"{balances.fmt_amount(a.asset, bal)}{' (stale)' if stale else ''} {a.asset}"
                        f"   ≈ {fiat(app.prices.value(a.asset, bal, 'eur'))}"),
            ("received", f"{balances.fmt_amount(a.asset, a.received)} {a.asset}" if a.received else "-"),
            ("label", a.label or "-"),
            ("forward to", self._fwd_text()),
            ("created", time.strftime("%Y-%m-%d %H:%M", time.localtime(a.created))),
            ("key path", a.path),
        ]
        for k, v in rows:
            cv.put(y, 4, f"{k:<11}", DIM)
            cv.put(y, 16, str(v)[: max(10, tw - 12)], WHITE)
            y += 1
        cv.put(y, 16, "where this key sits in your 24 words - only needed to restore it in another wallet"[: max(10, tw - 12)],
               look.FAINT if hasattr(look, "FAINT") else DIM)
        y += 2
        txs = [t for t in app.store.txs if t.address == a.address and t.asset == a.asset]
        cv.put(y, 4, "HISTORY", DIM)
        cv.hline(y, 12, 4 + tw, look.FAINT)
        y += 1
        if not txs:
            cv.put(y, 4, "never used - share this address to get paid" if a.status == "fresh" else "nothing yet", GREY)
        for t in sorted(txs, key=lambda t: -(t.time or 0))[: max(0, r0 + h - 2 - y)]:
            arrow, c = ("◀ in ", GREEN) if t.direction == "in" else ("▶ out", RED)
            cv.put(y, 4, arrow, c)
            cv.put(y, 10, f"{balances.fmt_amount(t.asset, t.amount):>16}  {short(t.txid, 8)}  {t.status}", WHITE)
            y += 1
        if self.note:
            cv.put(r0 + h - 2, 4, self.note[: cv.w - 8], CYAN)

    def _ask_request(self):
        app, a = self.app, self.rec

        def val_amount(t):
            t = t.strip().replace(",", ".")
            if not t:
                return True, None, ""
            try:
                v = to_units(a.asset, t)
            except ValueError as e:
                return False, t, str(e)
            return (v > 0), v, "amount must be positive"

        def got_amount(amount):
            def got_note(note):
                note = note.strip()[:80]
                self.request = (payreq.uri(a.asset, app.network, a.address, amount, note), amount, note)
                if note and not a.label:
                    app.store.update_address(a, label=note)        # helps match the payment later
                self.show_qr = True
                app.goto(self)
            app.goto(Prompt("PAYMENT REQUEST", "Note for the payer (optional, e.g. invoice 42):", got_note,
                            lambda: app.goto(self), info=["The note goes into the QR code (not for Ethereum)."]))
        app.goto(Prompt("PAYMENT REQUEST", f"Amount in {a.asset} (empty = any amount):", got_amount,
                        lambda: app.goto(self), validator=val_amount,
                        info=["The QR then carries address + amount + note, so the payer's wallet fills it in."]))

    def _fwd_text(self):
        a, s = self.rec, self.app.store
        if a.forward_to == "":
            return "OFF for this address"
        if a.forward_to:
            return a.forward_to + "  (this address only)"
        d = s.settings["default_forward"].get(a.asset)
        return (d + "  (default)") if d else "not set"

    def key(self, k):
        app, a = self.app, self.rec
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if a.address in app.foreign and k not in ("esc",):
            self.note = "foreign address - actions disabled"
            return
        if k == "c":
            self.note = "copied to clipboard" if app.copy(a.address) else "clipboard unavailable"
        elif k == "q":
            self.show_qr = not self.show_qr
        elif k == "p":
            self._ask_request()
        elif k == "u" and self.request:
            self.note = "payment link copied" if app.copy(self.request[0]) else "clipboard unavailable"
        elif k == "esc" and self.request:
            self.request = None
            self.note = ""
            return
        elif k == "e":
            base = EXPLORERS[app.network][a.chain]
            url = base.split("/tx/")[0] + "/address/" + a.address
            if a.chain == "SOL" and app.network == "test":
                url += "?cluster=devnet"
            self.note = url + ("  (copied)" if app.copy(url) else "")
        elif k == "n":
            def ok(v):
                app.store.update_address(a, label=v.strip())
                app.goto(self)
            app.goto(Prompt("LABEL", "New label:", ok, lambda: app.goto(self), initial=a.label))
        elif k == "f":
            def ok(v):
                app.store.update_address(a, forward_to=v)
                app.goto(self)
            app.goto(Prompt("FORWARD TARGET", "Forward this address to:", ok, lambda: app.goto(self),
                            validator=forward_validator(app, a.chain), picks=contact_picks(app, a.chain),
                            info=["Enter = use the default from settings, 'none' = no forwarding."]))
        elif k == "s":
            from .ui_send import SendFlow
            if a.chain in app.engines:
                SendFlow(app, a.asset, source=a).start()
            else:
                self.note = f"sending {a.asset} arrives in a later phase"
        elif k == "esc":
            app.goto(self.back())


# ---------------------------------------------------------------- settings
class Settings(Menu):
    def __init__(self):
        app = Screen.app
        s = app.store.settings
        items = [("Auto-forward", self.toggle_af,
                  ("ON" if s["autoforward"] else "OFF") + ("" if app.integrity_ok else "  (disabled: review needed)"),
                  lambda d: self.toggle_af())]
        for a in derive.ASSETS:
            items.append((f"Default forward {a}", lambda a=a: self.set_fwd(a),
                          s["default_forward"].get(a) or "not set"))
        items += [
            ("Fee cap", self.set_feecap, f"{s['fee_cap_pct']:g} % of amount", lambda d: self.step_feecap(d)),
            ("Auto-lock", self.set_autolock, f"{s['auto_lock_min']} min idle", lambda d: self.step_autolock(d)),
            ("Glass look", self.cycle_glass, self._glass_label(), lambda d: self.cycle_glass(d)),
            ("Dashboard panel", self.cycle_panel, "3D molecule (C14H19NO2)" if app.cfg.get("panel") == "molecule"
             else "3D capsule", lambda d: self.cycle_panel()),
            ("Payment sound", lambda: sound.play(app, sound.mode(app) if sound.mode(app) != "off" else "chime"),
             {"chime": "chime", "rattle": "pill rattle", "off": "off"}[sound.mode(app)] + "   (Enter = listen)",
             lambda d: self.cycle_sound(d)),
            ("Notifications", self.test_notify, ("ON - money in (also pending), forwards done"
                                                 if app.cfg.get("notify", True) else "OFF") + "   (Enter = test)",
             lambda d: self.toggle_notify()),
            ("Proxy (Tor)", self.set_proxy, s["proxy"] or "off"),
            ("Network", self.switch_net, "TESTNET" if app.network == "test" else "MAINNET  (real money)"),
            ("Address book", lambda: app.goto(AddressBook()), f"{len(app.store.contacts)} saved"),
            ("Gas tanks (SOL / ETH)", self.gas_tank, "pay network fees for USDC forwards"),
            ("Testnet checklist", lambda: app.goto(Checklist()), self._check_label()),
            ("Rescan used addresses", lambda: app.goto(RestoreScan()), "find addresses this seed used before"),
            ("Review wallet data", lambda: app.goto(IntegrityReview(sorted(app.foreign_recs(), key=lambda r: r.index),
                                                                    app.store.seal is None)),
             "seal OK" if app.integrity_ok else "NEEDS REVIEW"),
            ("Updates", lambda: app.goto(UpdateScreen()), self._update_label()),
            ("Change password", self.change_pw, ""),
            ("Show recovery words", self.show_seed, ""),
        ]
        super().__init__("SETTINGS", items, lambda: app.goto(Dashboard()))

    def _back(self):
        self.app.goto(Settings())

    def toggle_af(self):
        app = self.app
        if not app.integrity_ok:
            self.sel = 0
            app.goto(Message("AUTO-FORWARD", ["Review and approve the wallet data first (Settings > Review wallet data)."],
                             Settings, YELLOW))
            return
        app.store.set_policy("autoforward", not app.store.settings["autoforward"])
        self._stay()

    def set_fwd(self, asset):
        app = self.app
        chain = derive.chain_of(asset)
        base = forward_validator(app, chain)

        def val(t):
            if t.strip().lower() in ("", "none"):
                return True, None, ""
            return base(t)

        def ok(v):
            app.store.set_policy("default_forward", {**app.store.settings["default_forward"], asset: v})
            self._back()
        app.goto(Prompt(f"DEFAULT FORWARD {asset}", f"Your personal {asset} address (empty/none = unset):", ok,
                        self._back, validator=val, initial=app.store.settings["default_forward"].get(asset) or "",
                        picks=contact_picks(app, chain)))

    def _check_label(self):
        from . import checklist
        if self.app.network != "test":
            return "mainnet unlocked"
        d, n = checklist.progress(self.app.store)
        return f"{d}/{n} done" + ("  - mainnet unlocked" if d == n else "  - unlocks mainnet")

    def gas_tank(self):
        app = self.app
        if not app.store.approved:
            app.goto(Message("GAS TANK", ["Review and approve the wallet data first."], Settings, YELLOW))
            return
        from . import ethchain, solchain
        solchain.ensure_tank(app)
        ethchain.ensure_tank(app)
        app.refresh_now()
        app.goto(GasTanks())

    GLASS_NAMES = {"off": "opaque", "frost": "frosted ice (dark)", "glass": "glassy ice (bright)"}

    def _glass_label(self):
        app = self.app
        lvl = app.cfg.get("glass", "off")
        txt = self.GLASS_NAMES.get(lvl, lvl)
        if lvl != "off" and app.win is not None and not app.win.headless and not app.win.glass_native:
            txt += "  (no blur on this system: translucent only)"
        return txt

    def _update_label(self):
        from . import __version__
        app = self.app
        if app.update:
            return f"{__version__} → {app.update['version']} available"
        return f"{__version__}  ·  " + ("up to date" if app.update_status.startswith("checked") else
                                       (app.update_status or "not checked yet"))

    def cycle_panel(self):
        app = self.app
        app.cfg["panel"] = "molecule" if app.cfg.get("panel", "capsule") == "capsule" else "capsule"
        app.capsule.mode = app.cfg["panel"]
        save_config(app.cfg)
        self._stay()

    def cycle_sound(self, d=1):
        app = self.app
        m = sound.MODES[(sound.MODES.index(sound.mode(app)) + d) % len(sound.MODES)]
        app.cfg["sound"] = m
        app.cfg.pop("rattle", None)
        save_config(app.cfg)
        if m != "off":
            sound.play(app, m)                             # preview
        self._stay()

    def test_notify(self):
        app = self.app
        title, text = "Methyl Wallet", "Test notification - this is how a payment will show up"
        ok = app.notifier.show(title, text, getattr(app.win, "win", None)) if app.notifier else False
        if app.win is not None:
            app.notice(title, text)
        sound.play(app)
        self.note = "sent - did a Windows notification appear?" if ok else "Windows refused the notification - " \
            "check Settings > System > Notifications"

    def toggle_notify(self):
        app = self.app
        app.cfg["notify"] = not app.cfg.get("notify", True)
        save_config(app.cfg)
        if app.notifier:
            app.notifier.enabled = app.cfg["notify"]
        self._stay()

    def _stay(self):
        """Rebuild the menu (new values) but keep the cursor where it is."""
        sel = self.sel
        nxt = Settings()
        nxt.sel = sel
        self.app.goto(nxt)

    def cycle_glass(self, d=1):
        app = self.app
        order = ["off", "frost", "glass"]
        cur = app.cfg.get("glass", "off")
        lvl = order[(order.index(cur) + d) % 3] if cur in order else "frost"
        app.cfg["glass"] = lvl
        save_config(app.cfg)
        if app.win is not None:
            app.win.set_glass(lvl)
        self._stay()

    FEE_STEPS = [1, 2, 3, 5, 7.5, 10, 15, 20, 25, 35, 50]
    LOCK_STEPS = [1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 240]

    @staticmethod
    def _step(steps, cur, d):
        if d > 0:
            return next((v for v in steps if v > cur), steps[-1])
        return next((v for v in reversed(steps) if v < cur), steps[0])

    def step_feecap(self, d):
        self.app.store.set_policy("fee_cap_pct", float(self._step(self.FEE_STEPS, self.app.store.settings["fee_cap_pct"], d)))
        self._stay()

    def step_autolock(self, d):
        st = self.app.store
        st.settings["auto_lock_min"] = self._step(self.LOCK_STEPS, st.settings["auto_lock_min"], d)
        st.save()
        self._stay()

    def set_feecap(self):
        def val(t):
            try:
                v = float(t)
                return 0.1 <= v <= 50, v, "between 0.1 and 50"
            except ValueError:
                return False, t, "a number, e.g. 10"
        self.app.goto(Prompt("FEE CAP", "Refuse sends whose fee exceeds this % of the amount:",
                             lambda v: (self.app.store.set_policy("fee_cap_pct", v), self._back()),
                             self._back, validator=val))

    def set_autolock(self):
        def val(t):
            return (t.isdigit() and 1 <= int(t) <= 240), int(t) if t.isdigit() else t, "1 - 240 minutes"

        def ok(v):
            self.app.store.settings["auto_lock_min"] = v
            self.app.store.save()
            self._back()
        self.app.goto(Prompt("AUTO-LOCK", "Lock after how many idle minutes:", ok, self._back, validator=val))

    def set_proxy(self):
        def val(t):
            t = t.strip()
            if not t or t == "off":
                return True, None, ""
            return t.startswith(("socks5h://", "socks5://", "http://")), t, "e.g. socks5h://127.0.0.1:9050"

        def ok(v):
            app = self.app
            app.store.settings["proxy"] = v
            app.store.save()
            app.reconnect()
            self._back()
        self.app.goto(Prompt("PROXY", "SOCKS5 proxy for all network traffic (Tor: socks5h://127.0.0.1:9050):", ok,
                             self._back, validator=val,
                             info=["Tor Browser running = port 9150, Tor service = 9050. 'off' disables.",
                                   "Tor hides your IP from the APIs; it does not unlink addresses on-chain."]))

    def switch_net(self):
        app = self.app
        if app.network == "main":
            app.switch_network("test")
            return
        from . import checklist
        if not (MAINNET_ENABLED or app.cfg.get("mainnet_unlocked") or checklist.complete(app.store)):
            app.goto(Checklist(locked=True))
            return
        app.cfg["mainnet_unlocked"] = True                    # the testnet proof exists
        app.goto(Prompt("SWITCH TO MAINNET", "Type MAINNET to confirm:", lambda v: app.switch_network("main"),
                        self._back, validator=lambda t: (t == "MAINNET", t, "type MAINNET exactly"),
                        info=["Mainnet uses REAL money. It has its own vault and address list."]))

    def change_pw(self):
        app = self.app
        state = {}

        def new_ok(v):
            try:
                vault.change_password(app.vault_path, state.pop("old"), v)
                app.goto(Message("PASSWORD", ["Password changed."], Settings, GREEN))
            except vault.VaultError as e:
                app.goto(Message("PASSWORD", [str(e)], Settings, YELLOW))

        def old_ok(v):
            try:
                vault.unlock(app.vault_path, v)
            except vault.VaultError:
                app.goto(Message("PASSWORD", ["Wrong password."], Settings, YELLOW))
                return
            state["old"] = v
            app.goto(Prompt("CHANGE PASSWORD", "New password:", new_ok, self._back, mask=True,
                            validator=lambda t: (len(t) >= vault.MIN_PASSWORD_LEN, t, "too short")))
        app.goto(Prompt("CHANGE PASSWORD", "Current password:", old_ok, self._back, mask=True))

    def show_seed(self):
        app = self.app

        def ok(v):
            try:
                words = vault.unlock(app.vault_path, v)
            except vault.VaultError:
                app.goto(Message("RECOVERY WORDS", ["Wrong password."], Settings, YELLOW))
                return
            sc = ShowSeed(words)
            sc.key = lambda k: app.goto(Settings()) if k in ("enter", "esc") else None
            sc.hint = "[Enter/Esc] hide"
            app.goto(sc)
        app.goto(Prompt("RECOVERY WORDS", "Password:", ok, self._back, mask=True,
                        info=["Make sure nobody can see your screen."]))


CHAIN_LABEL = {"BTC": "Bitcoin", "LTC": "Litecoin", "ETH": "Ethereum + USDC-ETH", "SOL": "Solana + USDC-SOL"}


def add_contact_flow(app, back, chain=None, address=None):
    """chain -> address -> name. Address is validated for the chain (and must not be our own)."""
    def got_name(addr, chain):
        def ok(name):
            try:
                app.store.add_contact(name, chain, addr)
            except (ValueError, PermissionError) as e:
                app.goto(Message("ADDRESS BOOK", [str(e)], back, YELLOW))
                return
            app.goto(Message("ADDRESS BOOK", [f"saved: {name}", addr], back, GREEN))
        app.goto(Prompt("ADDRESS BOOK", "Name for this address:", ok, back,
                        validator=lambda t: (bool(t.strip()), t.strip(), "enter a name"), info=[addr]))

    def got_chain(chain):
        if address:
            return got_name(address, chain)
        base = forward_validator(app, chain)

        def val(t):
            if t.strip().lower() in ("", "none"):
                return False, t, "paste an address"
            return base(t)
        app.goto(Prompt(f"ADDRESS BOOK - {CHAIN_LABEL[chain]}", "Address:", lambda a: got_name(a, chain), back,
                        validator=val))
    if chain:
        return got_chain(chain)
    app.goto(Menu("NEW CONTACT - which chain?", [(CHAIN_LABEL[c], lambda c=c: got_chain(c)) for c in CHAIN_LABEL],
                  back, info=["USDC uses the same address as its chain (ETH / SOL)."]))


class AddressBook(Screen):
    """Saved, named destinations. Covered by the integrity seal."""

    def __init__(self):
        self.sel = 0
        self.note = ""
        self.confirm = None
        self.hint = "[↑↓] select  [N] new  [C] copy  [D] delete  [Esc] back"

    def rows(self):
        return sorted(self.app.store.contacts, key=lambda c: (c["chain"], c["name"].lower()))

    def draw(self, cv, r0, h):
        rows = self.rows()
        w = min(cv.w - 4, 110)
        c0 = (cv.w - w) // 2
        cv.box(r0, c0, h, w, f"ADDRESS BOOK  ·  {len(rows)} saved", DIM, RED)
        if not rows:
            cv.put(r0 + 2, c0 + 3, "Nothing saved yet. [N] adds an address; when sending or setting a forward", GREY)
            cv.put(r0 + 3, c0 + 3, "target, [Tab] picks from here.", GREY)
        self.sel = min(self.sel, max(0, len(rows) - 1))
        for i, c in enumerate(rows[: h - 5]):
            y = r0 + 2 + i
            on = i == self.sel
            cv.put(y, c0 + 2, "▶" if on else " ", RED)
            cv.put(y, c0 + 4, f"{c['chain']:<4}", ASSET_INFO[c["chain"]][1])
            cv.put(y, c0 + 10, c["name"][:24], WHITE if on else GREY)
            cv.put(y, c0 + 36, c["address"][: w - 40], YELLOW if on else look.DIM)
        if self.confirm:
            cv.put(r0 + h - 2, c0 + 3, f"delete '{self.confirm['name']}'?  [Y] yes  [any key] no", YELLOW)
        elif self.note:
            cv.put(r0 + h - 2, c0 + 3, self.note, CYAN)

    def key(self, k):
        app = self.app
        rows = self.rows()
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if self.confirm:
            if k == "y":
                app.store.remove_contact(self.confirm["chain"], self.confirm["address"])
                self.note = f"deleted {self.confirm['name']}"
            self.confirm = None
            return
        if k == "up" and rows:
            self.sel = (self.sel - 1) % len(rows)
        elif k == "down" and rows:
            self.sel = (self.sel + 1) % len(rows)
        elif k == "n":
            add_contact_flow(app, lambda: app.goto(AddressBook()))
        elif k == "c" and rows:
            self.note = "copied" if app.copy(rows[self.sel]["address"]) else "clipboard unavailable"
        elif k == "d" and rows:
            self.confirm = rows[self.sel]
        elif k == "esc":
            app.goto(Settings())


class GasTanks(Screen):
    """The two gas tanks as fuel tanks: fill level = balance against the recommended amount."""
    TANKS = [
        # chain, recommended units, budget text, what it does
        ("SOL", 20_000_000, "daily budget 0.02 SOL",
         ["pays fee + token-account rent", "inside each USDC-SOL forward"]),
        ("ETH", 10_000_000_000_000_000, "≤ 0.002 ETH per top-up, 0.01 ETH / day",
         ["sends the exact gas budget to", "a USDC-ETH address, then it moves"]),
    ]
    IW, IH = 26, 12                                    # can area (columns, rows) above the gauge

    def __init__(self):
        self.sel = 0
        self.note = ""
        self.hint = "[←→] choose tank   [C] copy address   [Q] QR on/off   [Esc] back"
        self.show_qr = True

    def _tank(self, chain):
        from .derive import GAS_TANK_INDEX
        return next((a for a in self.app.store.addresses if a.chain == chain and a.index == GAS_TANK_INDEX
                     and a.asset == chain), None)

    def _spent_today(self, chain):
        t = self._tank(chain)
        day = time.time() - 86400
        if chain == "SOL":
            return sum(p.fee + p.meta.get("rent", 0) for p in self.app.store.plans if p.chain == "SOL"
                       and t and p.meta.get("payer") == t.address and p.created > day and p.state != "failed")
        return sum(p.outputs[0]["value"] + p.fee for p in self.app.store.plans if p.kind == "topup"
                   and p.chain == "ETH" and p.created > day and p.state != "failed")

    _can = None

    def can_grid(self, w, h, chain, fill, on):
        """The rotating 3D jerrycan, cached per frame size (rendering costs a few ms)."""
        from .jerrycan import JerryCan
        if GasTanks._can is None:
            GasTanks._can = JerryCan()
        t = time.time()
        key = (w, h, chain, round(fill, 3), on)
        cache = self.__dict__.setdefault("_frames", {})
        hit = cache.get(key)
        if hit and t - hit[0] < 1 / 30:                       # at most 30 renders a second per can
            return hit[1]
        speed = 0.9 if on else 0.35                           # the selected can turns faster
        angle = t * speed + (0.0 if chain == "SOL" else 1.9)
        g = GasTanks._can.render(w, h, angle, fill, ASSET_INFO[chain][1], aspect=getattr(self.app, "aspect", 2.0))
        cache[key] = (t, g)
        return g

    def draw(self, cv, r0, h):
        app = self.app
        cv.box(r0, 1, h, cv.w - 2, "GAS TANKS", DIM, look.accent(app))
        cv.put(r0 + 1, 4, "USDC receive addresses hold no SOL / ETH for fees - these tanks pay instead, so "
                          "auto-forwarding USDC just works.", GREY)
        tank_w = self.IW + 8
        x0 = 6
        y = r0 + 3
        qr_room = cv.w - (x0 + 2 * (tank_w + 6)) > 26 and self.show_qr and getattr(cv, "pixel", False)
        for i, (chain, rec_amt, budget, what) in enumerate(self.TANKS):
            t = self._tank(chain)
            on = i == self.sel
            x = x0 + i * (tank_w + 6)
            bal, stale = app.cached_balance(t) if t else (None, False)
            fill = 0.0 if not bal else min(1.0, bal / rec_amt)
            cv.put(y, x, f"{'▶ ' if on else '  '}{chain} TANK", WHITE if on else GREY)
            cv.put(y, x + 12, f"{int(round(fill * 100))}%", ASSET_INFO[chain][1] if bal else YELLOW)
            cv.grid(y + 1, x, self.can_grid(tank_w, self.IH + 4, chain, fill, on))
            bar = tank_w - 2                                  # fuel gauge under the can
            k = int(round(bar * fill))
            cv.put(y + self.IH + 5, x + 1, "━" * k, ASSET_INFO[chain][1])
            cv.put(y + self.IH + 5, x + 1 + k, "━" * (bar - k), look.FAINT)
            yy = y + self.IH + 6
            btxt = "checking…" if bal is None else f"{balances.fmt_amount(chain, bal)} {chain}" + (" ?" if stale else "")
            cv.put(yy, x, btxt, WHITE if bal else YELLOW)
            cv.put(yy + 1, x, ("empty - fund it to forward USDC" if not bal else
                               "low - top it up soon" if fill < 0.25 else "ready"),
                   YELLOW if (not bal or fill < 0.25) else GREEN)
            spent = self._spent_today(chain)
            cv.put(yy + 2, x, f"used today {balances.fmt_amount(chain, spent)}", look.DIM)
            for j, ln in enumerate(what):
                cv.put(yy + 3 + j, x, ln, look.DIM)
            cv.put(yy + 5, x, budget, look.DIM)
        t = self._tank(self.TANKS[self.sel][0])
        y2 = y + self.IH + 13
        if t and y2 + 3 < r0 + h:
            cv.put(y2, x0, f"{self.TANKS[self.sel][0]} tank address - send a little {self.TANKS[self.sel][0]} here:",
                   GREY)
            groups = [t.address[k:k + 4] for k in range(0, len(t.address), 4)]
            xx = x0
            for gi, g in enumerate(groups):
                cv.put(y2 + 1, xx, g, WHITE if gi % 2 == 0 else YELLOW)
                xx += 5
        if qr_room and t:
            q_rows = 10
            q_cols = int(q_rows * app.win.cell_h / app.win.cell_w + 0.999)
            qx = cv.w - q_cols - 5
            cv.overlays.append(qr_overlay(t.address, y + 1, qx, q_rows, q_cols))
            cv.center(y + 2 + q_rows, f"{self.TANKS[self.sel][0]} tank", look.DIM, qx, q_cols)
        if self.note:
            cv.put(r0 + h - 2, 4, self.note, CYAN)

    def key(self, k):
        app = self.app
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if k in ("left", "right", "tab"):
            self.sel = 1 - self.sel
            self.note = ""
        elif k == "c":
            t = self._tank(self.TANKS[self.sel][0])
            if t:
                self.note = (f"{self.TANKS[self.sel][0]} tank address copied" if app.copy(t.address)
                             else "clipboard unavailable")
        elif k == "q":
            self.show_qr = not self.show_qr
        elif k == "esc":
            app.goto(Settings())


class UpdateScreen(Screen):
    """Newest release: notes, then install in place (installed build) or open the download page."""

    def __init__(self):
        self.busy = False
        self.msg = ""
        self.hint = "[I] install   [O] open download page   [C] check now   [A] auto-check on/off   [Esc] back"

    def draw(self, cv, r0, h):
        from . import __version__, updater
        app = self.app
        w = min(cv.w - 4, 104)
        c0 = (cv.w - w) // 2
        cv.box(r0, c0, h, w, "UPDATES", DIM, RED)
        cv.put(r0 + 2, c0 + 3, f"this version   {__version__}", WHITE)
        cv.put(r0 + 3, c0 + 3, "auto-check     " + ("on (every 6 h)" if app.cfg.get("update_check", True) else "off"),
               GREY)
        cv.put(r0 + 4, c0 + 3, "status         " + (app.update_status or "not checked yet"), GREY)
        y = r0 + 6
        u = app.update
        if not u:
            cv.put(y, c0 + 3, "You have the newest version.", GREEN)
        else:
            cv.put(y, c0 + 3, f"Methyl Wallet {u['version']} is available", CYAN)
            y += 2
            for ln in [ln for ln in u["notes"].splitlines() if ln.strip()][: max(0, h - 16)]:
                cv.put(y, c0 + 5, ln.replace("**", "")[: w - 8], GREY)
                y += 1
            y += 1
            mode = updater.install_mode()
            if mode == "installer":
                cv.put(y, c0 + 3, "[I] downloads the installer, checks its SHA-256, installs and reopens the wallet.",
                       WHITE)
                cv.put(y + 1, c0 + 3, "    Your wallet data is not touched. Windows asks for permission (UAC).", look.DIM)
            else:
                cv.put(y, c0 + 3, "This is the " + ("portable" if mode == "portable" else "source") +
                       " version - [O] opens the download page.", WHITE)
        if self.msg:
            cv.put(r0 + h - 2, c0 + 3, self.msg[: w - 6], YELLOW if "fail" in self.msg or "mismatch" in self.msg
                   else CYAN)

    def key(self, k):
        from . import updater
        app = self.app
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if self.busy:
            return
        if k == "c":
            self.msg = "checking…"

            def work():
                self.msg = "" if app.check_update_now() or app.update_status.startswith("checked") else app.update_status
            threading.Thread(target=work, daemon=True).start()
        elif k == "a":
            app.cfg["update_check"] = not app.cfg.get("update_check", True)
            save_config(app.cfg)
        elif k == "o":
            import webbrowser
            webbrowser.open(app.update["url"] if app.update else updater.PAGE)
            self.msg = "opened the release page in your browser"
        elif k == "i" and app.update:
            if updater.install_mode() != "installer":
                self.msg = "only the installed version updates itself - [O] opens the download page"
                return
            self.busy = True
            info, http = app.update, app.http

            def work():
                try:
                    path = updater.download(http, info, progress=lambda g, t: setattr(
                        self, "msg", f"downloading… {g * 100 // t if t else 0}%"))
                    self.msg = "verified - installing, the wallet reopens by itself"
                    app.lock(silent=True)
                    updater.launch_installer(path)
                    time.sleep(1.0)
                    app.quit()
                except Exception as e:
                    self.msg = f"update failed: {e}"
                    self.busy = False
            threading.Thread(target=work, daemon=True).start()
        elif k == "esc":
            app.goto(Settings())


class Checklist(Screen):
    """What still has to be proven on testnet before real money (unlocks mainnet when complete)."""

    def __init__(self, locked=False):
        self.locked = locked
        self.sel = 0
        self.hint = "[↑↓] select   [Esc] back"

    def draw(self, cv, r0, h):
        from . import checklist
        app = self.app
        it = checklist.items(app.store)
        d, n = checklist.progress(app.store)
        w = min(cv.w - 4, 104)
        c0 = (cv.w - w) // 2
        cv.box(r0, c0, min(h, len(it) + 10), w, "MAINNET LOCKED" if self.locked else "TESTNET CHECKLIST", DIM, RED)
        cv.put(r0 + 2, c0 + 3, "Real money only after every step below worked with test coins (worthless, free):", WHITE)
        bar = 40
        k = int(bar * d / n)
        cv.put(r0 + 3, c0 + 3, "━" * k, GREEN)
        cv.put(r0 + 3, c0 + 3 + k, "━" * (bar - k), look.FAINT)
        cv.put(r0 + 3, c0 + 5 + bar, f"{d} of {n}", GREEN if d == n else GREY)
        for i, (key, label, done, hint) in enumerate(it):
            y = r0 + 5 + i
            sel = i == self.sel
            cv.put(y, c0 + 3, "▶" if sel else " ", RED)
            cv.put(y, c0 + 5, "✓" if done else "·", GREEN if done else DIM)
            cv.put(y, c0 + 7, label, (WHITE if sel else GREY) if not done else GREEN)
        key, label, done, hint = it[self.sel]
        y = r0 + 6 + len(it)
        cv.put(y, c0 + 3, ("done" if done else "how: ") + ("" if done else hint)[: w - 12], CYAN if not done else GREEN)
        if d == n:
            cv.put(y + 2, c0 + 3, "All proven. Settings > Network now offers MAINNET.", GREEN)

    def key(self, k):
        from . import checklist
        n = len(checklist.items(self.app.store))
        if k == "up":
            self.sel = (self.sel - 1) % n
        elif k == "down":
            self.sel = (self.sel + 1) % n
        elif k in ("esc", "enter"):
            self.app.goto(Settings())


# =============================================================== app
class App:
    def __init__(self):
        self.cfg = load_config()
        if self.cfg.get("glass") == "clear":                  # 0.4 "clear ice" -> glassy ice
            self.cfg["glass"] = "glass"
        self.network = self.cfg.get("network", "test")
        if self.network == "main" and not (MAINNET_ENABLED or self.cfg.get("mainnet_unlocked")):
            self.network = "test"
        self.seed = None
        self.running = True
        self.screen = None
        self.last_input = time.monotonic()
        self.bal_cache = {}           # (asset, address) -> (units, wall_time)
        self.bal_err = {}             # (asset, address) -> error text
        self.refresh_status = "idle"
        self.last_refresh = 0.0
        self.gen = 0                  # bumps on lock / network switch: stale refresher results are dropped
        self.integrity_ok = False
        self.foreign = set()
        self.engines = {}             # BTC / LTC chain engines (phase 2)
        self.events = []              # new incoming payments waiting to be shown
        self.notify_q = []            # ("in", TxRec) / ("fwd", PlanRec) for desktop notifications
        self._notified_fwd = set()
        self.notifier = None
        self.update = None            # newer release info from updater.check(), or None
        self.update_status = ""
        self._wake = threading.Event()
        self.store = None
        self._open_network()                  # raises StoreLocked if another instance runs
        self.capsule = look.CapsuleView()
        self.capsule.theme = self.cfg.get("capsule", "classic")
        self.capsule.mode = self.cfg.get("panel", "capsule")
        self.win = None
        Screen.app = self

    # ------------------------------------------------------------ state
    def _open_network(self):
        if self.store:
            self.store.close()
        d = os.path.join(DATA, self.network)
        self.vault_path = os.path.join(d, "vault.json")
        self.store = Store(os.path.join(d, "wallet.json"), self.network)
        self.reconnect()
        self.bal_cache, self.bal_err = {}, {}

    def reconnect(self):
        from .chainmon import UTXO_CHAINS, Engine
        from .ethchain import EthEngine
        from .solchain import SolEngine
        with self.store.lock:
            self.gen += 1                     # running refresh stops using the old (e.g. non-Tor) client
            self.http = Http(self.store.settings.get("proxy"))
            self.prices = Prices(self.http)
            self.engines = {c: Engine(self, c) for c in UTXO_CHAINS}
            self.engines["SOL"] = SolEngine(self)
            self.engines["ETH"] = EthEngine(self)
        self.refresh_now()

    def switch_network(self, net):
        with self.store.lock:                 # no refresher commit can be in flight while we close
            self.lock(silent=True)
        self.network = net
        self.cfg["network"] = net
        save_config(self.cfg)
        self._open_network()
        self.goto(Unlock() if vault.exists(self.vault_path) else Welcome())

    def foreign_recs(self):
        return [a for a in self.store.addresses if a.address in self.foreign]

    def unlocked(self, words, restored=False):
        self._notified_fwd = {p.id for p in self.store.plans if p.kind == "forward" and p.state == "confirmed"}
        self.seed = derive.seed_from_mnemonic(words)
        self.last_input = time.monotonic()
        self.gen += 1
        sealed = self.store.attach_key(seal_key(self.seed, self.network))
        # every stored address must re-derive from this seed at its recorded index
        testnet = self.network == "test"
        self.foreign = {a.address for a in self.store.addresses
                        if a.asset not in derive.ASSETS or a.chain not in derive.CHAINS
                        or derive.chain_of(a.asset) != a.chain
                        or not isinstance(a.index, int) or a.index < 0
                        or a.branch not in (0, 1) or (a.branch and a.chain not in ("BTC", "LTC"))
                        or derive.derive(self.seed, a.chain, a.index, testnet, a.branch).address != a.address
                        or derive.path_for(a.chain, a.index, testnet, a.branch) != a.path}
        self.integrity_ok = sealed and not self.foreign
        if restored:
            with self.store.lock:
                self.store.restore_pending = True
                self.store.save()
        if self.store.restore_pending:                # also resumes a scan interrupted by quitting
            self.goto(RestoreScan())
        elif not self.integrity_ok:
            self.goto(IntegrityReview(sorted(self.foreign_recs(), key=lambda r: r.index),
                                      self.store.seal is None))
        else:
            self.goto(Dashboard())
        self.refresh_now()

    def lock(self, silent=False):
        with self.store.lock:
            for pl in self.store.plans:              # a send waiting for "SEND" is cancelled by locking
                if pl.state == "draft":
                    self.store.update_plan(pl, state="failed", error="cancelled: wallet was locked")
            self.seed = None
            self.gen += 1
            self.store.detach_key()
        if not silent:
            self.goto(Unlock())

    def quit(self):
        self.running = False

    def goto(self, screen):
        self.screen = screen

    # ------------------------------------------------------------ data
    def cached_balance(self, rec):
        """(units or None, stale flag)."""
        v = self.bal_cache.get((rec.asset, rec.address))
        if v is None:
            return None, (rec.asset, rec.address) in self.bal_err
        return v[0], time.time() - v[1] > STALE_SEC or (rec.asset, rec.address) in self.bal_err

    def total_balance(self, asset):
        tot, stale = 0, False
        for rec in self.store.addresses_for(asset):
            if rec.address in self.foreign:
                continue
            b, st = self.cached_balance(rec)
            tot += b or 0
            stale = stale or st or b is None
        return tot, stale and bool(self.store.addresses_for(asset))

    def refresh_now(self):
        self._wake.set()

    def _refresher(self):
        while self.running:
            gen, store, http, prices, network = self.gen, self.store, self.http, self.prices, self.network
            if self.seed is not None:
                self.refresh_status = "refreshing"
                prices.refresh(force=True)
                engines = dict(self.engines)
                ok = errs = 0
                for chain, eng in engines.items():
                    if self.gen != gen or self.seed is None:
                        break
                    try:
                        new = eng.sync(gen)
                        if self.gen == gen:
                            self.events.extend(new)
                            self.notify_q.extend(("in", ev) for ev in new if ev.direction == "in")
                            eng.autoforward(gen)
                            for pl in list(store.plans):            # forwards that just became final
                                if pl.kind == "forward" and pl.state == "confirmed" and pl.id not in self._notified_fwd:
                                    self._notified_fwd.add(pl.id)
                                    self.notify_q.append(("fwd", pl))
                        ok += 1
                    except Exception as e:
                        eng.error = str(e)[:100]
                        errs += 1
                recs = [r for r in store.addresses_for() if r.chain not in engines]
                for rec in recs:
                    if not self.running or self.gen != gen:
                        break
                    if rec.address in self.foreign:
                        continue
                    key = (rec.asset, rec.address)
                    try:
                        bal, received, hist = balances.balance(http, network, rec.asset, rec.address)
                    except Exception as e:
                        if self.gen == gen:
                            self.bal_err[key] = str(e)[:80]
                        errs += 1
                        continue
                    with store.lock:                         # check + commit atomically (N4)
                        if self.gen != gen:                  # locked / switched meanwhile: drop result
                            break
                        ok += 1
                        self.bal_cache[key] = (bal, time.time())
                        self.bal_err.pop(key, None)
                        changes = {}
                        if received is not None and received != rec.received:
                            changes["received"] = received
                        if rec.status == "fresh" and (bal > 0 or hist):
                            changes["status"] = "paid"
                        if changes:
                            store.update_address(rec, **changes)
                if self.gen == gen:
                    n = len([r for r in recs if r.address not in self.foreign]) + len(engines)
                    self.refresh_status = f"{ok}/{n} ok" + (f", {errs} failed" if errs else "")
                    if ok or not n:
                        self.last_refresh = time.time()
            self._wake.wait(REFRESH_SEC)
            self._wake.clear()

    # ------------------------------------------------------------ ui
    @property
    def aspect(self):
        return self.win.aspect if self.win else 2.0

    def copy(self, text):
        from .gui import Window
        return Window.copy(text)

    def paste(self):
        from .gui import Window
        return Window.paste()

    def status_text(self):
        if self.seed is None:
            return "", DIM
        live = self.store.live_plans()
        errs = [f"{c}: {e.error}" for c, e in self.engines.items() if e.error]
        ago = int(time.time() - self.last_refresh) if self.last_refresh else None
        st = ("synced " + (f"{ago}s ago" if ago < 120 else f"{ago // 60} min ago")) if ago is not None else "syncing…"
        if live:
            st = f"{len(live)} tx in flight  ·  " + st
        if errs:
            return errs[0][:60], YELLOW
        stale = ago is None or ago > STALE_SEC
        return st, (YELLOW if stale and self.store.addresses else DIM)

    def check_update_now(self):
        from . import updater
        try:
            self.update = updater.check(self.http)
            self.update_status = f"checked {time.strftime('%H:%M')}"
        except Exception as e:
            self.update_status = f"check failed: {str(e)[:50]}"
        return self.update

    def _update_checker(self):
        from . import updater
        time.sleep(8)                                         # let the intro + first sync go first
        while self.running:
            if self.cfg.get("update_check", True):
                self.check_update_now()
            for _ in range(updater.CHECK_EVERY):
                if not self.running:
                    return
                time.sleep(1)

    NOTICE_SEC = 6.0

    def notice(self, title, text, accent=GREEN):
        """In-window notice, drawn in the wallet's own style (a small box in the character grid)."""
        self.notices = (getattr(self, "notices", []) + [(title, text, accent, time.time())])[-2:]

    def _draw_notices(self, cv):
        now = time.time()
        self.notices = [n for n in getattr(self, "notices", []) if now - n[3] < self.NOTICE_SEC]
        y = 3
        for title, text, accent, t0 in self.notices:
            age = now - t0
            k = 1.0 if age < self.NOTICE_SEC - 1.0 else max(0.0, self.NOTICE_SEC - age)   # fade out
            w = max(len(title), len(text)) + 6
            x = cv.w - w - 3
            for r in range(4):                                  # clear what is underneath
                cv.put(y + r, x, " " * w)
            cv.box(y, x, 4, w, "", look.mix(look.BG, look.DIM, k))
            cv.put(y, x + 2, " ▐█", look.mix(look.BG, look.accent(self), k))
            cv.put(y, x + 5, "█▌ ", look.mix(look.BG, look.WHITE, k))
            cv.put(y + 1, x + 3, title, look.mix(look.BG, accent, k))
            cv.put(y + 2, x + 3, text, look.mix(look.BG, GREY, k))
            y += 5

    def flush_notifications(self):
        while self.notify_q:
            kind, x = self.notify_q.pop(0)
            if self.seed is None:
                continue
            accent = (120, 220, 150)
            if kind == "in":
                rec = self.store.find_address(x.address, x.asset)
                eur = fiat(x.fiat_eur) if x.fiat_eur is not None else ""
                pending = x.status != "confirmed"
                title = f"+{balances.fmt_amount(x.asset, x.amount)} {x.asset} " + ("incoming" if pending else "received")
                text = ("not final yet  ·  " if pending else "") + (f"≈ {eur}  ·  " if eur else "") \
                    + (rec.label if rec and rec.label else short(x.address, 8)) \
                    + ("  ·  testnet" if self.network == "test" else "")
                accent = YELLOW if pending else accent
                sound.play(self)
            else:
                dest = x.outputs[0]["address"]
                who = self.store.contact_name(dest) or short(dest, 8)
                title = f"Forwarded {balances.fmt_amount(x.asset, x.outputs[0]['value'])} {x.asset}"
                text = f"to {who}  ·  confirmed"
            if self.notifier:
                self.notifier.show(title, text, getattr(self.win, "win", None))
            if self.cfg.get("notify", True):
                self.notice(title, text, accent)

    def redraw(self):
        w, h = self.win.size() if self.win else (150, 44)
        sensitive = getattr(self.screen, "sensitive", False)
        if self.win:
            self.win.set_protected(sensitive)       # BEFORE the secret is drawn
        cv = Canvas(w, h)
        cv.pixel = self.win is not None             # pixel overlays (QR card, wordmark) - window only
        full = getattr(self.screen, "fullscreen", False)
        if full:
            self.screen.draw(cv, 0, h)
        else:
            look.header(self, cv)
            self.screen.draw(cv, 2, h - 4)
            st, col = self.status_text()
            look.footer(self, cv, getattr(self.screen, "hint", ""), st, col)
            self._draw_notices(cv)
        if self.win:
            self.win.draw(cv, cv.bgs, chrome=not full)
        return cv

    def _start_screen(self):
        if "glass" not in self.cfg:                           # first start: choose the look
            self.goto(LookPicker(self._start_screen))
            return
        self.goto(Unlock() if vault.exists(self.vault_path) else Welcome())

    def run(self, intro=True, window=None):
        from .gui import Window
        from .notify import Notifier
        self.win = window or Window(glass=self.cfg.get("glass", "off"))
        hwnd = None
        if os.name == "nt" and not self.win.headless:
            try:
                import pygame
                hwnd = pygame.display.get_wm_info().get("window")
            except Exception:
                hwnd = None
        self.notifier = Notifier(hwnd, self.cfg.get("notify", True))
        if intro:
            self.goto(look.IntroScreen(self, self._start_screen))
        else:
            self._start_screen()
        threading.Thread(target=self._refresher, daemon=True).start()
        threading.Thread(target=self._update_checker, daemon=True).start()
        try:
            while self.running and not self.win.closed:
                if self.events and self.seed is not None and type(self.screen).__name__ in (
                        "Dashboard", "AddressList", "AddressDetail", "ActivityList"):
                    from .ui_send import PaymentReport
                    ev = self.events.pop(0)
                    back = self.screen
                    self.goto(PaymentReport(ev, back=lambda b=back: b, fresh=True))
                    if ev.direction == "in":
                        self.win.confetti.palette = look.BLUE_PAIR if self.capsule.theme == "blue" else None
                        self.win.burst()                    # capsule confetti
                self.flush_notifications()
                frame_t = time.perf_counter()
                self.redraw()
                # 60 fps: wait for input only for what is left of this frame
                k = self.win.read_key(max(0.001, FRAME_SEC - (time.perf_counter() - frame_t)))
                if k == "quit":
                    break
                if k is None:
                    idle = time.monotonic() - self.last_input
                    if self.seed is not None and idle > self.store.settings["auto_lock_min"] * 60:
                        self.lock()
                    continue
                self.last_input = time.monotonic()
                self.screen.key(k)
        finally:
            self.running = False
            if self.notifier:
                self.notifier.close()
            self.store.close()
            self.win.close()


def main():
    try:
        app = App()
    except StoreLocked as e:
        msg = f"{e}. Close the other Methyl Wallet window first."
        if getattr(sys, "frozen", False) and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Methyl Wallet", 0x30)
        else:
            print(msg)
            input("Press Enter to close...")
        return
    app.run(intro="--no-intro" not in sys.argv)


if __name__ == "__main__":
    main()
