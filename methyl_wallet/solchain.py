"""Solana + USDC (SPL) engine: payment monitor, durable sends, auto-forward, gas tank.

Codex design review rules that live here:
  R14 fees come from getFeeForMessage of the exact message; every plan stores
      its blockhash + lastValidBlockHeight; an unknown signature is re-sent with
      the IDENTICAL bytes until the blockhash expires, and only then marked
      'expired - never executed' (a new signature is never created for a send
      whose outcome is unknown).
  R15 USDC sends use CreateIdempotent(destination ATA) + TransferChecked in ONE
      transaction; receive token accounts are never closed.
  R19 incoming payments are computed from balance deltas of the parsed
      transaction (pre/post lamports, pre/post token balances filtered by
      owner + pinned mint); failed transactions are ignored.
  Gas tank (index 0): pays fees + destination-ATA rent for USDC forwards,
      limited by a daily budget, never forwarded itself.
"""
import base64
import time

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction

from . import derive as D
from .net import ENDPOINTS, USDC, NetError
from .store import LIVE_PLAN_STATES, AddressRec, PlanRec, TxRec
from .utxo import TxError, new_plan_id
from .validate import validate

GENESIS = {"main": "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d",
           "test": "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"}
TOKEN_PROGRAM = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
ATA_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
SYSTEM_PROGRAM = Pubkey.from_string("11111111111111111111111111111111")
USDC_DECIMALS = 6
TOKEN_ACCOUNT_SIZE = 165
TANK_INDEX = D.GAS_TANK_INDEX
STALE_SEC = 180
MAX_FORWARD_FAILS_PER_DAY = 3
MIN_USDC_FORWARD = 10_000                 # 0.01 USDC
FEE_CAP_LAMPORTS = 10_000_000             # absolute cap per tx: 0.01 SOL


MAX_TX_VERSION = 1


class UnsupportedTx(Exception):
    """The cluster has a transaction in a format newer than this wallet understands."""


class SolRejected(TxError):
    """The RPC refused the transaction before broadcasting it (preflight)."""


# ----------------------------------------------------------------- instructions
def ata(owner: str, mint: str) -> str:
    pda, _ = Pubkey.find_program_address(
        [bytes(Pubkey.from_string(owner)), bytes(TOKEN_PROGRAM), bytes(Pubkey.from_string(mint))], ATA_PROGRAM)
    return str(pda)


def ix_sol(src, dst, lamports):
    return transfer(TransferParams(from_pubkey=Pubkey.from_string(src), to_pubkey=Pubkey.from_string(dst),
                                   lamports=lamports))


def ix_create_ata_idempotent(payer, owner, mint):
    a = Pubkey.from_string(ata(owner, mint))
    return Instruction(ATA_PROGRAM, bytes([1]), [
        AccountMeta(Pubkey.from_string(payer), True, True),
        AccountMeta(a, False, True),
        AccountMeta(Pubkey.from_string(owner), False, False),
        AccountMeta(Pubkey.from_string(mint), False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False),
        AccountMeta(TOKEN_PROGRAM, False, False),
    ])


def ix_transfer_checked(src_owner, dst_owner, mint, amount, decimals=USDC_DECIMALS):
    data = bytes([12]) + amount.to_bytes(8, "little") + bytes([decimals])
    return Instruction(TOKEN_PROGRAM, data, [
        AccountMeta(Pubkey.from_string(ata(src_owner, mint)), False, True),
        AccountMeta(Pubkey.from_string(mint), False, False),
        AccountMeta(Pubkey.from_string(ata(dst_owner, mint)), False, True),
        AccountMeta(Pubkey.from_string(src_owner), True, False),
    ])


def message(instructions, payer, blockhash):
    return Message.new_with_blockhash(instructions, Pubkey.from_string(payer), Hash.from_string(blockhash))


def sign(msg, keypairs, blockhash):
    tx = Transaction(keypairs, msg, Hash.from_string(blockhash))
    tx.verify()                                          # every required signature present and valid
    return base64.b64encode(bytes(tx)).decode(), str(tx.signatures[0])


