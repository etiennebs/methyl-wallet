"""SOL + USDC-SPL engine against a simulated Solana RPC: monitor (R19), durable sends
with identical-bytes rebroadcast and blockhash expiry (R14), USDC forwarding through
the gas tank with CreateIdempotent + TransferChecked in one transaction (R15)."""
import base64
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solders.transaction import Transaction

from methyl_wallet import solchain as S
from methyl_wallet.derive import derive, seed_from_mnemonic
from methyl_wallet.net import USDC
from methyl_wallet.store import AddressRec, Store, seal_key
from methyl_wallet.utxo import TxError

WORDS = "abandon " * 11 + "about"
SEED = seed_from_mnemonic(WORDS)
NET = "test"
OTHER = seed_from_mnemonic("legal winner thank year wave sausage worth useful legal winner thank yellow")
TARGET = derive(OTHER, "SOL", 0, True).address       # "personal wallet" (not ours)
SENDER = derive(OTHER, "SOL", 5, True).address
MINT = USDC[NET]["SOL"]
FEE_PER_SIG = 5000
RENT0 = 890_880
RENT_TOKEN = 2_039_280
SOL = 1_000_000_000


class FakeSol:
    """Just enough of a Solana cluster: lamports, token balances, signatures, statuses."""

    def __init__(self):
        self.height = 1000
        self.slot = 5000
        self.lamports = {}
        self.tokens = {}                  # owner -> USDC units (in its ATA)
        self.sigs = {}                    # address -> [signature dicts], newest first
        self.txs = {}                     # signature -> getTransaction json
        self.status_ = {}                 # signature -> status dict
        self.sent = []                    # raw base64 of every sendTransaction
        self.mode = "ok"                  # ok | drop | reject
        self.bh_n = 0

    # ------------------------------------------------------------ helpers
    def _record(self, sig, keys, pre, post, pre_tok, post_tok, final, fee=FEE_PER_SIG, err=None, n_ix=1):
        self.slot += 1
        self.txs[sig] = {"slot": self.slot, "blockTime": 1_700_000_000,
                         "meta": {"err": err, "fee": fee, "preBalances": pre, "postBalances": post,
                                  "preTokenBalances": pre_tok, "postTokenBalances": post_tok},
                         "transaction": {"message": {"accountKeys": [{"pubkey": k} for k in keys],
                                                     "instructions": [{}] * n_ix}}}
        st = "finalized" if final else "confirmed"
        self.status_[sig] = {"slot": self.slot, "err": err, "confirmationStatus": st}
        for k in set(keys) | {S.ata(o["owner"], MINT) for o in post_tok}:
            self.sigs.setdefault(k, []).insert(0, {"signature": sig, "err": err, "confirmationStatus": st})

    def finalize(self):
        for sig, st in self.status_.items():
            st["confirmationStatus"] = "finalized"
            for lst in self.sigs.values():
                for s in lst:
                    if s["signature"] == sig:
                        s["confirmationStatus"] = "finalized"

    def pay_sol(self, to, lamports, final=True, err=None):
        sig = base64.b32encode(os.urandom(20)).decode()
        pre = [10 * SOL, self.lamports.get(to, 0)]
        ok = err is None
        post = [pre[0] - lamports - FEE_PER_SIG if ok else pre[0] - FEE_PER_SIG, pre[1] + (lamports if ok else 0)]
        if ok:
            self.lamports[to] = post[1]
        self._record(sig, [SENDER, to], pre, post, [], [], final, err=err)
        return sig

    def pay_usdc(self, to, units, final=True):
        sig = base64.b32encode(os.urandom(20)).decode()
        before = self.tokens.get(to, 0)
        self.tokens[to] = before + units
        pre_tok = [{"mint": MINT, "owner": SENDER, "uiTokenAmount": {"amount": str(10 ** 9)}}]
        if before:
            pre_tok.append({"mint": MINT, "owner": to, "uiTokenAmount": {"amount": str(before)}})
        post_tok = [{"mint": MINT, "owner": SENDER, "uiTokenAmount": {"amount": str(10 ** 9 - units)}},
                    {"mint": MINT, "owner": to, "uiTokenAmount": {"amount": str(before + units)}}]
        self._record(sig, [SENDER, S.ata(SENDER, MINT), S.ata(to, MINT)], [SOL, 0, 0], [SOL - 5000, 0, 0],
                     pre_tok, post_tok, final, n_ix=2)
        return sig


