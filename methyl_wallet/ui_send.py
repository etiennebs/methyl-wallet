"""Payment report, activity list, send flow (BTC / LTC / SOL / USDC-SOL)."""
import os
import threading
import time

from . import balances, derive
from .app import (ASSET_INFO, Dashboard, Menu, Message, Prompt, Screen, contact_picks, fiat, forward_validator,
                  short)
from .chainmon import UTXO_CHAINS, explorer_tx
from .store import from_units, to_units
from .term import CYAN, DIM, GREEN, GREY, RED, WHITE, YELLOW
from .net import NetError
from .utxo import TxError

SENDABLE = UTXO_CHAINS + ("ETH", "USDC-ETH", "SOL", "USDC-SOL")
ACCOUNT_CHAINS = ("ETH", "SOL")


# ---------------------------------------------------------------- payment report
class PaymentReport(Screen):
    """Everything the chain says about one transaction (Codex R22: facts vs estimates)."""

    def __init__(self, tx, back, fresh=False):
        self.tx, self.back, self.fresh = tx, back, fresh
        self.note = ""
        self.hint = "[C] copy txid  [E] copy explorer link  [Enter/Esc] close"

    def draw(self, cv, r0, h):
        t, app = self.tx, self.app
        rec = app.store.find_address(t.address, t.asset)
        name, col = ASSET_INFO[t.asset]
        title = ("PAYMENT RECEIVED" if self.fresh else "TRANSACTION") if t.direction == "in" else "OUTGOING"
        cv.box(r0, 1, h, cv.w - 2, title, DIM, GREEN if t.direction == "in" else RED)
        sign = "+" if t.direction == "in" else "-"
        amt = f"{sign}{balances.fmt_amount(t.asset, t.amount)} {t.asset}"
        big = f"  {amt}  "
        cv.center(r0 + 2, big, GREEN if t.direction == "in" else RED)
        cv.center(r0 + 3, f"≈ {fiat(t.fiat_eur)}  /  {fiat(t.fiat_usd, '$')}   "
                          f"(estimate, {t.fiat_source or 'no price available'})", GREY)
        chain = derive.chain_of(t.asset)
        engine = app.engines.get(chain)
        conf = (engine.confirmations(t.block) if engine and t.block and chain in UTXO_CHAINS + ("ETH",)
                else t.confirmations)
        status = {"confirmed": f"confirmed ({conf} confirmation{'s' if conf != 1 else ''})",
                  "pending": "in mempool - not confirmed yet" if chain in UTXO_CHAINS
                             else "in a block, waiting for finality (~13 min)" if chain == "ETH"
                             else "confirmed by the cluster, not finalized yet", "orphaned": "ORPHANED - block was replaced",
                  }.get(t.status, t.status)
        rows = [
            ("coin", f"{name}  ({'testnet' if app.network == 'test' else 'mainnet'})"),
            ("status", status),
            ("txid", t.txid),
            ("block", f"{t.block}  {t.block_hash or ''}" if t.block else "-"),
            ("time", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t.time)) if t.time else "-"),
            ("to (yours)", f"{t.address}   #{rec.index if rec else '?'} {('· ' + rec.label) if rec and rec.label else ''}"),
            ("input addresses", ", ".join(t.counterparty[:3]) + (" …" if len(t.counterparty) > 3 else "") or "-"),
            ("", "(addresses that funded the tx - not necessarily the person who paid)"),
            ("network fee", f"{balances.fmt_amount(t.asset, t.fee)} {t.asset}  (whole transaction, paid by the sender)"
             if t.fee is not None and t.direction == "in" else
             (f"{balances.fmt_amount(t.asset, t.fee)} {t.asset}" if t.fee is not None else "-")),
            ("details", t.note or "-"),
            ("explorer", explorer_tx(app.network, chain, t.txid)),
        ]
        if rec and t.direction == "in":
            tgt = app.store.forward_target(rec)
            plan = next((p for p in app.store.plans if p.source == rec.address and p.kind == "forward"), None)
            fwd = ("off" if not tgt else
                   f"{plan.state} → {short(tgt, 12)}  (tx {short(plan.txid, 8)})" if plan else
                   f"waiting for {app.store.settings['min_conf'][chain]} confirmation(s) → {short(tgt, 12)}"
                   if app.store.settings["autoforward"] else f"auto-forward is OFF (target {short(tgt, 12)})")
            rows.append(("auto-forward", fwd))
        for i, (k, v) in enumerate(rows):
            cv.put(r0 + 5 + i, 4, f"{k:<16}", DIM)
            cv.put(r0 + 5 + i, 21, str(v)[: cv.w - 25], WHITE if k else DIM)
        if self.note:
            cv.put(r0 + h - 2, 4, self.note, CYAN)

    def key(self, k):
        k = k.lower() if isinstance(k, str) and len(k) == 1 else k
        if k == "c":
            self.note = "txid copied" if self.app.copy(self.tx.txid) else "clipboard unavailable"
        elif k == "e":
            url = explorer_tx(self.app.network, derive.chain_of(self.tx.asset), self.tx.txid)
            self.note = url + ("  (copied)" if self.app.copy(url) else "")
        elif k in ("enter", "esc"):
            self.app.goto(self.back() if callable(self.back) else self.back)


