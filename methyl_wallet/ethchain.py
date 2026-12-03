"""Ethereum + USDC (ERC-20) engine: payment monitor, durable sends, auto-forward, gas tank.

Codex design review rules that live here:
  R8  chain identity: eth_chainId must be 1 (main) / 11155111 (Sepolia).
  R11 unattended forwarding only moves what is final: the amount comes from the
      balance at the `finalized` block (never more than the latest balance).
  R12 EIP-1559; MAX is conservative: value = balance - gas * maxFeePerGas, so
      the unused part of the fee budget stays behind (it is shown as a remainder).
      Every plan stores its nonce; the identical signed bytes are rebroadcast
      until a receipt exists or the nonce is used by something else (then the
      plan is final: 'never executed'). One in-flight plan per address.
  R13 gas tank (index 0): a USDC forward from an address without ETH is staged
      as (1) a durable top-up plan tank -> address for exactly the gas budget,
      (2) once that is final, the USDC transfer itself. Budgets: per day and per
      top-up. The tank is never forwarded and is skipped by "send from all".
  R17 history = direct ETH transfers seen while the wallet runs (block scan from
      a persisted cursor) + every USDC Transfer log. Balances are always exact
      (eth_getBalance / balanceOf), history is labelled "direct transfers only".
  R18 USDC logs: pinned contract + Transfer topic + padded owner topic, grouped
      per (tx, address), receipts must have status 1.
"""
import time

from eth_account import Account

from . import derive as D
from .net import ENDPOINTS, USDC, NetError
from .store import LIVE_PLAN_STATES, AddressRec, PlanRec, TxRec
from .utxo import TxError, new_plan_id
from .validate import validate

CHAIN_IDS = {"main": 1, "test": 11155111}
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TANK_INDEX = D.GAS_TANK_INDEX
STALE_SEC = 180
MAX_FORWARD_FAILS_PER_DAY = 3
BLOCKS_PER_SYNC = 40               # direct-transfer scan budget per refresh (~8 minutes of blocks)
LOG_CHUNK = 1000                   # eth_getLogs window
MAX_LOG_BLOCKS = 20_000            # per refresh; larger gaps are caught up over several refreshes
GAS_ETH = 21_000
GAS_HEADROOM = 1.25                # token transfer gas limit = estimate * headroom
MIN_USDC_FORWARD = {"main": 5_000_000, "test": 1_000_000}      # 5 USDC / 1 test USDC
TANK_TOPUP_CAP = {"main": 2_000_000_000_000_000, "test": 5_000_000_000_000_000}   # 0.002 / 0.005 ETH
TANK_DAILY = {"main": 10_000_000_000_000_000, "test": 50_000_000_000_000_000}     # 0.01 / 0.05 ETH


def _hex(n):
    return hex(int(n))


def _pad(addr):
    return "0x" + addr[2:].lower().rjust(64, "0")


def _unpad(topic):
    return "0x" + topic[-40:]


def erc20_transfer_data(to, amount):
    return "0xa9059cbb" + to[2:].lower().rjust(64, "0") + hex(amount)[2:].rjust(64, "0")


def checksum(addr):
    from eth_utils import to_checksum_address
    return to_checksum_address(addr)


