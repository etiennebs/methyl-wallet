"""BTC / LTC engine: payment monitor, durable send plans, auto-forward.

Rules from the Codex design review that live here:
  R2  every outgoing tx is a PlanRec persisted with its exact signed bytes before
      broadcast; inputs of live plans are reserved; an unknown broadcast outcome
      is reconciled (status lookup -> rebroadcast the IDENTICAL bytes), never
      treated as failure; a plan only fails when an input is provably spent
      elsewhere or the node definitively rejects it.
  R10 forward only individually eligible (>= min_conf), unreserved outputs.
  R11 confirmations are re-checked against the canonical block hash; orphaned
      events go back to pending.
  R16 history is paginated until a known confirmed tx.
  R20 automation pauses when the chain view is stale or the backend is on the
      wrong chain (genesis check).
  R21 minimum net proceeds, % and absolute fee caps, failure budget, no self-forward.
  R22 the report separates observed input addresses, tx-wide fee and an
      ESTIMATED fiat value with source + time.
"""
import threading
import time

from . import derive as D
from .net import EXPLORERS, NetError
from .store import AddressRec, PlanRec, TxRec, from_units
from .utxo import (BroadcastRejected, Esplora, TxError, build_and_sign, dust_threshold, new_plan_id,
                   script_for, select)
from .validate import validate

UTXO_CHAINS = ("BTC", "LTC")
REORG_DEPTH = 6
STALE_SEC = 180
MAX_FORWARD_FAILS_PER_DAY = 3
MAX_REBROADCASTS = 12