class ActivityList(Screen):
    def __init__(self):
        self.sel = 0
        self.note = ""
        self.hint = "[↑↓] select  [Enter] full report  [E] export CSV  [X] abandon a stuck send  [Esc] back"
        self.exporting = False

    def rows(self):
        return sorted(self.app.store.txs, key=lambda t: t.time or 0, reverse=True)

    def _export(self):
        """All transactions -> Documents\\methyl-wallet-...csv, EUR value at the time (background thread)."""
        from . import export
        app = self.app
        store, network, http = app.store, app.network, app.http
        data_dir = os.path.dirname(store.path)
        self.exporting = True
        self.note = "exporting…"

        def work():
            try:
                path, n = export.export(store, network, http, data_dir,
                                        progress=lambda i, n: setattr(self, "note", f"exporting… {i}/{n} (looking up EUR prices)"))
                self.note = f"exported {n} transaction(s) → {path}"
            except Exception as e:
                self.note = f"export failed: {e}"
            self.exporting = False
        threading.Thread(target=work, daemon=True).start()

    def draw(self, cv, r0, h):
        app = self.app
        cv.box(r0, 1, h, cv.w - 2, "ACTIVITY", DIM, RED)
        if self.note:
            cv.put(r0 + h - 2, 4, self.note[: cv.w - 8], CYAN)
        rows = self.rows()
        live = app.store.live_plans()
        y = r0 + 1
        if live:
            cv.put(y, 4, f"{len(live)} outgoing transaction(s) in flight:", YELLOW)
            for p in live[:3]:
                y += 1
                cv.put(y, 6, f"{p.kind:<8}{p.asset:<5}{balances.fmt_amount(p.asset, p.outputs[0]['value']):>16} → "
                             f"{short(p.outputs[0]['address'], 10)}  {p.state}  {p.error[:40]}", GREY)
            y += 1
        cv.put(y + 1, 4, f"{'when':<17}{'':<5}{'coin':<10}{'amount':>18}  {'status':<11}{'txid':<22}address", DIM)
        if not rows:
            cv.put(y + 3, 4, "No transactions yet.", GREY)
        self.sel = min(self.sel, max(0, len(rows) - 1))
        room = h - (y - r0) - 4
        top = max(0, self.sel - room + 1)
        for i, t in enumerate(rows[top: top + room]):
            yy = y + 2 + i
            on = top + i == self.sel
            arrow, col = ("◀ in", GREEN) if t.direction == "in" else ("▶ out", RED)
            when = time.strftime("%m-%d %H:%M", time.localtime(t.time)) if t.time else "-"
            cv.put(yy, 2, "▶" if on else " ", RED)
            cv.put(yy, 4, f"{when:<17}", GREY)
            cv.put(yy, 21, f"{arrow:<5}", col)
            cv.put(yy, 26, f"{t.asset:<10}{balances.fmt_amount(t.asset, t.amount):>18}  {t.status:<11}"
                           f"{short(t.txid, 9):<22}{short(t.address, 10)}", WHITE if on else GREY)

    def key(self, k):
        rows = self.rows()
        if k == "up":
            self.sel = max(0, self.sel - 1)
        elif k == "down":
            self.sel = min(len(rows) - 1, self.sel + 1)
        elif k == "enter" and rows:
            self.app.goto(PaymentReport(rows[self.sel], back=ActivityList))
        elif k in ("e", "E") and not self.exporting:
            self._export()
        elif k in ("x", "X"):
            stuck = [p for p in self.app.store.live_plans() if p.state in ("blocked", "signed")]
            if not stuck:
                self.note = "no stuck send"
                return
            p = stuck[0]
            try:
                self.app.engines[p.chain].abandon(p)
                self.note = f"abandoned {p.txid[:12]}… - its coins are free again"
            except Exception as e:
                self.note = str(e)
        elif k == "esc":
            self.app.goto(Dashboard())