# ----------------------------------------------------------------- RPC
class EthRpc:
    def __init__(self, http, network):
        self.http, self.network = http, network
        self.url = ENDPOINTS[network]["ETH"]
        self.usdc = USDC[network]["ETH"]

    def call(self, method, params=None):
        return self.http.rpc(self.url, method, params or [])

    def verify_identity(self):
        cid = int(self.call("eth_chainId"), 16)
        if cid != CHAIN_IDS[self.network]:
            raise NetError(f"ETH backend is on the wrong chain (chainId {cid})")

    def head(self):
        return int(self.call("eth_blockNumber"), 16)

    def finalized(self):
        b = self.call("eth_getBlockByNumber", ["finalized", False])
        return int(b["number"], 16) if b else 0

    def block(self, n):
        return self.call("eth_getBlockByNumber", [_hex(n), True])

    def balance(self, addr, tag="latest"):
        return int(self.call("eth_getBalance", [addr, tag]), 16)

    def usdc_balance(self, addr, tag="latest"):
        data = "0x70a08231" + addr[2:].lower().rjust(64, "0")
        return int(self.call("eth_call", [{"to": self.usdc, "data": data}, tag]), 16)

    def nonce(self, addr, tag="latest"):
        return int(self.call("eth_getTransactionCount", [addr, tag]), 16)

    def fees(self):
        """(maxFeePerGas, maxPriorityFeePerGas) in wei: 2 x base fee + tip."""
        base = int(self.call("eth_getBlockByNumber", ["latest", False])["baseFeePerGas"], 16)
        try:
            tip = int(self.call("eth_maxPriorityFeePerGas"), 16)
        except NetError:
            tip = 1_500_000_000
        tip = max(tip, 1_000_000)
        return 2 * base + tip, tip

    def estimate(self, tx):
        return int(self.call("eth_estimateGas", [tx]), 16)

    def code(self, addr):
        return self.call("eth_getCode", [addr, "latest"])

    def logs(self, frm, to, topics):
        return self.call("eth_getLogs", [{"address": self.usdc, "fromBlock": _hex(frm), "toBlock": _hex(to),
                                          "topics": topics}])

    def receipt(self, h):
        return self.call("eth_getTransactionReceipt", [h])

    def tx(self, h):
        return self.call("eth_getTransactionByHash", [h])

    def send(self, raw):
        """Returns the hash. 'already known' counts as accepted. A JSON-RPC refusal raises
        TxError (definitive); a transport failure raises NetError (outcome unknown)."""
        try:
            return self.call("eth_sendRawTransaction", [raw])
        except NetError as e:
            m = str(e)
            if "eth_sendRawTransaction:" not in m:
                raise
            low = m.lower()
            if "already known" in low or "known transaction" in low:
                return None
            raise EthRejected(m[:200]) from None


class EthRejected(TxError):
    """The node refused the transaction (nonce too low, insufficient funds, underpriced...)."""