class Engine:
    """One per UTXO chain. All network I/O runs in the refresher thread except
    create_plan/broadcast, which the UI runs in a worker thread."""

    planner_lock = threading.Lock()          # one planner for all chains (no conflicting plans)

    def __init__(self, app, chain):
        self.app, self.chain = app, chain
        self.network = app.network
        self.api = Esplora(app.http, chain, app.network)
        self.utxos = {}                      # address -> list of esplora utxo dicts
        self.tip_height = None
        self.last_ok = 0.0
        self.identity_ok = None
        self.error = ""

    # ------------------------------------------------------------ helpers
    @property
    def store(self):
        return self.app.store

    def fresh(self):
        return self.identity_ok and time.time() - self.last_ok < STALE_SEC

    def confirmations(self, height):
        if not height or self.tip_height is None:
            return 0
        return max(0, self.tip_height - height + 1)

    def recs(self):
        return [a for a in self.store.addresses_for() if a.chain == self.chain and a.address not in self.app.foreign]

    # ------------------------------------------------------------ sync
    def sync(self, gen):
        """Refresh tip, history, utxos, plans. Returns list of NEW incoming TxRecs (for reports)."""
        if self.identity_ok is None:
            try:
                self.api.verify_identity()
                self.identity_ok = True
            except Exception as e:
                self.identity_ok = None if isinstance(e, NetError) and "wrong chain" not in str(e) else False
                self.error = str(e)[:100]
                return []
        if self.identity_ok is False:
            return []
        h, _ = self.api.tip()
        self.tip_height = h
        self._reconcile_plans(gen)               # first, so address statuses see final plan states
        own_plan_txids = {p.txid for p in self.store.plans if p.chain == self.chain}
        new_in = []
        for rec in self.recs():
            if self.app.gen != gen:
                return []
            known = {t.txid for t in self.store.txs if t.address == rec.address and t.status == "confirmed"
                     and self.confirmations(t.block) >= REORG_DEPTH}
            txs = self.api.address_txs(rec.address, stop_txids=frozenset(known))
            utxos = self.api.utxos(rec.address)
            with self.store.lock:
                if self.app.gen != gen:
                    return []
                self.utxos[rec.address] = utxos
                for tx in txs:
                    ev = self._event(rec, tx, own_plan_txids)
                    if ev is None:
                        continue
                    is_new = self.store.upsert_tx(ev)
                    recent = ev.status == "pending" or (ev.time or 0) >= rec.created - 3600
                    if is_new and recent and ev.direction == "in" and tx["txid"] not in own_plan_txids                             and rec.branch == 0:
                        new_in.append(ev)          # history found by a restore is recorded, not popped up
                self._update_status(rec)
        self._check_reorgs(gen)
        self.last_ok = time.time()
        self.error = ""
        return new_in

    def _event(self, rec, tx, own_plan_txids):
        received = sum(v["value"] for v in tx["vout"] if v.get("scriptpubkey_address") == rec.address)
        spent = sum(v["prevout"]["value"] for v in tx["vin"]
                    if v.get("prevout") and v["prevout"].get("scriptpubkey_address") == rec.address)
        if not received and not spent:
            return None
        st = tx["status"]
        direction = "in" if received >= spent else "out"
        amount = received - spent if direction == "in" else spent - received
        inputs = sorted({v["prevout"]["scriptpubkey_address"] for v in tx["vin"]
                         if v.get("prevout") and v["prevout"].get("scriptpubkey_address")})
        prev = next((t for t in self.store.txs if (t.asset, t.txid, t.direction, t.address) ==
                     (rec.asset, tx["txid"], direction, rec.address)), None)
        eur = usd = None
        src = ""
        if prev and prev.fiat_source:
            eur, usd, src = prev.fiat_eur, prev.fiat_usd, prev.fiat_source
        elif self.app.prices.stamp:
            eur = self.app.prices.value(rec.asset, amount, "eur")
            usd = self.app.prices.value(rec.asset, amount, "usd")
            src = "CoinGecko " + time.strftime("%Y-%m-%d %H:%M", time.localtime(self.app.prices.stamp))
        kind = "change" if rec.branch == 1 else ("own" if tx["txid"] in own_plan_txids else "")
        return TxRec(
            asset=rec.asset, txid=tx["txid"], direction=direction, address=rec.address, amount=amount,
            fee=tx.get("fee"), fee_asset=rec.asset, counterparty=inputs,
            block=st.get("block_height"), block_hash=st.get("block_hash"),
            time=st.get("block_time") or (prev.time if prev and prev.time else time.time()),
            confirmations=self.confirmations(st.get("block_height")),
            status="confirmed" if st["confirmed"] else "pending",
            fiat_eur=eur, fiat_usd=usd, fiat_source=src,
            note=f"vsize {tx.get('weight', 0) // 4} vB, {len(tx['vin'])} in / {len(tx['vout'])} out" + (f", {kind}" if kind else ""),
        )

    def _update_status(self, rec):
        bal = sum(u["value"] for u in self.utxos.get(rec.address, []))
        received = sum(t.amount for t in self.store.txs if t.address == rec.address and t.direction == "in"
                       and t.status in ("pending", "confirmed"))
        changes = {}
        if received != rec.received:
            changes["received"] = received
        live_fwd = any(p.source == rec.address and p.state in ("signed", "broadcast") for p in self.store.plans)
        done_fwd = any(p.source == rec.address and p.state == "confirmed" for p in self.store.plans)
        if rec.branch == 0:
            status = rec.status
            if live_fwd:
                status = "forwarding"
            elif bal > 0:
                status = "paid"
            elif done_fwd:
                status = "forwarded"
            elif received > 0:
                status = "empty"
            if status != rec.status:
                changes["status"] = status
        elif bal == 0 and received and rec.status != "empty":
            changes["status"] = "empty"
        elif bal > 0 and rec.status == "fresh":
            changes["status"] = "paid"
        if changes:
            self.store.update_address(rec, **changes)
        self.app.bal_cache[(rec.asset, rec.address)] = (bal, time.time())
        self.app.bal_err.pop((rec.asset, rec.address), None)

    def _check_reorgs(self, gen):
        """R11: recent confirmed events must still be in the canonical chain."""
        recent = [t for t in self.store.txs if D.chain_of(t.asset) == self.chain and t.status == "confirmed"
                  and t.block and self.confirmations(t.block) < REORG_DEPTH]
        for t in recent:
            if self.app.gen != gen:
                return
            try:
                if self.api.block_hash(t.block) == t.block_hash:
                    continue
                st = self.api.tx_status(t.txid)
            except Exception:
                continue
            with self.store.lock:
                if st and st.get("confirmed"):
                    t.block, t.block_hash = st["block_height"], st["block_hash"]
                    t.note += " (re-mined after reorg)"
                else:
                    t.status, t.block, t.block_hash = ("pending" if st else "orphaned"), None, None
                self.store.upsert_tx(t)

    # ------------------------------------------------------------ plans
    def _reconcile_plans(self, gen):
        for p in self.store.live_plans(self.chain):
            if self.app.gen != gen:
                return
            try:
                st = self.api.tx_status(p.txid)
            except Exception:
                continue
            if st and st.get("confirmed"):
                self.store.update_plan(p, state="confirmed", block=st["block_height"], block_hash=st["block_hash"])
            elif st:
                if p.state != "broadcast":
                    self.store.update_plan(p, state="broadcast")
            else:
                conflict = self._input_conflict(p)
                if conflict:
                    self.store.update_plan(p, state="failed", error=f"input spent by {conflict[:16]}…")
                elif p.attempts < MAX_REBROADCASTS:
                    self._broadcast(p)            # identical bytes, never a new signature

    def _input_conflict(self, p):
        for i in p.inputs:
            try:
                o = self.api._get(f"/tx/{i['txid']}/outspend/{i['vout']}").json()
            except Exception:
                return None
            if o.get("spent") and o.get("txid") != p.txid:
                return o.get("txid", "?")
        return None

    def _broadcast(self, p):
        try:
            txid = self.api.broadcast(p.raw_hex)
            if txid != p.txid:
                self.store.update_plan(p, state="failed", error=f"node returned unexpected txid {txid[:16]}")
                return
            self.store.update_plan(p, state="broadcast", attempts=p.attempts + 1, error="")
        except BroadcastRejected as e:
            msg = str(e)
            if "already" in msg.lower() or "txn-already" in msg.lower():
                self.store.update_plan(p, state="broadcast", attempts=p.attempts + 1)
            elif self._input_conflict(p) or "missing" in msg.lower() or "conflict" in msg.lower():
                self.store.update_plan(p, state="failed", attempts=p.attempts + 1, error=msg)
            else:
                # rejected for a policy reason: keep the reservation, show the error, retry later
                self.store.update_plan(p, attempts=p.attempts + 1, error=msg)
        except NetError as e:
            self.store.update_plan(p, attempts=p.attempts + 1, error=str(e)[:120])   # outcome unknown

    def spendable(self, addresses=None, min_conf=1):
        reserved = self.store.reserved_outpoints(self.chain)
        out = []
        for rec in self.recs():
            if addresses is not None and rec.address not in addresses:
                continue
            for u in self.utxos.get(rec.address, []):
                st = u["status"]
                conf = self.confirmations(st.get("block_height")) if st.get("confirmed") else 0
                if conf < min_conf or (u["txid"], u["vout"]) in reserved:
                    continue
                out.append({"txid": u["txid"], "vout": u["vout"], "value": u["value"], "address": rec.address,
                            "index": rec.index, "branch": rec.branch, "confirmations": conf})
        return out

    def create_plan(self, kind, dest, amount, feerate, addresses=None, min_conf=1, source="", state="signed"):
        """Select, sign, persist. Returns PlanRec. Does NOT broadcast.
        state='draft' for user sends awaiting confirmation (never auto-broadcast)."""
        app = self.app
        if app.seed is None:
            raise TxError("wallet is locked")
        ok, dest, msg = validate(self.chain, dest, self.network)
        if not ok:
            raise TxError(msg)
        if self.store.find_address(dest):
            if kind == "forward":
                raise TxError("forward target is one of this wallet's own addresses")
        with Engine.planner_lock:
            utxos = self.spendable(addresses, min_conf)
            dest_script = script_for(self.chain, self.network, dest)
            change_rec = None
            change_script = script_for(self.chain, self.network,
                                       D.derive(app.seed, self.chain, self.store.next_change[self.chain],
                                                self.network == "test", 1).address)
            sel = select(utxos, self.chain, feerate, dest_script, amount, change_script)
            total_in = sum(u["value"] for u in sel["inputs"])
            s = self.store.settings
            if sel["fee"] > s["fee_cap_abs"][self.chain]:
                raise TxError(f"fee {sel['fee']} exceeds the absolute cap {s['fee_cap_abs'][self.chain]}")
            if sel["fee"] > sel["send"] * s["fee_cap_pct"] / 100:
                raise TxError(f"fee is {100 * sel['fee'] / max(sel['send'], 1):.1f}% of the amount "
                              f"(cap {s['fee_cap_pct']}%)")
            outputs = [(dest, sel["send"])]
            if sel["change"]:
                idx = self.store.reserve_change_index(self.chain)
                k = D.derive(app.seed, self.chain, idx, self.network == "test", 1)
                if script_for(self.chain, self.network, k.address) != change_script:
                    raise TxError("change address changed during planning - retry")
                change_rec = AddressRec(asset=self.chain, chain=self.chain, index=idx, address=k.address,
                                        path=k.path, created=time.time(), label="change", forward_to="", branch=1)
                outputs.append((k.address, sel["change"]))
            keys = {}
            for u in sel["inputs"]:
                k = D.derive(app.seed, self.chain, u["index"], self.network == "test", u["branch"])
                if k.address != u["address"]:
                    raise TxError("input address does not re-derive from the seed - refusing to sign")
                keys[u["address"]] = k.privkey
            raw, txid, vsize = build_and_sign(self.chain, self.network, sel["inputs"], outputs, keys,
                                              locktime=self.tip_height or 0)
            assert total_in == sum(v for _, v in outputs) + sel["fee"]
            plan = PlanRec(id=new_plan_id(), asset=self.chain, chain=self.chain, kind=kind,
                           inputs=[{k2: u[k2] for k2 in ("txid", "vout", "value", "address", "index", "branch")}
                                   for u in sel["inputs"]],
                           outputs=[{"address": a, "value": v, "change": bool(change_rec and a == change_rec.address)}
                                    for a, v in outputs],
                           fee=sel["fee"], feerate=round(sel["fee"] / vsize, 2), vsize=vsize, raw_hex=raw,
                           txid=txid, created=time.time(), updated=time.time(), source=source, state=state)
            if change_rec:
                self.store.add_address(change_rec)
            self.store.add_plan(plan)                  # durable before broadcast
            return plan

    def send(self, plan):
        """User typed SEND: draft -> signed (durable) -> broadcast."""
        if plan.state == "draft":
            self.store.update_plan(plan, state="signed")
        self._broadcast(plan)
        return plan

    # ------------------------------------------------------------ auto-forward
    def autoforward(self, gen):
        app, s = self.app, self.store.settings
        if not (s["autoforward"] and app.integrity_ok and self.store.approved and app.seed is not None
                and self.fresh() and app.gen == gen):
            return []
        made = []
        fees = self.api.fees()
        for rec in self.recs():
            if rec.branch != 0 or app.gen != gen:
                continue
            target = self.store.forward_target(rec)
            if not target or target == rec.address:
                continue
            if any(p.source == rec.address and p.state in ("signed", "broadcast") for p in self.store.plans):
                continue
            day = time.time() - 86400
            fails = sum(1 for p in self.store.plans if p.source == rec.address and p.state == "failed"
                        and p.updated > day)
            if fails >= MAX_FORWARD_FAILS_PER_DAY:
                continue
            elig = self.spendable({rec.address}, s["min_conf"][self.chain])
            if not elig:
                continue
            ok, norm, msg = validate(self.chain, target, self.network)      # re-checked at signing time
            if not ok:
                self.error = f"forward target for {rec.address[:12]}… is invalid: {msg}"
                continue
            dest_script = script_for(self.chain, self.network, norm)
            try:
                sel = select(elig, self.chain, fees["normal"], dest_script, None)
            except TxError:
                continue
            if sel["send"] < max(3 * sel["fee"], dust_threshold(self.chain, dest_script)):
                continue                       # R21: minimum net proceeds - leave it for a manual sweep
            try:
                plan = self.create_plan("forward", target, None, fees["normal"], {rec.address},
                                        s["min_conf"][self.chain], source=rec.address)
            except TxError as e:
                self.error = f"forward {rec.address[:12]}…: {e}"
                continue
            self._broadcast(plan)
            made.append(plan)
            self._update_status(rec)
        return made


def explorer_tx(network, chain, txid):
    return EXPLORERS[network][chain].format(txid)


def fmt_units(asset, n):
    from .balances import fmt_amount
    return fmt_amount(asset, n)


__all__ = ["Engine", "UTXO_CHAINS", "explorer_tx", "from_units", "fmt_units"]