# ---------------------------------------------------------------- send flow
class SendFlow:
    """Coin -> destination -> amount -> fee -> review (type SEND) -> broadcast."""

    def __init__(self, app, asset=None, source=None):
        self.app, self.asset, self.source = app, asset, source     # source: AddressRec or None (= all)
        self.dest = self.amount = self.feerate = None

    def start(self):
        if self.asset:
            return self.ask_dest()
        items = [(f"{a:<6} {ASSET_INFO[a][0]}", lambda a=a: self.pick(a),
                  f"spendable {balances.fmt_amount(a, self.spendable_total(a))}") for a in SENDABLE]
        self.app.goto(Menu("SEND - choose coin", items, lambda: self.app.goto(Dashboard()),
                           info=["Only confirmed funds are spent. ETH / SOL / USDC: one source address per",
                                 "transaction - the richest one, unless you send from a specific address."]))

    def pick(self, asset):
        self.asset = asset
        self.ask_dest()

    def engine(self):
        return self.app.engines[derive.chain_of(self.asset)]

    def addrs(self):
        return {self.source.address} if self.source else None

    def spendable_total(self, asset):
        e = self.app.engines.get(derive.chain_of(asset))
        if e is None:
            return 0
        if derive.chain_of(asset) in ACCOUNT_CHAINS:
            return e.available(asset)
        return sum(u["value"] for u in e.spendable(None))

    def ask_dest(self):
        app = self.app
        if self.asset not in SENDABLE:
            app.goto(Message("SEND", [f"Sending {self.asset} arrives in a later phase."], Dashboard()))
            return
        chain = derive.chain_of(self.asset)               # USDC-ETH / USDC-SOL validate as ETH / SOL
        base = forward_validator(app, chain)

        def val(t):
            if not t.strip() or t.strip().lower() == "none":
                return False, t, "enter a destination address"
            return base(t)
        frm = f"from {short(self.source.address, 12)} only" if self.source else "from all your addresses"
        app.goto(Prompt(f"SEND {self.asset}", "Destination address:", self.got_dest, lambda: app.goto(Dashboard()),
                        validator=val, picks=contact_picks(app, chain),
                        info=[frm + f" - spendable {balances.fmt_amount(self.asset, self.avail())} {self.asset}"]))

    def avail(self):
        if derive.chain_of(self.asset) in ACCOUNT_CHAINS:      # one source address per transaction
            return self.engine().max_single(self.asset, self.addrs())
        return sum(u["value"] for u in self.engine().spendable(self.addrs()))

    def got_dest(self, dest):
        self.dest = dest

        def val(t):
            t = t.strip().lower()
            if t in ("max", "all"):
                return True, None, ""
            try:
                v = to_units(self.asset, t)
            except ValueError as e:
                return False, t, str(e)
            if v <= 0:
                return False, t, "amount must be positive"
            if v > self.avail():
                return False, t, f"more than spendable ({balances.fmt_amount(self.asset, self.avail())})"
            return True, v, ""
        self.app.goto(Prompt(f"SEND {self.asset}", f"Amount in {self.asset} (or MAX):", self.got_amount,
                             lambda: self.app.goto(Dashboard()), validator=val,
                             info=[f"to {self.dest}"]))

    def got_amount(self, amount):
        self.amount = amount
        app = self.app
        if derive.chain_of(self.asset) in ACCOUNT_CHAINS:
            return self.got_fee(None)                   # SOL: exact fee; ETH: EIP-1559 from the node
        fees = self.engine().api.fees()
        items = []
        for k, label in (("fast", "fast (~next block)"), ("normal", "normal (~30 min)"), ("slow", "slow (~1 hour)")):
            items.append((label, lambda r=fees[k]: self.got_fee(r), f"{fees[k]} {'sat' if self.asset == 'BTC' else 'litoshi'}/vB"))
        app.goto(Menu(f"SEND {self.asset} - network fee", items, lambda: app.goto(Dashboard())))

    def got_fee(self, rate):
        self.feerate = rate
        app = self.app
        try:
            kw = {"asset": self.asset} if derive.chain_of(self.asset) in ACCOUNT_CHAINS else {}
            plan = self.engine().create_plan("send", self.dest, self.amount, rate, self.addrs(), state="draft", **kw)
        except (TxError, PermissionError, ValueError, NetError) as e:
            app.goto(Message("CANNOT SEND", [str(e)], Dashboard(), YELLOW))
            return
        app.goto(SendReview(self, plan))