class FakeRpc:
    def __init__(self, c):
        self.c = c

    def verify_identity(self):
        pass

    def block_height(self):
        return self.c.height

    def latest_blockhash(self):
        self.c.bh_n += 1
        from solders.hash import Hash
        return str(Hash.new_unique()), self.c.height + 150

    def fee_for(self, msg):
        return FEE_PER_SIG * msg.header.num_required_signatures

    def balance(self, addr):
        return self.c.lamports.get(addr, 0)

    def account(self, addr):
        if addr in self.c.lamports and self.c.lamports[addr] > 0:
            return {"owner": "11111111111111111111111111111111"}
        owners = {S.ata(o, MINT) for o in self.c.tokens}
        return {"owner": str(S.TOKEN_PROGRAM)} if addr in owners else None

    def token_balance(self, owner, mint):
        assert mint == MINT
        return self.c.tokens.get(owner, 0)

    def rent_min(self, size):
        return RENT0 if size == 0 else RENT_TOKEN

    def signatures(self, addr, limit=25):
        return list(self.c.sigs.get(addr, []))[:limit]

    def tx(self, sig):
        return self.c.txs.get(sig)

    def status(self, sig):
        return self.c.status_.get(sig)

    def send(self, b64):
        self.c.sent.append(b64)
        tx = Transaction.from_bytes(base64.b64decode(b64))
        tx.verify()
        if self.c.mode == "reject":
            raise S.SolRejected("sendTransaction: preflight failed: insufficient funds")
        sig = str(tx.signatures[0])
        if self.c.mode == "ok":
            self.c.status_[sig] = {"slot": self.c.slot + 1, "err": None, "confirmationStatus": "confirmed"}
        return sig


class FakePrices:
    stamp = None

    def value(self, *a):
        return None


class FakeApp:
    def __init__(self):
        d = tempfile.mkdtemp()
        self.store = Store(os.path.join(d, "wallet.json"), NET)
        self.store.attach_key(seal_key(SEED, NET))
        self.seed, self.network, self.gen = SEED, NET, 1
        self.foreign, self.bal_cache, self.bal_err = set(), {}, {}
        self.integrity_ok = True
        self.prices = FakePrices()
        self.http = None


def setup(asset="SOL", autoforward=True, tank=False):
    app = FakeApp()
    c = FakeSol()
    eng = S.SolEngine.__new__(S.SolEngine)
    eng.app, eng.network, eng.api, eng.mint = app, NET, FakeRpc(c), MINT
    eng.height, eng.last_ok, eng.identity_ok, eng.error, eng.balances = None, 0, True, "", {}
    i = app.store.reserve_index("SOL")
    k = derive(SEED, "SOL", i, True)
    rec = AddressRec(asset=asset, chain="SOL", index=i, address=k.address, path=k.path, created=0)
    app.store.add_address(rec)
    app.store.set_policy("default_forward", {**app.store.settings["default_forward"], asset: TARGET})
    app.store.set_policy("autoforward", autoforward)
    if tank:
        t = S.ensure_tank(app)
        c.lamports[t.address] = SOL // 10
    return app, c, eng, rec


def decode(plan):
    tx = Transaction.from_bytes(base64.b64decode(plan.raw_hex))
    tx.verify()
    return tx