# ----------------------------------------------------------------- RPC
class SolRpc:
    def __init__(self, http, network):
        self.http, self.network = http, network
        self.url = ENDPOINTS[network]["SOL"]

    def call(self, method, params=None):
        return self.http.rpc(self.url, method, params or [])

    def verify_identity(self):
        g = self.call("getGenesisHash")
        if g != GENESIS[self.network]:
            raise NetError(f"SOL backend is on the wrong cluster (genesis {g[:10]}…)")

    def block_height(self):
        return self.call("getBlockHeight", [{"commitment": "confirmed"}])

    def latest_blockhash(self):
        v = self.call("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]
        return v["blockhash"], v["lastValidBlockHeight"]

    def fee_for(self, msg):
        b64 = base64.b64encode(bytes(msg)).decode()
        v = self.call("getFeeForMessage", [b64, {"commitment": "confirmed"}])["value"]
        if v is None:
            raise NetError("fee unknown (blockhash expired) - retry")
        return v

    def balance(self, addr):
        return self.call("getBalance", [addr, {"commitment": "confirmed"}])["value"]

    def account(self, addr):
        return self.call("getAccountInfo", [addr, {"encoding": "base64", "commitment": "confirmed"}])["value"]

    def token_balance(self, owner, mint):
        """USDC in the owner's associated token account only: that is the account wallets send to,
        the one this wallet watches, and the only one it can spend from. (Seen live: owners with
        extra non-associated accounts would otherwise show a balance the wallet cannot move.)"""
        want = ata(owner, mint)
        res = self.call("getTokenAccountsByOwner",
                        [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        return sum(int(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for a in res["value"]
                   if a["pubkey"] == want)

    def rent_min(self, size):
        return self.call("getMinimumBalanceForRentExemption", [size])

    def signatures(self, addr, limit=25):
        return self.call("getSignaturesForAddress", [addr, {"limit": limit, "commitment": "confirmed"}])

    def tx(self, sig):
        # v1 transactions are the majority on mainnet (seen live, Dec 2026); their jsonParsed shape
        # (accountKeys + pre/post balances) is what _event reads. A newer version is reported as
        # UnsupportedTx instead of aborting the sync.
        try:
            return self.call("getTransaction", [sig, {"encoding": "jsonParsed", "commitment": "confirmed",
                                                      "maxSupportedTransactionVersion": MAX_TX_VERSION}])
        except NetError as e:
            if "-32015" in str(e) or "not supported by the requesting client" in str(e):
                raise UnsupportedTx(sig) from None
            raise

    def status(self, sig):
        return self.call("getSignatureStatuses", [[sig], {"searchTransactionHistory": True}])["value"][0]

    def send(self, b64):
        try:
            return self.call("sendTransaction", [b64, {"encoding": "base64", "preflightCommitment": "confirmed",
                                                       "maxRetries": 0}])
        except NetError as e:
            msg = str(e)
            if "sendTransaction:" in msg:                # JSON-RPC error = the node refused it
                raise SolRejected(msg[:200]) from None
            raise


# ----------------------------------------------------------------- engine
class SolEngine:
    chain = "SOL"

    def __init__(self, app):
        self.app = app
        self.network = app.network
        self.api = SolRpc(app.http, app.network)
        self.mint = USDC[app.network]["SOL"]
        self.height = None
        self.last_ok = 0.0
        self.identity_ok = None
        self.error = ""
        self.balances = {}                   # (asset, owner) -> units

    @property
    def store(self):
        return self.app.store

    def fresh(self):
        return self.identity_ok and time.time() - self.last_ok < STALE_SEC

    def confirmations(self, slot):
        return 1 if slot else 0

    def recs(self):
        return [a for a in self.store.addresses_for() if a.chain == "SOL" and a.address not in self.app.foreign]

    def tank(self):
        return next((a for a in self.recs() if a.index == TANK_INDEX and a.asset == "SOL"), None)

    # ------------------------------------------------------------ sync
    def sync(self, gen):
        if self.identity_ok is None:
            try:
                self.api.verify_identity()
                self.identity_ok = True
            except NetError as e:
                self.identity_ok = False if "wrong cluster" in str(e) else None
                self.error = str(e)[:100]
                return []
        if not self.identity_ok:
            return []
        self.height = self.api.block_height()
        self._reconcile_plans(gen)
        own = {p.txid for p in self.store.plans if p.chain == "SOL"}
        new_in = []
        failed, unsupported = [], []
        for rec in self.recs():
            if self.app.gen != gen:
                return []
            target = rec.address if rec.asset == "SOL" else ata(rec.address, self.mint)
            try:                                  # one failing address must not stall the others
                sigs = self.api.signatures(target)
                bal = (self.api.balance(rec.address) if rec.asset == "SOL"
                       else self.api.token_balance(rec.address, self.mint))
            except NetError as e:
                failed.append(rec.address)
                self.app.bal_err[(rec.asset, rec.address)] = str(e)[:80]
                continue
            known = {t.txid: t for t in self.store.txs if t.address == rec.address and t.asset == rec.asset}
            for s in sigs:
                if s.get("err") is not None:
                    continue
                final = s.get("confirmationStatus") == "finalized"
                prev = known.get(s["signature"])
                if prev and (prev.status == "confirmed" or not final):
                    continue
                try:
                    tx = self.api.tx(s["signature"])
                except UnsupportedTx:
                    unsupported.append(s["signature"])
                    continue
                except NetError as e:
                    failed.append(rec.address)
                    self.app.bal_err[(rec.asset, rec.address)] = str(e)[:80]
                    continue
                if tx is None:
                    continue
                ev = self._event(rec, tx, s, final, prev, own)
                if ev is None:
                    continue
                with self.store.lock:
                    if self.app.gen != gen:
                        return []
                    is_new = self.store.upsert_tx(ev)
                if is_new and ev.direction == "in" and s["signature"] not in own and rec.index != TANK_INDEX \
                        and (ev.time or 0) >= rec.created - 3600:
                    new_in.append(ev)
            with self.store.lock:
                if self.app.gen != gen:
                    return []
                self.balances[(rec.asset, rec.address)] = bal
                self.app.bal_cache[(rec.asset, rec.address)] = (bal, time.time())
                self.app.bal_err.pop((rec.asset, rec.address), None)
                self._update_status(rec, bal)
        self.last_ok = time.time()
        self.error = (f"{len(failed)} address(es) could not be refreshed: {failed[0][:12]}…" if failed else
                      f"{len(unsupported)} tx in a newer Solana format - update the wallet" if unsupported else "")
        return new_in

    def _event(self, rec, tx, sig, final, prev, own):
        meta, msg = tx["meta"], tx["transaction"]["message"]
        if meta.get("err") is not None:
            return None
        keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg["accountKeys"]]
        if rec.asset == "SOL":
            if rec.address not in keys:
                return None
            i = keys.index(rec.address)
            delta = meta["postBalances"][i] - meta["preBalances"][i]
            others = [keys[j] for j in range(len(keys))
                      if j != i and meta["postBalances"][j] < meta["preBalances"][j]]
        else:
            def tok(lst, owner):
                return sum(int(b["uiTokenAmount"]["amount"]) for b in lst or []
                           if b.get("mint") == self.mint and b.get("owner") == owner)
            delta = tok(meta.get("postTokenBalances"), rec.address) - tok(meta.get("preTokenBalances"), rec.address)
            owners = {b.get("owner") for b in (meta.get("preTokenBalances") or []) if b.get("mint") == self.mint}
            others = sorted(o for o in owners if o and o != rec.address
                            and tok(meta.get("postTokenBalances"), o) < tok(meta.get("preTokenBalances"), o))
        if delta == 0:
            return None
        direction = "in" if delta > 0 else "out"
        amount = abs(delta)
        if prev and prev.fiat_source:
            eur, usd, src = prev.fiat_eur, prev.fiat_usd, prev.fiat_source
        elif self.app.prices.stamp:
            eur = self.app.prices.value(rec.asset, amount, "eur")
            usd = self.app.prices.value(rec.asset, amount, "usd")
            src = "CoinGecko " + time.strftime("%Y-%m-%d %H:%M", time.localtime(self.app.prices.stamp))
        else:
            eur = usd = None
            src = ""
        n_ix = len(msg.get("instructions", []))
        kind = ", own" if sig["signature"] in own else ""
        return TxRec(asset=rec.asset, txid=sig["signature"], direction=direction, address=rec.address,
                     amount=amount, fee=meta.get("fee"), fee_asset="SOL", counterparty=others[:5],
                     block=tx.get("slot"), block_hash=None, time=tx.get("blockTime") or time.time(),
                     confirmations=1 if final else 0, status="confirmed" if final else "pending",
                     fiat_eur=eur, fiat_usd=usd, fiat_source=src,
                     note=f"slot {tx.get('slot')}, {n_ix} instruction(s), "
                          f"{'finalized' if final else 'confirmed, not finalized yet'}{kind}")

    def _update_status(self, rec, bal):
        received = sum(t.amount for t in self.store.txs if t.address == rec.address and t.asset == rec.asset
                       and t.direction == "in")
        live = any(p.source == rec.address and p.meta.get("asset") == rec.asset and p.state in LIVE_PLAN_STATES
                   for p in self.store.plans)
        done = any(p.source == rec.address and p.meta.get("asset") == rec.asset and p.state == "confirmed"
                   and p.kind == "forward" for p in self.store.plans)
        status = rec.status
        if live:
            status = "forwarding"
        elif bal > 0:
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
        for p in [p for p in self.store.plans if p.chain == "SOL" and p.state in LIVE_PLAN_STATES]:
            if self.app.gen != gen:
                return
            try:
                st = self.api.status(p.txid)
            except Exception:
                continue
            if st is not None:
                if st.get("err") is not None:
                    self.store.update_plan(p, state="failed", error=f"executed but failed on-chain: {st['err']}")
                elif st.get("confirmationStatus") == "finalized":
                    self.store.update_plan(p, state="confirmed", block=st.get("slot"), error="")
                elif p.state != "broadcast":
                    self.store.update_plan(p, state="broadcast")
                continue
            if self.height is not None and self.height > p.meta.get("last_valid", 0):
                # the blockhash expired and the network never saw the signature: it can never execute
                self.store.update_plan(p, state="failed", error="expired - never executed, nothing was sent")
                continue
            self._broadcast(p)                     # identical bytes until expiry

    def _broadcast(self, p):
        if not self.store.approved:
            return
        try:
            sig = self.api.send(p.raw_hex)
            if sig != p.txid:
                self.store.update_plan(p, state="blocked", error=f"node returned unexpected signature {sig[:12]}")
                return
            self.store.update_plan(p, state="broadcast", attempts=p.attempts + 1, error="")
        except SolRejected as e:
            # refused in preflight: not broadcast; the expiry rule above makes it final later
            self.store.update_plan(p, state="blocked", attempts=p.attempts + 1, error=str(e)[:160])
        except NetError as e:
            self.store.update_plan(p, attempts=p.attempts + 1, error=str(e)[:120])

    def abandon(self, p):
        if p.state not in ("signed", "blocked"):
            raise TxError("only a stuck send can be abandoned")
        if self.api.status(p.txid) is not None:
            raise TxError("the network knows this transaction - wait for it")
        if self.height is None or self.height <= p.meta.get("last_valid", 0):
            raise TxError("wait until its blockhash expires (about 1-2 minutes), then it frees itself")
        self.store.update_plan(p, state="failed", error="expired - abandoned")

    def send(self, plan):
        if plan.state == "draft":
            self.store.update_plan(plan, state="signed")
        self._broadcast(plan)
        return plan

    # ------------------------------------------------------------ building
    def _key(self, rec_or_index, address):
        idx = rec_or_index.index if isinstance(rec_or_index, AddressRec) else rec_or_index
        k = D.derive(self.app.seed, "SOL", idx, self.network == "test")
        if k.address != address:
            raise TxError("address does not re-derive from the seed - refusing to sign")
        return Keypair.from_seed(k.privkey)

    def fee_options(self, asset):
        return [("standard", None)]

    def available(self, asset, addresses=None):
        return sum(v for (a, addr), v in self.balances.items() if a == asset
                   and (addresses is None or addr in addresses)
                   and not self._busy(addr, asset)
                   and not (a == "SOL" and self.tank() and addr == self.tank().address and addresses is None))

    def max_single(self, asset, addresses=None):
        """Largest amount one transaction can move (one source address per Solana tx)."""
        tank = self.tank()
        return max([v for (a, addr), v in self.balances.items() if a == asset
                    and (addresses is None or addr in addresses) and not self._busy(addr, asset)
                    and not (tank and addr == tank.address and addresses is None)] or [0])

    def _busy(self, addr, asset):
        return any(p.source == addr and p.meta.get("asset") == asset and p.state in ("draft",) + LIVE_PLAN_STATES
                   for p in self.store.plans if p.chain == "SOL")

    def create_plan(self, kind, dest, amount, feerate=None, addresses=None, min_conf=1, source="",
                    state="signed", guard=None, asset="SOL"):
        app = self.app
        if app.seed is None:
            raise TxError("wallet is locked")
        if not self.store.approved:
            raise TxError("wallet data is not approved - review it in Settings first")
        ok, dest, msg = validate("SOL", dest, self.network, app.http)
        if not ok:
            raise TxError(msg)
        if kind == "forward" and self.store.find_address(dest):
            raise TxError("forward target is one of this wallet's own addresses")
        # one source address per plan (account-based chain): pick the given one or the richest
        cands = [(v, addr) for (a, addr), v in self.balances.items() if a == asset and v > 0
                 and (addresses is None or addr in addresses) and not self._busy(addr, asset)]
        tank = self.tank()
        if addresses is None and tank:
            cands = [c for c in cands if c[1] != tank.address]
        if not cands:
            raise TxError("no spendable balance (or a send from that address is still in flight)")
        bal, src = max(cands)
        rec = self.store.find_address(src, asset)
        bh, last_valid = self.api.latest_blockhash()
        if asset == "SOL":
            plan = self._plan_sol(kind, rec, src, bal, dest, amount, bh, last_valid)
        else:
            plan = self._plan_usdc(kind, rec, src, bal, dest, amount, bh, last_valid)
        plan.state, plan.source = state, (source or src)
        with self.store.lock:
            if guard is not None and not guard():
                raise TxError("forwarding policy changed - nothing sent")
            if self._busy(src, asset):
                raise TxError("another send from this address started meanwhile")
            self.store.add_plan(plan)
        return plan

    def _plan_sol(self, kind, rec, src, bal, dest, amount, bh, last_valid):
        probe = message([ix_sol(src, dest, 1)], src, bh)
        fee = self.api.fee_for(probe)
        if fee > FEE_CAP_LAMPORTS:
            raise TxError(f"network fee {fee} lamports exceeds the cap")
        send = bal - fee if amount is None else amount
        if send <= 0:
            raise TxError("balance does not cover the network fee")
        rest = bal - send - fee
        rent0 = self.api.rent_min(0)
        if rest < 0:
            raise TxError("amount + fee exceed the balance")
        if 0 < rest < rent0:
            raise TxError(f"would leave {rest} lamports - below the rent minimum ({rent0}); send MAX or less")
        if self.api.account(dest) is None and send < rent0:
            raise TxError(f"the destination is a new account and needs at least {rent0} lamports")
        if send < 3 * fee and kind == "forward":
            raise TxError("amount too small compared to the fee")
        if fee > send * self.store.settings["fee_cap_pct"] / 100:
            raise TxError(f"fee is {100 * fee / send:.1f}% of the amount (cap {self.store.settings['fee_cap_pct']}%)")
        msg = message([ix_sol(src, dest, send)], src, bh)
        raw, sig = sign(msg, [self._key(rec, src)], bh)
        return PlanRec(id=new_plan_id(), asset="SOL", chain="SOL", kind=kind, inputs=[{"address": src}],
                       outputs=[{"address": dest, "value": send, "change": False}], fee=fee, feerate=0,
                       vsize=len(base64.b64decode(raw)), raw_hex=raw, txid=sig, created=time.time(),
                       updated=time.time(), meta={"asset": "SOL", "blockhash": bh, "last_valid": last_valid,
                                                  "payer": src, "from": src})

    def _plan_usdc(self, kind, rec, src, bal, dest, amount, bh, last_valid):
        send = bal if amount is None else amount
        if send <= 0 or send > bal:
            raise TxError("amount exceeds the USDC balance")
        if kind == "forward" and send < MIN_USDC_FORWARD:
            raise TxError("USDC amount below the forwarding minimum")
        dest_ata_exists = self.api.account(ata(dest, self.mint)) is not None
        rent = 0 if dest_ata_exists else self.api.rent_min(TOKEN_ACCOUNT_SIZE)
        own_sol = self.api.balance(src)
        tank = self.tank()
        payer, payer_rec = src, rec
        ixs = [ix_create_ata_idempotent(src, dest, self.mint), ix_transfer_checked(src, dest, self.mint, send)]
        fee = self.api.fee_for(message(ixs, src, bh))
        rent0 = self.api.rent_min(0)
        left = own_sol - fee - rent
        own_can_pay = left == 0 or left >= rent0           # a lamport balance below rent is refused on-chain
        if not own_can_pay or kind == "forward":
            if not tank:
                raise TxError("needs SOL for the fee: fund this address or set up the gas tank (Settings)")
            payer, payer_rec = tank.address, tank
            ixs = [ix_create_ata_idempotent(payer, dest, self.mint), ix_transfer_checked(src, dest, self.mint, send)]
            fee = self.api.fee_for(message(ixs, payer, bh))
            tank_bal = self.api.balance(payer)
            if tank_bal - fee - rent < rent0:
                raise TxError("gas tank is too low - top it up with a little SOL")
            if kind == "forward":
                day = time.time() - 86400
                spent = sum(p.fee + p.meta.get("rent", 0) for p in self.store.plans
                            if p.chain == "SOL" and p.meta.get("payer") == payer and p.created > day
                            and p.state != "failed")
                budget = self.store.settings.get("tank_daily_budget", {}).get("SOL", 20_000_000)
                if spent + fee + rent > budget:
                    raise TxError("gas tank daily budget reached - forwarding resumes tomorrow")
        if fee > FEE_CAP_LAMPORTS:
            raise TxError(f"network fee {fee} lamports exceeds the cap")
        msg = message(ixs, payer, bh)
        keys = [self._key(payer_rec, payer)]
        if payer != src:
            keys.append(self._key(rec, src))
        raw, sig = sign(msg, keys, bh)
        return PlanRec(id=new_plan_id(), asset="USDC-SOL", chain="SOL", kind=kind, inputs=[{"address": src}],
                       outputs=[{"address": dest, "value": send, "change": False}], fee=fee, feerate=0,
                       vsize=len(base64.b64decode(raw)), raw_hex=raw, txid=sig, created=time.time(),
                       updated=time.time(), meta={"asset": "USDC-SOL", "blockhash": bh, "last_valid": last_valid,
                                                  "payer": payer, "from": src, "rent": rent})

    # ------------------------------------------------------------ auto-forward
    def autoforward(self, gen):
        app, s = self.app, self.store.settings
        if not (s["autoforward"] and app.integrity_ok and self.store.approved and app.seed is not None
                and self.fresh() and app.gen == gen):
            return []
        made = []
        for rec in self.recs():
            if rec.index == TANK_INDEX or app.gen != gen:
                continue
            target = self.store.forward_target(rec)
            if not target or target == rec.address:
                continue
            if self._busy(rec.address, rec.asset):
                continue
            day = time.time() - 86400
            if sum(1 for p in self.store.plans if p.source == rec.address and p.state == "failed"
                   and p.updated > day and p.meta.get("asset") == rec.asset) >= MAX_FORWARD_FAILS_PER_DAY:
                continue
            if not self.balances.get((rec.asset, rec.address)):
                continue
            incoming = [t for t in self.store.txs if t.address == rec.address and t.asset == rec.asset
                        and t.direction == "in"]
            if not incoming or any(t.status != "confirmed" for t in incoming):
                continue                                 # wait until every deposit is finalized

            def still_allowed(rec=rec, target=target):
                return (self.store.settings["autoforward"] and app.integrity_ok and self.store.approved
                        and app.seed is not None and app.gen == gen and self.store.forward_target(rec) == target)
            try:
                plan = self.create_plan("forward", target, None, None, {rec.address}, source=rec.address,
                                        guard=still_allowed, asset=rec.asset)
            except (TxError, NetError) as e:
                self.error = f"forward {rec.asset} {rec.address[:8]}…: {e}"[:120]
                continue
            with self.store.lock:
                if not still_allowed():
                    self.store.update_plan(plan, state="failed", error="auto-forward was switched off")
                    continue
            self._broadcast(plan)
            made.append(plan)
        return made


def ensure_tank(app):
    """Create (or return) the SOL gas-tank address record (index 0, forwarding off)."""
    s = app.store
    t = next((a for a in s.addresses if a.chain == "SOL" and a.index == TANK_INDEX), None)
    if t:
        return t
    k = D.derive(app.seed, "SOL", TANK_INDEX, app.network == "test")
    t = AddressRec(asset="SOL", chain="SOL", index=TANK_INDEX, address=k.address, path=k.path,
                   created=time.time(), label="gas tank", forward_to="")
    s.add_address(t)
    return t