class SendReview(Screen):
    """The plan is already signed and saved, but NOT broadcast. Typing SEND broadcasts it;
    Esc cancels it (the reservation is released, nothing left the wallet)."""

    def __init__(self, flow, plan):
        self.flow, self.plan = flow, plan
        self.typed = ""
        self.hint = "type SEND + [Enter] to broadcast   [Esc] cancel (nothing is sent)"

    def draw(self, cv, r0, h):
        p, app = self.plan, self.flow.app
        a = p.asset
        send = p.outputs[0]["value"]
        cv.box(r0, 1, h, cv.w - 2, "REVIEW - NOTHING HAS BEEN SENT YET", DIM, YELLOW)
        rows = [
            ("network", "TESTNET (test coins)" if app.network == "test" else "MAINNET - REAL MONEY"),
            ("send", f"{balances.fmt_amount(a, send)} {a}   ≈ {fiat(app.prices.value(a, send, 'eur'))}"
                     f" / {fiat(app.prices.value(a, send, 'usd'), '$')}"),
            ("to", p.outputs[0]["address"] + (f"   ({app.store.contact_name(p.outputs[0]['address'])})"
                                               if app.store.contact_name(p.outputs[0]["address"]) else "")),
            ("fee", self._fee_text(p, send)),
            ("from", f"{len(p.inputs)} coin(s) on " + ", ".join(sorted({short(i['address'], 8) for i in p.inputs}))),
        ]
        chg = [o for o in p.outputs if o["change"]]
        if chg:
            rows.append(("change", f"{balances.fmt_amount(a, chg[0]['value'])} {a} → your new change address "
                                   f"{short(chg[0]['address'], 10)}"))
        if p.chain == "ETH":
            rows.append(("nonce", f"{p.meta.get('nonce')}  (gas limit {p.vsize:,}, max {p.feerate / 1e9:.2f} gwei)"))
            if a == "ETH" and p.meta.get("remainder"):
                rows.append(("left behind", f"{balances.fmt_amount('ETH', p.meta['remainder'])} ETH (unused fee budget)"))
            rows.append(("total out", f"{balances.fmt_amount(a, send)} {a}" + (f" + at most {balances.fmt_amount('ETH', p.fee)} ETH fee" if a != "ETH" else f" + at most {balances.fmt_amount('ETH', p.fee)} ETH fee")))
        elif p.chain == "SOL":
            payer = p.meta.get("payer")
            if payer and payer != p.meta.get("from"):
                rows.append(("fee payer", f"gas tank {short(payer, 8)} (fee + {balances.fmt_amount('SOL', p.meta.get('rent', 0))} SOL token-account rent)"))
            rows.append(("valid until", f"block height {p.meta.get('last_valid')} (~1 min, then it can never execute)"))
            rows.append(("total out", f"{balances.fmt_amount(a, send)} {a}" + (f" + {balances.fmt_amount('SOL', p.fee)} SOL fee" if a != "SOL" else f" (+ fee = {balances.fmt_amount(a, send + p.fee)})")))
        else:
            rows.append(("total out", f"{balances.fmt_amount(a, send + p.fee)} {a}"))
        for i, (k, v) in enumerate(rows):
            cv.put(r0 + 2 + i * 2, 4, f"{k:<12}", DIM)
            cv.put(r0 + 2 + i * 2, 17, v, RED if k == "network" and app.network == "main" else WHITE)
        y = r0 + 4 + len(rows) * 2
        cv.put(y, 4, "Check the destination character by character:", GREY)
        dst = p.outputs[0]["address"]
        cv.put(y + 1, 6, dst[:6], YELLOW)
        cv.put(y + 1, 6 + 6, dst[6:-6], GREY)
        cv.put(y + 1, 6 + len(dst) - 6, dst[-6:], YELLOW)
        cv.put(y + 3, 4, "> " + self.typed + "█", CYAN)

    @staticmethod
    def _fee_text(p, send):
        if p.chain == "SOL":
            return f"{balances.fmt_amount('SOL', p.fee)} SOL  (exact, from getFeeForMessage)"
        if p.chain == "ETH":
            return (f"at most {balances.fmt_amount('ETH', p.fee)} ETH  (you pay the actual gas price, "
                    f"usually less)")
        a = p.asset
        return (f"{balances.fmt_amount(a, p.fee)} {a}  ({p.feerate} /vB, {p.vsize} vB, "
                f"{100 * p.fee / max(send, 1):.2f}% of amount)")

    def key(self, k):
        app = self.flow.app
        if k == "esc":
            app.store.update_plan(self.plan, state="failed", error="cancelled by user before broadcast")
            app.goto(Message("CANCELLED", ["Nothing was sent. The coins are free again."], Dashboard(), GREY))
        elif k == "backspace":
            self.typed = self.typed[:-1]
        elif k == "enter":
            if self.typed.strip() != "SEND":
                self.typed = ""
                return
            eng = self.flow.engine()
            res = SendResult(self.plan)
            app.goto(res)
            threading.Thread(target=lambda: (eng.send(self.plan), setattr(res, "done", True)), daemon=True).start()
        elif isinstance(k, str) and len(k) == 1 and k.isprintable():
            self.typed += k


