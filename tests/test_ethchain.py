"""ETH + USDC-ERC20 engine against a simulated JSON-RPC node: monitor (R17/R18), finalized-only
forwarding (R11), nonce-durable plans (R12), staged gas-tank top-ups (R13)."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eth_account import Account
from eth_account.typed_transactions import TypedTransaction
from eth_utils import keccak
from hexbytes import HexBytes

from methyl_wallet import ethchain as E
from methyl_wallet.derive import derive, seed_from_mnemonic
from methyl_wallet.net import USDC, NetError
from methyl_wallet.store import AddressRec, Store, seal_key
from methyl_wallet.utxo import TxError

WORDS = "abandon " * 11 + "about"
SEED = seed_from_mnemonic(WORDS)
NET = "test"
OTHER = seed_from_mnemonic("legal winner thank year wave sausage worth useful legal winner thank yellow")
TARGET = derive(OTHER, "ETH", 0, True).address
SENDER = derive(OTHER, "ETH", 5, True).address
TOKEN = USDC[NET]["ETH"]
ETH = 10 ** 18
BASE_FEE = 10 * 10 ** 9
TIP = 10 ** 9
MAX_FEE = 2 * BASE_FEE + TIP


def h(n):
    return hex(n)


class FakeNode:
    def __init__(self):
        self.head = 1000
        self.final = 990
        self.blocks = {}                  # n -> list of tx dicts
        self.receipts = {}
        self.logs = []
        self.eth = {}                     # addr.lower() -> wei (latest)
        self.eth_final = {}
        self.usdc = {}
        self.usdc_final = {}
        self.nonces = {}                  # addr.lower() -> latest
        self.sent = []
        self.mode = "ok"                  # ok | drop | reject
        self.mempool = {}

    def mine(self, n=1):
        self.head += n

    def finalize_all(self):
        self.final = self.head
        self.eth_final = dict(self.eth)
        self.usdc_final = dict(self.usdc)

    def pay_eth(self, to, value, block=None):
        block = block or self.head
        th = "0x" + os.urandom(32).hex()
        self.blocks.setdefault(block, []).append({"hash": th, "from": SENDER.lower(), "to": to.lower(), "value": h(value)})
        self.receipts[th] = {"status": "0x1", "blockNumber": h(block), "blockHash": "0xb%d" % block,
                             "gasUsed": h(21000), "effectiveGasPrice": h(BASE_FEE)}
        self.eth[to.lower()] = self.eth.get(to.lower(), 0) + value
        return th

    def pay_usdc(self, to, amount, block=None):
        block = block or self.head
        th = "0x" + os.urandom(32).hex()
        self.logs.append({"address": TOKEN.lower(), "topics": [E.TRANSFER_TOPIC, E._pad(SENDER), E._pad(to)],
                          "data": h(amount), "blockNumber": h(block), "transactionHash": th, "logIndex": "0x0"})
        self.receipts[th] = {"status": "0x1", "blockNumber": h(block), "blockHash": "0xb%d" % block,
                             "gasUsed": h(50000), "effectiveGasPrice": h(BASE_FEE)}
        self.usdc[to.lower()] = self.usdc.get(to.lower(), 0) + amount
        return th

    def include(self, raw, block=None):
        """Mine a transaction we broadcast: apply value / token transfer, bump the nonce."""
        block = block or self.head
        t = TypedTransaction.from_bytes(HexBytes(raw[2:])).as_dict()
        frm = Account.recover_transaction(raw).lower()
        th = "0x" + keccak(HexBytes(raw)).hex()
        to = "0x" + bytes(t["to"]).hex()
        gas_cost = t["gas"] * (BASE_FEE + TIP) // 2
        self.eth[frm] -= t["value"] + gas_cost
        if to == TOKEN.lower():
            data = bytes(t["data"])
            dst, amt = "0x" + data[16:36].hex(), int.from_bytes(data[36:68], "big")
            self.usdc[frm] -= amt
            self.usdc[dst] = self.usdc.get(dst, 0) + amt
            self.logs.append({"address": TOKEN.lower(), "topics": [E.TRANSFER_TOPIC, E._pad(frm), E._pad(dst)],
                              "data": h(amt), "blockNumber": h(block), "transactionHash": th, "logIndex": "0x0"})
        else:
            self.eth[to] = self.eth.get(to, 0) + t["value"]
            self.blocks.setdefault(block, []).append({"hash": th, "from": frm, "to": to, "value": h(t["value"])})
        self.receipts[th] = {"status": "0x1", "blockNumber": h(block), "blockHash": "0xb%d" % block,
                             "gasUsed": h(t["gas"] // 2), "effectiveGasPrice": h(BASE_FEE + TIP)}
        self.nonces[frm] = self.nonces.get(frm, 0) + 1
        return th


class FakeRpc:
    def __init__(self, n):
        self.n = n
        self.usdc = TOKEN

    def verify_identity(self):
        pass

    def head(self):
        return self.n.head

    def finalized(self):
        return self.n.final

    def block(self, k):
        if k > self.n.head:
            return None
        return {"hash": "0xb%d" % k, "timestamp": h(1_700_000_000 + k), "transactions": self.n.blocks.get(k, [])}

    def balance(self, a, tag="latest"):
        return (self.n.eth_final if tag == "finalized" else self.n.eth).get(a.lower(), 0)

    def usdc_balance(self, a, tag="latest"):
        return (self.n.usdc_final if tag == "finalized" else self.n.usdc).get(a.lower(), 0)

    def nonce(self, a, tag="latest"):
        return self.n.nonces.get(a.lower(), 0)

    def fees(self):
        return MAX_FEE, TIP

    def estimate(self, tx):
        return 52_000

    def code(self, a):
        return "0x"

    def logs(self, frm, to, topics):
        out = []
        for lg in self.n.logs:
            b = int(lg["blockNumber"], 16)
            if not frm <= b <= to:
                continue
            if topics[1] is not None and lg["topics"][1] not in topics[1]:
                continue
            if len(topics) > 2 and topics[2] is not None and lg["topics"][2] not in topics[2]:
                continue
            out.append(lg)
        return out

    def receipt(self, th):
        return self.n.receipts.get(th)

    def tx(self, th):
        return self.n.mempool.get(th)

    def send(self, raw):
        self.n.sent.append(raw)
        if self.n.mode == "reject":
            raise E.EthRejected("eth_sendRawTransaction: insufficient funds for gas * price + value")
        th = "0x" + keccak(HexBytes(raw)).hex()
        self.n.mempool[th] = {"hash": th}
        if self.n.mode == "drop":
            raise NetError("timeout")
        return th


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


def setup(asset="ETH", autoforward=True, tank=False):
    app = FakeApp()
    n = FakeNode()
    eng = E.EthEngine.__new__(E.EthEngine)
    eng.app, eng.network, eng.api = app, NET, FakeRpc(n)
    eng.head = eng.final = None
    eng.last_ok, eng.identity_ok, eng.error = 0, True, ""
    eng.balances, eng.final_bal, eng.eth_on = {}, {}, {}
    eng.direct_caught_up = False
    i = app.store.reserve_index("ETH")
    k = derive(SEED, "ETH", i, True)
    rec = AddressRec(asset=asset, chain="ETH", index=i, address=k.address, path=k.path, created=0)
    app.store.add_address(rec)
    app.store.set_policy("default_forward", {**app.store.settings["default_forward"], asset: TARGET})
    app.store.set_policy("autoforward", autoforward)
    if tank:
        t = E.ensure_tank(app)
        n.eth[t.address.lower()] = ETH // 10
        n.eth_final[t.address.lower()] = ETH // 10
    eng.sync(app.gen)                     # sets cursors at the current head
    return app, n, eng, rec


def decode(plan):
    t = TypedTransaction.from_bytes(HexBytes(plan.raw_hex[2:])).as_dict()
    return t, Account.recover_transaction(plan.raw_hex)


# ------------------------------------------------------------------ monitor
def test_direct_eth_payment_reported_then_finalized():
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    th = n.pay_eth(rec.address, ETH // 2)
    new = eng.sync(app.gen)
    assert [(t.txid, t.amount, t.direction, t.status) for t in new] == [(th, ETH // 2, "in", "pending")]
    assert new[0].counterparty == [E.checksum(SENDER)]
    assert eng.sync(app.gen) == []
    n.mine(3)
    n.finalize_all()
    eng.sync(app.gen)
    t = next(t for t in app.store.txs if t.txid == th)
    assert t.status == "confirmed" and rec.status == "paid" and rec.received == ETH // 2


def test_usdc_log_payment_and_cursor_persists():
    app, n, eng, rec = setup(asset="USDC-ETH", autoforward=False)
    n.mine()
    th = n.pay_usdc(rec.address, 7_000_000)
    new = eng.sync(app.gen)
    assert [(t.txid, t.amount, t.asset) for t in new] == [(th, 7_000_000, "USDC-ETH")]
    assert app.store.cursors[f"ETH:{NET}:usdc"] == n.head
    s2 = Store.__new__(Store)                 # cursor survives a restart
    import json
    assert json.load(open(app.store.path))["cursors"][f"ETH:{NET}:usdc"] == n.head
    _ = s2


def test_reverted_and_zero_value_ignored():
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    th = n.pay_eth(rec.address, ETH)
    n.receipts[th]["status"] = "0x0"
    n.eth[rec.address.lower()] -= ETH                      # a reverted payment moves nothing
    n.blocks[n.head].append({"hash": "0x" + "00" * 32, "from": SENDER.lower(), "to": rec.address.lower(), "value": "0x0"})
    assert eng.sync(app.gen) == []


def test_orphaned_event_detected():
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    th = n.pay_eth(rec.address, ETH)
    eng.sync(app.gen)
    n.receipts[th]["blockHash"] = "0xdifferent"          # block replaced before finality
    n.mine(2)
    n.finalize_all()
    eng.sync(app.gen)
    assert next(t for t in app.store.txs if t.txid == th).status == "orphaned"


# ------------------------------------------------------------------ forwarding
def test_autoforward_eth_only_finalized_and_conservative_max():
    app, n, eng, rec = setup()
    n.mine()
    n.pay_eth(rec.address, ETH // 2)
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == []                # not final yet
    n.finalize_all()
    eng.sync(app.gen)
    p = eng.autoforward(app.gen)[0]
    t, signer = decode(p)
    assert signer == rec.address and t["chainId"] == 11155111 and t["nonce"] == 0
    assert t["gas"] == 21000 and t["maxFeePerGas"] == MAX_FEE
    assert t["value"] == ETH // 2 - 21000 * MAX_FEE and p.meta["remainder"] == 0
    assert "0x" + bytes(t["to"]).hex() == TARGET.lower()
    assert p.state == "broadcast" and eng.autoforward(app.gen) == []        # address busy


def test_forward_confirms_after_finality():
    app, n, eng, rec = setup()
    n.mine()
    n.pay_eth(rec.address, ETH)
    n.finalize_all()
    eng.sync(app.gen)
    p = eng.autoforward(app.gen)[0]
    n.mine()
    n.include(p.raw_hex)
    eng.sync(app.gen)
    assert p.state == "broadcast" and p.block == n.head
    n.mine(2)
    n.finalize_all()
    eng.sync(app.gen)
    assert p.state == "confirmed" and rec.status == "forwarded"


def test_identical_bytes_rebroadcast_then_nonce_superseded():
    app, n, eng, rec = setup()
    n.mine()
    n.pay_eth(rec.address, ETH)
    n.finalize_all()
    eng.sync(app.gen)
    n.mode = "drop"
    p = eng.autoforward(app.gen)[0]
    assert p.state == "signed"                           # outcome unknown, never "failed"
    eng.sync(app.gen)
    eng.sync(app.gen)
    assert len(n.sent) == 3 and len(set(n.sent)) == 1
    n.nonces[rec.address.lower()] = 1                    # something else used nonce 0
    eng.sync(app.gen)
    assert p.state == "failed" and "never executed" in p.error


def test_usdc_forward_staged_through_gas_tank():
    app, n, eng, rec = setup(asset="USDC-ETH", tank=True)
    n.mine()
    n.pay_usdc(rec.address, 20_000_000)
    n.finalize_all()
    eng.sync(app.gen)
    made = eng.autoforward(app.gen)
    assert len(made) == 1 and made[0].kind == "topup", eng.error
    top = made[0]
    t, signer = decode(top)
    tank = eng.tank()
    assert signer == tank.address and "0x" + bytes(t["to"]).hex() == rec.address.lower()
    need = int(52_000 * E.GAS_HEADROOM) * MAX_FEE
    assert top.outputs[0]["value"] == int(need * 1.1) + 1
    assert eng.autoforward(app.gen) == []                # waits for the top-up
    n.mine()
    n.include(top.raw_hex)
    n.mine(2)
    n.finalize_all()
    eng.sync(app.gen)
    assert top.state == "confirmed"
    made = eng.autoforward(app.gen)
    assert len(made) == 1 and made[0].kind == "forward" and made[0].asset == "USDC-ETH"
    t, signer = decode(made[0])
    data = bytes(t["data"])
    assert signer == rec.address and "0x" + bytes(t["to"]).hex() == TOKEN.lower()
    assert data[:4].hex() == "a9059cbb" and "0x" + data[16:36].hex() == TARGET.lower()
    assert int.from_bytes(data[36:68], "big") == 20_000_000 and t["value"] == 0


def test_usdc_forward_without_tank_waits_with_message():
    app, n, eng, rec = setup(asset="USDC-ETH")
    n.mine()
    n.pay_usdc(rec.address, 20_000_000)
    n.finalize_all()
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == [] and "gas tank" in eng.error


def test_tank_daily_budget():
    app, n, eng, rec = setup(asset="USDC-ETH", tank=True)
    n.mine()
    n.pay_usdc(rec.address, 20_000_000)
    n.finalize_all()
    eng.sync(app.gen)
    import methyl_wallet.ethchain as mod
    old = mod.TANK_DAILY[NET]
    mod.TANK_DAILY[NET] = 1
    try:
        assert eng.autoforward(app.gen) == [] and "budget" in eng.error
    finally:
        mod.TANK_DAILY[NET] = old


def test_tank_never_spent_implicitly():
    app, n, eng, rec = setup(tank=True)
    eng.sync(app.gen)
    assert eng.available("ETH") == 0
    with pytest.raises(TxError):
        eng.create_plan("send", TARGET, 1000, asset="ETH")


def test_rejected_send_blocks_and_can_be_abandoned_then_nonce_reused():
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    n.pay_eth(rec.address, ETH)
    eng.sync(app.gen)
    n.mode = "reject"
    p = eng.create_plan("send", TARGET, ETH // 4, asset="ETH", state="draft")
    eng.send(p)
    assert p.state == "blocked" and "insufficient" in p.error
    n.mempool.clear()
    eng.abandon(p)
    n.mode = "ok"
    p2 = eng.create_plan("send", TARGET, ETH // 4, asset="ETH")
    assert decode(p2)[0]["nonce"] == p.meta["nonce"]          # same nonce: at most one can ever execute


def test_fee_caps():
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    n.pay_eth(rec.address, 10 ** 15)                    # 0.001 ETH: the fee would be ~44 %
    eng.sync(app.gen)
    with pytest.raises(TxError, match="%"):
        eng.create_plan("send", TARGET, None, asset="ETH")


def test_forward_to_own_address_rejected():
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    n.pay_eth(rec.address, ETH)
    eng.sync(app.gen)
    with pytest.raises(TxError, match="own"):
        eng.create_plan("forward", rec.address, None, asset="ETH")


def test_one_inflight_per_address_across_assets():
    """ETH and USDC on one address share the nonce: the store refuses a second plan."""
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    n.pay_eth(rec.address, ETH)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, ETH // 10, asset="ETH")
    import copy
    p2 = copy.deepcopy(p)
    p2.id, p2.asset = p2.id + "x", "USDC-ETH"
    with pytest.raises(ValueError):
        app.store.add_plan(p2)


def test_send_review_renders_eth_and_usdc():
    from methyl_wallet import app as A
    from methyl_wallet import ui_send
    from methyl_wallet.term import Canvas
    for asset in ("ETH", "USDC-ETH"):
        app, n, eng, rec = setup(asset=asset, autoforward=False)
        n.mine()
        if asset == "ETH":
            n.pay_eth(rec.address, ETH)
        else:
            n.pay_usdc(rec.address, 9_000_000)
            n.eth[rec.address.lower()] = ETH // 100
        eng.sync(app.gen)
        app.engines = {"ETH": eng}
        app.prices.value = lambda *a: None
        A.Screen.app = app
        f = ui_send.SendFlow(app, asset)
        assert f.avail() == (ETH if asset == "ETH" else 9_000_000)
        p = eng.create_plan("send", TARGET, None, asset=asset, state="draft")
        cv = Canvas(150, 40)
        ui_send.SendReview(f, p).draw(cv, 0, 40)
        out = "\n".join("".join(r) for r in cv.ch)
        assert "nonce" in out and "at most" in out and TARGET in out


def test_contract_sent_eth_reported_from_balance_change():
    """Faucets / exchanges pay through contracts: no direct tx - the balance change is the payment."""
    app, n, eng, rec = setup(autoforward=False)
    n.mine()
    n.eth[rec.address.lower()] = ETH // 4                 # arrives without any direct transaction
    new = eng.sync(app.gen)
    assert len(new) == 1 and new[0].amount == ETH // 4 and new[0].status == "pending"
    assert new[0].txid.startswith("balance:")
    assert eng.sync(app.gen) == []                        # not twice
    n.mine(2)
    n.finalize_all()
    eng.sync(app.gen)
    assert next(t for t in app.store.txs if t.txid == new[0].txid).status == "confirmed"
    from methyl_wallet.chainmon import explorer_tx
    assert explorer_tx("test", "ETH", new[0].txid).endswith("/address/" + rec.address)
    n.mine()
    th = n.pay_eth(rec.address, ETH)                       # a normal direct payment is not counted twice
    new = eng.sync(app.gen)
    assert [t.txid for t in new] == [th]


def test_gas_tank_screen_renders_and_copies():
    from methyl_wallet import app as A
    from methyl_wallet.term import Canvas
    app, n, eng, rec = setup(tank=True)
    app.copy = lambda text: setattr(app, "copied", text) or True
    app.cfg = {}
    app.engines = {"ETH": eng}
    A.Screen.app = app
    t = E.ensure_tank(app)
    app.cached_balance = lambda r: (ETH // 200, False)
    g = A.GasTanks()
    cv = Canvas(150, 44)
    g.draw(cv, 0, 44)
    out = "\n".join("".join(r) for r in cv.ch)
    assert "SOL TANK" in out and "ETH TANK" in out and "50%" in out
    g.key("right")
    g.key("c")
    assert app.copied == t.address


def test_no_double_count_while_block_scan_catches_up():
    app, n, eng, rec = setup(autoforward=False)
    n.mine(100)                                            # wallet was closed: 100 blocks to catch up (40 / sync)
    th = n.pay_eth(rec.address, ETH)                       # paid in the newest block, not scanned yet
    first = eng.sync(app.gen)
    assert first == [] and not eng.direct_caught_up        # balance went up, but no guessed event yet
    eng.sync(app.gen)
    got = eng.sync(app.gen)
    ins = [t for t in app.store.txs if t.address == rec.address and t.direction == "in"]
    assert [t.txid for t in ins] == [th] and [t.txid for t in got] == [th]