# ------------------------------------------------------------------ monitor
def test_incoming_sol_reported_then_finalized():
    app, c, eng, rec = setup(autoforward=False)
    sig = c.pay_sol(rec.address, SOL // 2, final=False)
    new = eng.sync(app.gen)
    assert [t.txid for t in new] == [sig]
    t = new[0]
    assert (t.direction, t.amount, t.status, t.counterparty) == ("in", SOL // 2, "pending", [SENDER])
    assert eng.sync(app.gen) == []                      # not reported twice
    c.finalize()
    eng.sync(app.gen)
    t = next(t for t in app.store.txs if t.txid == sig)
    assert t.status == "confirmed" and t.confirmations == 1
    assert rec.status == "paid" and rec.received == SOL // 2


def test_failed_transaction_ignored():
    app, c, eng, rec = setup(autoforward=False)
    c.pay_sol(rec.address, SOL, err={"InstructionError": [0, "Custom"]})
    assert eng.sync(app.gen) == [] and app.store.txs == []


def test_incoming_usdc_from_token_balances():
    app, c, eng, rec = setup(asset="USDC-SOL", autoforward=False)
    sig = c.pay_usdc(rec.address, 2_500_000)
    new = eng.sync(app.gen)
    assert [(t.txid, t.amount, t.asset, t.counterparty) for t in new] == [(sig, 2_500_000, "USDC-SOL", [SENDER])]
    assert eng.balances[("USDC-SOL", rec.address)] == 2_500_000


# ------------------------------------------------------------------ auto-forward
def test_autoforward_sol_sweeps_full_balance():
    app, c, eng, rec = setup()
    c.pay_sol(rec.address, SOL // 2, final=False)
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == []               # waits for finalization
    c.finalize()
    eng.sync(app.gen)
    made = eng.autoforward(app.gen)
    assert len(made) == 1
    p = made[0]
    assert p.kind == "forward" and p.state == "broadcast" and p.source == rec.address
    assert p.outputs[0] == {"address": TARGET, "value": SOL // 2 - FEE_PER_SIG, "change": False}
    tx = decode(p)
    assert str(tx.message.account_keys[0]) == rec.address and str(tx.signatures[0]) == p.txid
    assert p.meta["last_valid"] == c.height + 150
    assert eng.autoforward(app.gen) == []               # address is busy now
    # persisted before broadcast, with the signed bytes
    assert any(x["id"] == p.id for x in __import__("json").load(open(app.store.path))["plans"])


def test_autoforward_usdc_uses_gas_tank():
    app, c, eng, rec = setup(asset="USDC-SOL", tank=True)
    c.pay_usdc(rec.address, 5_000_000)
    eng.sync(app.gen)
    made = eng.autoforward(app.gen)
    assert len(made) == 1, eng.error
    p = made[0]
    tank = eng.tank()
    tx = decode(p)
    keys = [str(k) for k in tx.message.account_keys]
    assert keys[0] == tank.address                      # tank pays the fee + ATA rent
    assert rec.address in keys and tx.message.header.num_required_signatures == 2
    progs = [keys[ix.program_id_index] for ix in tx.message.instructions]
    assert progs == [str(S.ATA_PROGRAM), str(S.TOKEN_PROGRAM)]
    assert bytes(tx.message.instructions[0].data) == b"\x01"           # CreateIdempotent
    assert bytes(tx.message.instructions[1].data)[0] == 12             # TransferChecked
    assert p.fee == 2 * FEE_PER_SIG and p.meta["rent"] == RENT_TOKEN and p.meta["payer"] == tank.address


def test_usdc_forward_without_tank_refused():
    app, c, eng, rec = setup(asset="USDC-SOL")
    c.pay_usdc(rec.address, 5_000_000)
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == []
    assert "gas tank" in eng.error


def test_tank_never_forwarded_nor_spent_implicitly():
    app, c, eng, rec = setup(tank=True)
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == []
    assert eng.available("SOL") == 0
    with pytest.raises(TxError):
        eng.create_plan("send", TARGET, 1000, asset="SOL")


# ------------------------------------------------------------------ durability (R14)
def test_unknown_signature_rebroadcast_identically_until_expiry():
    app, c, eng, rec = setup()
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    c.mode = "drop"                                     # node accepts, but the tx never lands
    p = eng.autoforward(app.gen)[0]
    assert p.state == "broadcast"
    eng.sync(app.gen)
    eng.sync(app.gen)
    assert len(c.sent) == 3 and len(set(c.sent)) == 1   # identical bytes every time
    c.height = p.meta["last_valid"] + 1
    eng.sync(app.gen)
    assert p.state == "failed" and "never executed" in p.error
    assert len(c.sent) == 3                             # nothing re-sent after expiry


def test_preflight_rejection_blocks_then_abandon_after_expiry():
    app, c, eng, rec = setup(autoforward=False)
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    c.mode = "reject"
    p = eng.create_plan("send", TARGET, SOL // 4, asset="SOL", state="draft")
    eng.send(p)
    assert p.state == "blocked" and "preflight" in p.error
    with pytest.raises(TxError):
        eng.abandon(p)                                  # blockhash still valid
    c.height = p.meta["last_valid"] + 1
    eng.height = c.height
    eng.abandon(p)
    assert p.state == "failed"


def test_confirmed_plan_marks_address_forwarded():
    app, c, eng, rec = setup()
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    p = eng.autoforward(app.gen)[0]
    c.lamports[rec.address] = 0
    c.finalize()
    eng.sync(app.gen)
    assert p.state == "confirmed" and rec.status == "forwarded"


# ------------------------------------------------------------------ rent + fee rules
def test_partial_send_cannot_leave_rent_dust():
    app, c, eng, rec = setup(autoforward=False)
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    with pytest.raises(TxError, match="rent"):
        eng.create_plan("send", TARGET, SOL - FEE_PER_SIG - 1000, asset="SOL")
    p = eng.create_plan("send", TARGET, None, asset="SOL")       # MAX closes the account
    assert p.outputs[0]["value"] == SOL - FEE_PER_SIG


def test_new_destination_needs_rent_minimum():
    app, c, eng, rec = setup(autoforward=False)
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    with pytest.raises(TxError, match="new account"):
        eng.create_plan("send", TARGET, RENT0 - 1, asset="SOL")


def test_usdc_send_paid_by_own_sol_when_it_has_enough():
    app, c, eng, rec = setup(asset="USDC-SOL", autoforward=False)
    c.pay_usdc(rec.address, 5_000_000)
    c.lamports[rec.address] = SOL // 10
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 1_000_000, asset="USDC-SOL")
    tx = decode(p)
    assert str(tx.message.account_keys[0]) == rec.address and tx.message.header.num_required_signatures == 1


def test_usdc_send_with_too_little_own_sol_falls_back_to_tank():
    """Paying fee + rent would leave the source below the rent minimum -> the tank pays."""
    app, c, eng, rec = setup(asset="USDC-SOL", autoforward=False, tank=True)
    c.pay_usdc(rec.address, 5_000_000)
    c.lamports[rec.address] = FEE_PER_SIG + RENT_TOKEN + 10      # would leave 10 lamports
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 1_000_000, asset="USDC-SOL")
    assert p.meta["payer"] == eng.tank().address


def test_forward_target_cannot_be_own_address():
    app, c, eng, rec = setup(autoforward=False)
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    with pytest.raises(TxError, match="own"):
        eng.create_plan("forward", rec.address, None, asset="SOL")


# ------------------------------------------------------------------ UI
def _render(app, eng, plan):
    from methyl_wallet import app as A
    from methyl_wallet import ui_send
    from methyl_wallet.term import Canvas
    app.engines = {"SOL": eng}
    app.prices.value = lambda *a: None
    A.Screen.app = app
    flow = ui_send.SendFlow(app, plan.asset)
    cv = Canvas(140, 40)
    ui_send.SendReview(flow, plan).draw(cv, 0, 40)
    return "\n".join("".join(r) for r in cv.ch)


def test_send_review_renders_sol_and_usdc_plans():
    app, c, eng, rec = setup(autoforward=False)
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, SOL // 4, asset="SOL", state="draft")
    out = _render(app, eng, p)
    assert "exact, from getFeeForMessage" in out and "valid until" in out and TARGET in out

    app, c, eng, rec = setup(asset="USDC-SOL", autoforward=False, tank=True)
    c.pay_usdc(rec.address, 5_000_000)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 1_000_000, asset="USDC-SOL", state="draft")
    out = _render(app, eng, p)
    assert "gas tank" in out and "SOL fee" in out


def test_send_flow_sol_availability_excludes_tank():
    from methyl_wallet import ui_send
    app, c, eng, rec = setup(autoforward=False, tank=True)
    c.pay_sol(rec.address, SOL)
    eng.sync(app.gen)
    app.engines = {"SOL": eng}
    f = ui_send.SendFlow(app, "SOL")
    assert f.avail() == SOL and f.spendable_total("SOL") == SOL