class SendResult(Screen):
    hint = "[Enter] back to dashboard   [B] save destination to address book"

    def __init__(self, plan):
        self.plan, self.done = plan, False

    def draw(self, cv, r0, h):
        p = self.plan
        cv.box(r0 + 2, 1, 10, cv.w - 2, "SENDING", DIM, RED)
        if not self.done:
            cv.put(r0 + 4, 4, "broadcasting…", CYAN)
            return
        ok = p.state == "broadcast"
        cv.put(r0 + 4, 4, "SENT - waiting for confirmation" if ok else
               ("outcome unknown - the wallet will check and re-send the SAME transaction automatically"
                if p.state == "signed" else
                "REFUSED by the node - it frees itself when its blockhash expires (Activity to abandon)"
                if p.state == "blocked" and p.chain == "SOL" else
                "REFUSED by the node - Activity lets you abandon it (its nonce is reused, so it can never "
                "run twice)" if p.state == "blocked" and p.chain == "ETH" else f"FAILED: {p.error}"),
               GREEN if ok else YELLOW)
        cv.put(r0 + 6, 4, "txid", DIM)
        cv.put(r0 + 6, 12, p.txid, WHITE)
        cv.put(r0 + 7, 4, "link", DIM)
        cv.put(r0 + 7, 12, explorer_tx(self.app.network, p.chain, p.txid), GREY)
        if p.error and p.state != "failed":
            cv.put(r0 + 9, 4, p.error[: cv.w - 8], GREY)

    def key(self, k):
        app = self.app
        dest = self.plan.outputs[0]["address"]
        if self.done and isinstance(k, str) and k.lower() == "b" and not app.store.contact_name(dest):
            from .app import add_contact_flow
            add_contact_flow(app, lambda: app.goto(Dashboard()), chain=self.plan.chain, address=dest)
        elif self.done and k in ("enter", "esc"):
            app.goto(Dashboard())


__all__ = ["PaymentReport", "ActivityList", "SendFlow"]
_ = (from_units, GREY)