# ----------------------------------------------------------------- engine
class EthEngine:
    chain = "ETH"

    def __init__(self, app):
        self.app = app
        self.network = app.network
        self.api = EthRpc(app.http, app.network)
        self.head = None
        self.final = None
        self.last_ok = 0.0
        self.identity_ok = None
        self.error = ""
        self.balances = {}                    # (asset, addr) -> latest units
        self.final_bal = {}                   # (asset, addr) -> units at the finalized block
        self.eth_on = {}                      # addr -> ETH (latest) on any of our addresses (USDC gas)
        self.direct_caught_up = False         # block scan reached the head (balance-change events allowed)

    @property
    def store(self):
        return self.app.store

    def fresh(self):
        return self.identity_ok and time.time() - self.last_ok < STALE_SEC

    def confirmations(self, block):
        if not block or self.head is None:
            return 0
        return max(0, self.head - block + 1)

    def recs(self):
        return [a for a in self.store.addresses_for() if a.chain == "ETH" and a.address not in self.app.foreign]

    def tank(self):
        return next((a for a in self.recs() if a.index == TANK_INDEX and a.asset == "ETH"), None)

    def _lower_map(self):
        m = {}
        for r in self.recs():
            m.setdefault(r.address.lower(), []).append(r)
        return m

    # ------------------------------------------------------------ sync
    def sync(self, gen):
        if self.identity_ok is None:
            try:
                self.api.verify_identity()
                self.identity_ok = True
            except NetError as e:
                self.identity_ok = False if "wrong chain" in str(e) else None
                self.error = str(e)[:100]
                return []
        if not self.identity_ok:
            return []
        self.head = self.api.head()
        self.final = self.api.finalized()
        self._reconcile_plans(gen)
        recs = self.recs()
        if not recs:
            self.last_ok, self.error = time.time(), ""
            return []
        own = {p.txid.lower() for p in self.store.plans if p.chain == "ETH"}
        events = self._scan_usdc(recs) + self._scan_direct(recs)
        new_in = []
        failed = []
        seen_in = {ev.address for ev, _ in events if ev.direction == "in"}
        with self.store.lock:
            if self.app.gen != gen:
                return []
            for ev, rec in events:
                is_new = self.store.upsert_tx(ev)
                if is_new and ev.direction == "in" and ev.txid.lower() not in own and rec.index != TANK_INDEX \
                        and (ev.time or 0) >= rec.created - 3600:
                    new_in.append(ev)
            self._recheck_events()
        for rec in recs:
            if self.app.gen != gen:
                return []
            try:
                if rec.asset == "ETH":
                    bal = self.api.balance(rec.address)
                    fin = self.api.balance(rec.address, "finalized")
                else:
                    bal = self.api.usdc_balance(rec.address)
                    fin = self.api.usdc_balance(rec.address, "finalized")
                    self.eth_on[rec.address] = self.api.balance(rec.address)
            except NetError as e:
                failed.append(rec.address)
                self.app.bal_err[(rec.asset, rec.address)] = str(e)[:80]
                continue
            prev = self.balances.get((rec.asset, rec.address))
            if prev is None and rec.status == "fresh" and not any(t.address == rec.address for t in self.store.txs):
                prev = 0                                     # never used: anything there now is new
            if rec.asset == "ETH" and prev is not None and bal > prev and rec.address not in seen_in \
                    and rec.index != TANK_INDEX and self.direct_caught_up:
                # only when the block scan has reached the head: otherwise a direct payment in a block
                # not scanned yet would be counted twice (once here, once when its block is scanned)
                ev = self._balance_event(rec, bal - prev)    # ETH sent by a contract (faucet, exchange...)
                with self.store.lock:
                    if self.app.gen != gen:
                        return []
                    if self.store.upsert_tx(ev):
                        new_in.append(ev)
            with self.store.lock:
                if self.app.gen != gen:
                    return []
                self.balances[(rec.asset, rec.address)] = bal
                self.final_bal[(rec.asset, rec.address)] = min(fin, bal)
                self.app.bal_cache[(rec.asset, rec.address)] = (bal, time.time())
                self.app.bal_err.pop((rec.asset, rec.address), None)
                self._update_status(rec, bal)
        self.last_ok = time.time()
        self.error = f"{len(failed)} address(es) could not be refreshed: {failed[0][:12]}…" if failed else ""
        return new_in

    def _cursor(self, key, start):
        c = self.store.cursors.get(f"ETH:{self.network}:{key}")
        return start if c is None else c

    def _set_cursor(self, key, v):
        with self.store.lock:
            self.store.cursors[f"ETH:{self.network}:{key}"] = v
            self.store.save()

    def _fiat(self, asset, amount, prev):
        if prev and prev.fiat_source:
            return prev.fiat_eur, prev.fiat_usd, prev.fiat_source
        p = self.app.prices
        if p.stamp:
            return (p.value(asset, amount, "eur"), p.value(asset, amount, "usd"),
                    "CoinGecko " + time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stamp)))
        return None, None, ""

    def _status_of(self, block):
        if block is None:
            return "pending"
        return "confirmed" if self.final is not None and block <= self.final else "pending"

    def _scan_usdc(self, recs):
        """Transfer logs to / from our USDC addresses since the cursor (R18)."""
        mine = [r for r in recs if r.asset == "USDC-ETH"]
        if not mine:
            return []
        start = self._cursor("usdc", max(0, self.head - 50))
        frm = start + 1
        to = min(self.head, frm + MAX_LOG_BLOCKS - 1)
        addrs = [_pad(r.address) for r in mine]
        by = {r.address.lower(): r for r in mine}
        logs = []
        b = frm
        while b <= to:
            e = min(to, b + LOG_CHUNK - 1)
            logs += self.api.logs(b, e, [TRANSFER_TOPIC, None, addrs])        # incoming
            logs += self.api.logs(b, e, [TRANSFER_TOPIC, addrs])              # outgoing
            b = e + 1
        grouped = {}
        for lg in logs:
            if lg.get("removed") or lg["address"].lower() != self.api.usdc.lower():
                continue
            src, dst = _unpad(lg["topics"][1]).lower(), _unpad(lg["topics"][2]).lower()
            amt = int(lg["data"], 16)
            blk = int(lg["blockNumber"], 16)
            seen = set()
            for addr, sign, other in ((dst, +1, src), (src, -1, dst)):
                if addr in by and (lg["transactionHash"], lg["logIndex"], addr) not in seen:
                    seen.add((lg["transactionHash"], lg["logIndex"], addr))
                    g = grouped.setdefault((lg["transactionHash"], addr), {"delta": 0, "others": set(), "block": blk})
                    g["delta"] += sign * amt
                    g["others"].add(checksum(other))
        out = []
        for (h, addr), g in grouped.items():
            if g["delta"] == 0:
                continue
            rcpt = self.api.receipt(h)
            if not rcpt or int(rcpt["status"], 16) != 1:
                continue
            rec = by[addr]
            direction = "in" if g["delta"] > 0 else "out"
            amount = abs(g["delta"])
            prev = next((t for t in self.store.txs if (t.asset, t.txid, t.direction, t.address) ==
                         (rec.asset, h, direction, rec.address)), None)
            eur, usd, src = self._fiat(rec.asset, amount, prev)
            fee = int(rcpt["gasUsed"], 16) * int(rcpt.get("effectiveGasPrice", "0x0"), 16)
            out.append((TxRec(asset=rec.asset, txid=h, direction=direction, address=rec.address, amount=amount,
                              fee=fee, fee_asset="ETH", counterparty=sorted(g["others"])[:5],
                              block=g["block"], block_hash=rcpt.get("blockHash"),
                              time=prev.time if prev and prev.time else time.time(),
                              confirmations=self.confirmations(g["block"]), status=self._status_of(g["block"]),
                              fiat_eur=eur, fiat_usd=usd, fiat_source=src,
                              note=f"block {g['block']}, ERC-20 Transfer log"), rec))
        self._set_cursor("usdc", to)
        return out

    def _scan_direct(self, recs):
        """Plain ETH transfers to / from our ETH addresses, block by block (R17)."""
        mine = {r.address.lower(): r for r in recs if r.asset == "ETH"}
        if not mine:
            return []
        start = self._cursor("blocks", max(0, self.head - 5))
        if self.head - start > 10 * BLOCKS_PER_SYNC:          # long gap (wallet was closed): skip ahead
            start = self.head - BLOCKS_PER_SYNC
        out = []
        last = start
        for n in range(start + 1, min(self.head, start + BLOCKS_PER_SYNC) + 1):
            blk = self.api.block(n)
            if blk is None:
                break
            ts = int(blk["timestamp"], 16)
            for t in blk["transactions"]:
                frm = (t.get("from") or "").lower()
                to = (t.get("to") or "").lower()
                val = int(t.get("value", "0x0"), 16)
                for addr, direction in ((to, "in"), (frm, "out")):
                    rec = mine.get(addr)
                    if rec is None or (direction == "in" and val == 0):
                        continue
                    rcpt = self.api.receipt(t["hash"])
                    if not rcpt or int(rcpt["status"], 16) != 1:
                        continue
                    fee = int(rcpt["gasUsed"], 16) * int(rcpt.get("effectiveGasPrice", "0x0"), 16)
                    prev = next((x for x in self.store.txs if (x.asset, x.txid, x.direction, x.address) ==
                                 (rec.asset, t["hash"], direction, rec.address)), None)
                    eur, usd, src = self._fiat("ETH", val, prev)
                    out.append((TxRec(asset="ETH", txid=t["hash"], direction=direction, address=rec.address,
                                      amount=val, fee=fee, fee_asset="ETH",
                                      counterparty=[checksum(frm if direction == "in" else to)] if (to and frm) else [],
                                      block=n, block_hash=blk["hash"], time=ts,
                                      confirmations=self.confirmations(n), status=self._status_of(n),
                                      fiat_eur=eur, fiat_usd=usd, fiat_source=src,
                                      note=f"block {n}, direct transfer (contract-internal transfers are "
                                           f"not listed; the balance is always exact)"), rec))
            last = n
        self._set_cursor("blocks", last)
        self.direct_caught_up = last >= self.head
        return out

    def _balance_event(self, rec, delta):
        """Incoming ETH that no direct transaction explains: it came from a contract (faucets and
        exchanges pay this way). Recorded from the balance change, so it is reported and notified."""
        eur, usd, src = self._fiat("ETH", delta, None)
        return TxRec(asset="ETH", txid=f"balance:{self.head}:{rec.address}", direction="in", address=rec.address,
                     amount=delta, fee=None, fee_asset="ETH", counterparty=[], block=self.head, block_hash=None,
                     time=time.time(), confirmations=1, status="pending", fiat_eur=eur, fiat_usd=usd,
                     fiat_source=src, note="sent by a contract (faucet / exchange) - seen as a balance change, "
                                         "so there is no transaction id to show")

    def _recheck_events(self):
        """Not-yet-final events: confirm once finalized, drop to 'orphaned' if the receipt vanished (R11)."""
        for t in self.store.txs:
            if t.fee_asset != "ETH" or t.asset not in ("ETH", "USDC-ETH") or t.status != "pending":
                continue
            if t.block is not None and self.final is not None and t.block <= self.final:
                if t.txid.startswith("balance:"):            # balance-change event: final with its block
                    t.status = "confirmed"
                    t.confirmations = self.confirmations(t.block)
                    self.store.save()
                    continue
                rc = self.api.receipt(t.txid)
                if rc and rc.get("blockHash") == t.block_hash:
                    t.status = "confirmed"
                else:
                    t.status = "orphaned"
                t.confirmations = self.confirmations(t.block)
                self.store.save()

    def _update_status(self, rec, bal):
        received = sum(t.amount for t in self.store.txs if t.address == rec.address and t.asset == rec.asset
                       and t.direction == "in" and t.status != "orphaned")
        live = any(p.source == rec.address and p.meta.get("asset") == rec.asset and p.state in LIVE_PLAN_STATES
                   for p in self.store.plans)
        fwd = [p for p in self.store.plans if p.source == rec.address and p.meta.get("asset") == rec.asset
               and p.state == "confirmed" and p.kind == "forward"]
        done = bool(fwd)
        # a MAX forward leaves the unused part of its fee budget behind (R12): below one fee budget
        # it cannot be swept economically, so the address counts as forwarded
        dust = max((p.fee for p in fwd), default=0) if rec.asset == "ETH" else 0
        status = rec.status
        if live:
            status = "forwarding"
        elif bal > dust:
            status = "paid"
        elif done:
            status = "forwarded"
        elif received > 0:
            status = "empty"
        changes = {}
        if status != rec.status:
            changes["status"] = status
        if received != rec.received:
            changes["received"] = received
        if changes:
            self.store.update_address(rec, **changes)

    # ------------------------------------------------------------ plans
    def _reconcile_plans(self, gen):
        if not self.store.approved:
            return
        for p in [p for p in self.store.plans if p.chain == "ETH" and p.state in LIVE_PLAN_STATES]:
            if self.app.gen != gen:
                return
            try:
                rc = self.api.receipt(p.txid)
                if rc is not None:
                    blk = int(rc["blockNumber"], 16)
                    if int(rc["status"], 16) != 1:
                        self.store.update_plan(p, state="failed", block=blk,
                                               error="reverted on-chain (the network fee was paid)")
                    elif self.final is not None and blk <= self.final:
                        self.store.update_plan(p, state="confirmed", block=blk, block_hash=rc.get("blockHash"),
                                               error="")
                    elif p.state != "broadcast" or p.block != blk:
                        self.store.update_plan(p, state="broadcast", block=blk, error="")
                    continue
                if p.block is not None:                  # was mined, receipt gone: reorged out, re-send
                    self.store.update_plan(p, block=None, state="signed", error="its block was replaced")
                used = self.api.nonce(p.meta["from"], "latest")
                if used > p.meta["nonce"]:
                    # the nonce went to another transaction: this one can never execute
                    self.store.update_plan(p, state="failed", error="nonce used by another transaction - "
                                                                    "never executed, nothing was sent")
                    continue
            except NetError:
                continue
            self._broadcast(p)                           # identical bytes until mined or superseded

    def _broadcast(self, p):
        if not self.store.approved:
            return
        try:
            h = self.api.send(p.raw_hex)
            if h is not None and h.lower() != p.txid.lower():
                self.store.update_plan(p, state="blocked", error=f"node returned unexpected hash {h[:12]}")
                return
            self.store.update_plan(p, state="broadcast", attempts=p.attempts + 1, error="")
        except EthRejected as e:
            self.store.update_plan(p, state="blocked", attempts=p.attempts + 1, error=str(e)[:160])
        except NetError as e:
            self.store.update_plan(p, attempts=p.attempts + 1, error=str(e)[:120])

    def abandon(self, p):
        if p.state not in ("signed", "blocked"):
            raise TxError("only a stuck send can be abandoned")
        if self.api.tx(p.txid) is not None:
            raise TxError("the network knows this transaction - wait for it")
        # Safe: a later send from this address reuses the same nonce, so at most one of them can execute.
        self.store.update_plan(p, state="failed", error="abandoned (its nonce will be reused)")

    def send(self, plan):
        if plan.state == "draft":
            self.store.update_plan(plan, state="signed")
        self._broadcast(plan)
        return plan

    # ------------------------------------------------------------ building
    def _key(self, rec):
        k = D.derive(self.app.seed, "ETH", rec.index, self.network == "test")
        if k.address.lower() != rec.address.lower():
            raise TxError("address does not re-derive from the seed - refusing to sign")
        return k.privkey

    def fee_options(self, asset):
        return [("standard", None)]

    def _busy(self, addr):
        return any(p.chain == "ETH" and p.state in ("draft",) + LIVE_PLAN_STATES
                   and (p.meta.get("from") or "").lower() == addr.lower() for p in self.store.plans)

    def available(self, asset, addresses=None):
        tank = self.tank()
        return sum(v for (a, addr), v in self.balances.items() if a == asset
                   and (addresses is None or addr in addresses) and not self._busy(addr)
                   and not (tank and addr == tank.address and addresses is None))

    def max_single(self, asset, addresses=None):
        tank = self.tank()
        return max([v for (a, addr), v in self.balances.items() if a == asset
                    and (addresses is None or addr in addresses) and not self._busy(addr)
                    and not (tank and addr == tank.address and addresses is None)] or [0])

    def _sign(self, rec, to, value, data, gas, nonce, max_fee, tip):
        tx = {"type": 2, "chainId": CHAIN_IDS[self.network], "nonce": nonce, "to": checksum(to),
              "value": value, "data": data or "0x", "gas": gas, "maxFeePerGas": max_fee,
              "maxPriorityFeePerGas": tip}
        s = Account.sign_transaction(tx, self._key(rec))
        if Account.recover_transaction(s.raw_transaction).lower() != rec.address.lower():
            raise TxError("signature self-check failed")
        raw = "0x" + bytes(s.raw_transaction).hex()
        h = "0x" + bytes(s.hash).hex()
        return raw, h

    def create_plan(self, kind, dest, amount, feerate=None, addresses=None, min_conf=1, source="",
                    state="signed", guard=None, asset="ETH", final_only=False):
        """kind: send | forward | topup. final_only: spend only the finalized balance (auto-forward)."""
        app = self.app
        if app.seed is None:
            raise TxError("wallet is locked")
        if not self.store.approved:
            raise TxError("wallet data is not approved - review it in Settings first")
        ok, dest, msg = validate("ETH", dest, self.network)
        if not ok:
            raise TxError(msg)
        if kind == "forward" and self.store.find_address(dest):
            raise TxError("forward target is one of this wallet's own addresses")
        bals = self.final_bal if final_only else self.balances
        tank = self.tank()
        cands = [(v, addr) for (a, addr), v in bals.items() if a == asset and v > 0
                 and (addresses is None or addr in addresses) and not self._busy(addr)
                 and not (addresses is None and tank and addr == tank.address)]
        if not cands:
            raise TxError("no spendable balance (or a send from that address is still in flight)")
        bal, src = max(cands)
        rec = self.store.find_address(src, asset)
        nonce = self.api.nonce(src, "pending")
        if nonce != self.api.nonce(src, "latest"):
            raise TxError("this address has a pending transaction from elsewhere - wait for it")
        max_fee, tip = self.api.fees()
        if asset == "ETH":
            plan = self._plan_eth(kind, rec, src, bal, dest, amount, nonce, max_fee, tip)
        else:
            plan = self._plan_usdc(kind, rec, src, bal, dest, amount, nonce, max_fee, tip)
        plan.state, plan.source = state, (source or src)
        with self.store.lock:
            if guard is not None and not guard():
                raise TxError("forwarding policy changed - nothing sent")
            if self._busy(src):
                raise TxError("another send from this address started meanwhile")
            self.store.add_plan(plan)
        return plan

    def _caps(self, fee_budget, value_wei=None, kind="send"):
        cap = self.store.settings.get("fee_cap_abs", {}).get("ETH", 3 * 10 ** 15)
        if fee_budget > cap and kind != "topup":
            raise TxError(f"network fee budget {fee_budget / 1e18:.6f} ETH exceeds the cap {cap / 1e18:.6f} ETH")
        if value_wei is not None and fee_budget > value_wei * self.store.settings["fee_cap_pct"] / 100:
            raise TxError(f"fee is {100 * fee_budget / max(value_wei, 1):.1f}% of the amount "
                          f"(cap {self.store.settings['fee_cap_pct']}%)")

    def _plan_eth(self, kind, rec, src, bal, dest, amount, nonce, max_fee, tip):
        gas = GAS_ETH
        if self.api.code(dest) not in ("0x", "0x0", None):
            gas = int(self.api.estimate({"from": src, "to": dest, "value": _hex(amount or 1)}) * GAS_HEADROOM)
        budget = gas * max_fee
        send = bal - budget if amount is None else amount
        if send <= 0:
            raise TxError("balance does not cover the network fee")
        if send + budget > bal:
            raise TxError("amount + fee budget exceed the balance")
        if kind == "forward" and send < 3 * budget:
            raise TxError("amount too small compared to the fee")
        self._caps(budget, send if kind != "topup" else None, kind)
        raw, h = self._sign(rec, dest, send, "0x", gas, nonce, max_fee, tip)
        return PlanRec(id=new_plan_id(), asset="ETH", chain="ETH", kind=kind, inputs=[{"address": src}],
                       outputs=[{"address": dest, "value": send, "change": False}], fee=budget, feerate=max_fee,
                       vsize=gas, raw_hex=raw, txid=h, created=time.time(), updated=time.time(),
                       meta={"asset": "ETH", "nonce": nonce, "from": src, "gas": gas, "max_fee": max_fee,
                             "tip": tip, "remainder": bal - send - budget if amount is None else None})

    def usdc_gas(self, src, dest, amount):
        data = erc20_transfer_data(dest, amount)
        try:
            est = self.api.estimate({"from": src, "to": self.api.usdc, "data": data})
        except NetError:
            est = 65_000                      # typical USDC transfer; the estimate can fail without ETH
        return int(est * GAS_HEADROOM)

    def _plan_usdc(self, kind, rec, src, bal, dest, amount, nonce, max_fee, tip):
        send = bal if amount is None else amount
        if send <= 0 or send > bal:
            raise TxError("amount exceeds the USDC balance")
        if kind == "forward" and send < MIN_USDC_FORWARD[self.network]:
            raise TxError("USDC amount below the forwarding minimum")
        gas = self.usdc_gas(src, dest, send)
        budget = gas * max_fee
        have = self.api.balance(src)
        if have < budget:
            raise NeedsGas(budget - have, budget)
        self._caps(budget)
        usd = self.app.prices.value("ETH", budget, "usd") if getattr(self.app.prices, "stamp", None) else None
        if usd is not None and usd > send / 1e6 * self.store.settings["fee_cap_pct"] / 100:
            raise TxError(f"network fee ≈ ${usd:.2f} is more than {self.store.settings['fee_cap_pct']}% "
                          f"of the USDC amount")
        raw, h = self._sign(rec, self.api.usdc, 0, erc20_transfer_data(dest, send), gas, nonce, max_fee, tip)
        return PlanRec(id=new_plan_id(), asset="USDC-ETH", chain="ETH", kind=kind, inputs=[{"address": src}],
                       outputs=[{"address": dest, "value": send, "change": False}], fee=budget, feerate=max_fee,
                       vsize=gas, raw_hex=raw, txid=h, created=time.time(), updated=time.time(),
                       meta={"asset": "USDC-ETH", "nonce": nonce, "from": src, "gas": gas, "max_fee": max_fee,
                             "tip": tip, "eth_for_gas": have})

    # ------------------------------------------------------------ auto-forward
    def autoforward(self, gen):
        app, s = self.app, self.store.settings
        if not (s["autoforward"] and app.integrity_ok and self.store.approved and app.seed is not None
                and self.fresh() and app.gen == gen):
            return []
        made = []
        tank = self.tank()
        for rec in self.recs():
            if rec.index == TANK_INDEX or app.gen != gen:
                continue
            target = self.store.forward_target(rec)
            if not target or target.lower() == rec.address.lower():
                continue
            if self._busy(rec.address):
                continue
            day = time.time() - 86400
            if sum(1 for p in self.store.plans if p.source == rec.address and p.state == "failed"
                   and p.updated > day and p.meta.get("asset") == rec.asset) >= MAX_FORWARD_FAILS_PER_DAY:
                continue
            if not self.final_bal.get((rec.asset, rec.address)):
                continue                                     # only finalized funds move unattended (R11)

            def still_allowed(rec=rec, target=target):
                return (self.store.settings["autoforward"] and app.integrity_ok and self.store.approved
                        and app.seed is not None and app.gen == gen and self.store.forward_target(rec) == target)
            try:
                plan = self.create_plan("forward", target, None, None, {rec.address}, source=rec.address,
                                        guard=still_allowed, asset=rec.asset, final_only=True)
            except NeedsGas as ng:
                plan = self._topup(rec, ng, still_allowed)
                if plan is None:
                    continue
            except (TxError, NetError) as e:
                self.error = f"forward {rec.asset} {rec.address[:8]}…: {e}"[:120]
                continue
            with self.store.lock:
                if not still_allowed():
                    self.store.update_plan(plan, state="failed", error="auto-forward was switched off")
                    continue
            self._broadcast(plan)
            made.append(plan)
        _ = tank
        return made

    def _topup(self, rec, ng, still_allowed):
        """Stage 1 of a USDC forward: the tank sends exactly the missing gas budget (R13)."""
        tank = self.tank()
        if not tank:
            self.error = f"USDC {rec.address[:8]}… needs ETH for gas: set up the gas tank (Settings)"[:120]
            return None
        if self._busy(tank.address) or any(p.kind == "topup" and p.meta.get("for") == rec.address
                                            and p.state in LIVE_PLAN_STATES for p in self.store.plans):
            return None
        amount = int(ng.missing * 1.1) + 1
        if amount > TANK_TOPUP_CAP[self.network]:
            self.error = "gas price too high for a top-up right now - USDC forward waits"
            return None
        day = time.time() - 86400
        spent = sum(p.outputs[0]["value"] + p.fee for p in self.store.plans if p.kind == "topup"
                    and p.created > day and p.state != "failed" and p.chain == "ETH")
        if spent + amount > TANK_DAILY[self.network]:
            self.error = "gas tank daily budget reached - USDC forwarding resumes tomorrow"
            return None
        try:
            plan = self.create_plan("topup", rec.address, amount, None, {tank.address}, source=tank.address,
                                    guard=still_allowed, asset="ETH")
        except (TxError, NetError) as e:
            self.error = f"gas tank: {e}"[:120]
            return None
        with self.store.lock:
            plan.meta["for"] = rec.address
            self.store.update_plan(plan)
        return plan


class NeedsGas(TxError):
    def __init__(self, missing, budget):
        super().__init__(f"this address needs {missing / 1e18:.6f} more ETH for the network fee "
                         f"(fund it, or let the gas tank top it up)")
        self.missing, self.budget = missing, budget


def ensure_tank(app):
    """Create (or return) the ETH gas-tank address record (index 0, forwarding off)."""
    s = app.store
    t = next((a for a in s.addresses if a.chain == "ETH" and a.index == TANK_INDEX), None)
    if t:
        return t
    k = D.derive(app.seed, "ETH", TANK_INDEX, app.network == "test")
    t = AddressRec(asset="ETH", chain="ETH", index=TANK_INDEX, address=k.address, path=k.path,
                   created=time.time(), label="gas tank", forward_to="")
    s.add_address(t)
    return t
