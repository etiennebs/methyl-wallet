"""BTC/LTC engine against a simulated Esplora backend: monitor, reports, durable
plans (R2), eligibility (R10), reorgs (R11), staleness (R20), fee economics (R21)."""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from methyl_wallet import chainmon
from methyl_wallet.derive import derive, seed_from_mnemonic
from methyl_wallet.net import NetError
from methyl_wallet.store import AddressRec, Store, seal_key
from methyl_wallet.utxo import BroadcastRejected

WORDS = "abandon " * 11 + "about"
SEED = seed_from_mnemonic(WORDS)
NET = "test"
OTHER = seed_from_mnemonic("legal winner thank year wave sausage worth useful legal winner thank yellow")
TARGET = derive(OTHER, "BTC", 0, True).address          # "personal wallet" (not ours)
SENDER = derive(OTHER, "BTC", 5, True).address


class FakeChain:
    def __init__(self):
        self.height = 1000
        self.hashes = {h: f"{h:064x}" for h in range(0, 2000)}
        self.txs = {}            # txid -> esplora tx json
        self.spent = {}          # (txid, vout) -> spending txid
        self.broadcasts = []
        self.mode = "ok"         # ok | timeout | reject | conflict
        self.conflict_status = {"confirmed": False}
        self.store_path = None
        self.saw_plan_before_broadcast = None

    def pay(self, address, value, confirmed=True, txid=None):
        txid = txid or os.urandom(32).hex()
        st = {"confirmed": confirmed}
        if confirmed:
            st.update(block_height=self.height, block_hash=self.hashes[self.height], block_time=time.time())
        self.txs[txid] = {"txid": txid, "fee": 141, "weight": 561, "status": st,
                          "vin": [{"prevout": {"scriptpubkey_address": SENDER, "value": value + 141}}],
                          "vout": [{"scriptpubkey_address": address, "value": value}]}
        return txid

    def mine(self, n=1):
        self.height += n
        for t in self.txs.values():
            if not t["status"]["confirmed"]:
                t["status"] = {"confirmed": True, "block_height": self.height,
                               "block_hash": self.hashes[self.height], "block_time": time.time()}


class FakeApi:
    def __init__(self, chain):
        self.c = chain

    def verify_identity(self):
        pass

    def tip(self):
        return self.c.height, self.c.hashes[self.c.height]

    def block_hash(self, h):
        return self.c.hashes[h]

    def fees(self):
        return {"fast": 3, "normal": 2, "slow": 1, "minimum": 1}

    def address_txs(self, address, stop_txids=frozenset(), max_pages=20, after=None):
        if after is not None:
            return [], None
        out = [t for t in self.c.txs.values() if any(v.get("scriptpubkey_address") == address for v in t["vout"])
               or any(v.get("prevout", {}).get("scriptpubkey_address") == address for v in t["vin"])]
        return sorted(out, key=lambda t: -(t["status"].get("block_height") or 10 ** 9)), None

    def utxos(self, address):
        out = []
        for t in self.c.txs.values():
            for n, v in enumerate(t["vout"]):
                if v.get("scriptpubkey_address") == address and (t["txid"], n) not in self.c.spent:
                    out.append({"txid": t["txid"], "vout": n, "value": v["value"], "status": dict(t["status"])})
        return out

    def tx_status(self, txid):
        t = self.c.txs.get(txid)
        return dict(t["status"]) if t else None

    def outspend(self, txid, vout):
        sp = self.c.spent.get((txid, int(vout)))
        st = dict(self.c.txs[sp]["status"]) if sp in self.c.txs else dict(self.c.conflict_status)
        return {"spent": bool(sp), "txid": sp, "status": st}

    def broadcast(self, raw_hex):
        self.c.broadcasts.append(raw_hex)
        if self.c.store_path and self.c.saw_plan_before_broadcast is None:
            doc = json.load(open(self.c.store_path))
            self.c.saw_plan_before_broadcast = any(p["raw_hex"] == raw_hex for p in doc["plans"])
        if self.c.mode == "timeout":
            raise NetError("broadcast outcome unknown: timeout")
        if self.c.mode == "reject":
            raise BroadcastRejected("min relay fee not met")
        from bitcointx.core import CTransaction, b2x
        tx = CTransaction.deserialize(bytes.fromhex(raw_hex))
        txid = b2x(tx.GetTxid()[::-1])
        if txid not in self.c.txs:
            vin = []
            for i in tx.vin:
                ptx, pn = b2x(i.prevout.hash[::-1]), i.prevout.n
                self.c.spent[(ptx, pn)] = txid
                pv = self.c.txs[ptx]["vout"][pn]
                vin.append({"prevout": {"scriptpubkey_address": pv["scriptpubkey_address"], "value": pv["value"]}})
            from bitcointx import select_chain_params
            vout = [{"scriptpubkey_address": _addr(o.scriptPubKey), "value": o.nValue} for o in tx.vout]
            self.c.txs[txid] = {"txid": txid, "fee": 0, "weight": 0, "status": {"confirmed": False}, "vin": vin, "vout": vout}
        return txid


def _addr(spk):
    from embit import bech32
    return bech32.encode("tb", spk[0], bytes(spk[2:]))


class FakePrices:
    stamp = time.time()

    def value(self, asset, units, fiat="eur"):
        return units / 1e8 * 50000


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


def setup(autoforward=True):
    app = FakeApp()
    chain = FakeChain()
    chain.store_path = app.store.path
    eng = chainmon.Engine.__new__(chainmon.Engine)
    eng.app, eng.chain, eng.network = app, "BTC", NET
    eng.api, eng.utxos, eng.tip_height, eng.last_ok, eng.identity_ok, eng.error = FakeApi(chain), {}, None, 0, True, ""
    eng.cursors = {}
    i = app.store.reserve_index("BTC")
    k = derive(SEED, "BTC", i, True)
    rec = AddressRec(asset="BTC", chain="BTC", index=i, address=k.address, path=k.path, created=0)
    app.store.add_address(rec)
    app.store.set_policy("default_forward", {**app.store.settings["default_forward"], "BTC": TARGET})
    app.store.set_policy("autoforward", autoforward)
    return app, chain, eng, rec


def test_incoming_payment_report():
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 50_000, confirmed=False)
    new = eng.sync(app.gen)
    assert len(new) == 1 and new[0].amount == 50_000 and new[0].status == "pending"
    assert new[0].counterparty == [SENDER] and new[0].fee == 141 and new[0].fiat_eur == 25.0
    assert rec.status == "paid"
    chain.mine()
    assert eng.sync(app.gen) == [], "a known payment must not be reported twice"
    t = app.store.txs[0]
    assert t.status == "confirmed" and t.confirmations == 1 and t.block == chain.height


def test_autoforward_waits_for_confirmation_then_forwards():
    app, chain, eng, rec = setup()
    chain.pay(rec.address, 80_000, confirmed=False)
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == [], "R10: unconfirmed funds must not be forwarded"
    chain.mine()
    eng.sync(app.gen)
    plans = eng.autoforward(app.gen)
    assert len(plans) == 1
    p = plans[0]
    assert chain.saw_plan_before_broadcast, "R2: plan must be on disk before broadcast"
    assert p.outputs == [{"address": TARGET, "value": 80_000 - p.fee, "change": False}]
    assert p.state == "broadcast" and rec.status == "forwarding"
    assert eng.autoforward(app.gen) == [], "no second plan while one is live"
    chain.mine()
    eng.sync(app.gen)
    assert p.state == "confirmed" and rec.status == "forwarded"


def test_ambiguous_broadcast_rebroadcasts_identical_bytes():
    app, chain, eng, rec = setup()
    chain.pay(rec.address, 90_000)
    eng.sync(app.gen)
    chain.mode = "timeout"
    p = eng.autoforward(app.gen)[0]
    assert p.state == "signed" and "unknown" in p.error, "timeout is NOT a failure"
    assert eng.autoforward(app.gen) == [] and len(app.store.plans) == 1, "inputs stay reserved"
    chain.mode = "ok"
    eng.sync(app.gen)                                   # reconcile
    assert len(set(chain.broadcasts)) == 1, "only the identical signed bytes may be rebroadcast"
    assert p.state == "broadcast"


def test_conflict_fails_plan_and_releases_inputs():
    app, chain, eng, rec = setup()
    chain.pay(rec.address, 90_000)
    eng.sync(app.gen)
    chain.mode = "timeout"
    p = eng.autoforward(app.gen)[0]
    for i in p.inputs:                                  # someone else spent it (e.g. restored elsewhere)
        chain.spent[(i["txid"], i["vout"])] = "ff" * 32
    chain.mode = "ok"
    eng.sync(app.gen)
    assert p.state == "blocked" and app.store.reserved_outpoints("BTC"),         "an UNCONFIRMED conflict may still be replaced - keep the reservation (Codex P2 #3)"
    chain.conflict_status = {"confirmed": True, "block_height": chain.height - 7, "block_hash": "x"}
    eng.sync(app.gen)
    assert p.state == "failed" and app.store.reserved_outpoints("BTC") == set()


def test_gates_stale_locked_unapproved_tiny():
    app, chain, eng, rec = setup()
    chain.pay(rec.address, 90_000)
    eng.sync(app.gen)
    eng.last_ok = time.time() - 10_000
    assert eng.autoforward(app.gen) == [], "R20: stale chain view"
    eng.last_ok = time.time()
    app.integrity_ok = False
    assert eng.autoforward(app.gen) == [], "unapproved data"
    app.integrity_ok = True
    app.seed = None
    assert eng.autoforward(app.gen) == [], "locked"
    app.seed = SEED
    app2, chain2, eng2, rec2 = setup()
    chain2.pay(rec2.address, 600)                       # net would be < 3 x fee
    eng2.sync(app2.gen)
    assert eng2.autoforward(app2.gen) == [], "R21: dust-ish deposits are left for a manual sweep"


def test_forward_off_and_self_forward():
    app, chain, eng, rec = setup()
    app.store.update_address(rec, forward_to="")
    chain.pay(rec.address, 90_000)
    eng.sync(app.gen)
    assert eng.autoforward(app.gen) == []


def test_reorg_moves_event_back_to_pending():
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 50_000)
    eng.sync(app.gen)
    t = app.store.txs[0]
    assert t.status == "confirmed"
    chain.hashes[t.block] = "ab" * 32                  # block replaced
    chain.txs[t.txid]["status"] = {"confirmed": False}  # tx back in the mempool
    eng._check_reorgs(app.gen)
    assert t.status == "pending" and t.block is None


def test_manual_send_with_change():
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 200_000)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 50_000, 2.0)
    eng.send(p)
    change = [o for o in p.outputs if o["change"]]
    assert len(change) == 1 and p.outputs[0] == {"address": TARGET, "value": 50_000, "change": False}
    crec = app.store.find_address(change[0]["address"])
    assert crec.branch == 1 and crec.forward_to == "" and crec.path.split("/")[-2] == "1"
    assert sum(i["value"] for i in p.inputs) == sum(o["value"] for o in p.outputs) + p.fee
    try:
        eng.create_plan("send", TARGET, 10_000, 2.0)
        raise AssertionError("coins are reserved / unconfirmed change must not be spent")
    except Exception as e:
        assert "spendable" in str(e) or "insufficient" in str(e), e


def test_draft_is_never_auto_broadcast_and_expires():
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 200_000)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 50_000, 2.0, state="draft")
    eng.sync(app.gen)
    assert chain.broadcasts == [] and p.state == "draft", "a draft must wait for the user"
    assert app.store.reserved_outpoints("BTC"), "draft inputs are reserved during review"
    path = app.store.path
    app.store.close()
    s2 = Store(path, NET)                     # crash + restart: draft is cancelled
    assert s2.plans[0].state == "failed" and s2.reserved_outpoints("BTC") == set()
    s2.close()


def test_user_send_goes_out_once():
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 200_000)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 50_000, 2.0, state="draft")
    eng.send(p)
    assert p.state == "broadcast" and len(chain.broadcasts) == 1


def test_tampered_plan_state_is_never_broadcast():
    """Codex P2 #1: a cancelled send edited back to 'signed' in wallet.json must not go out."""
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 200_000)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 50_000, 2.0, state="draft")
    app.store.update_plan(p, state="failed", error="cancelled")
    path = app.store.path
    app.store.close()
    doc = json.load(open(path))
    doc["plans"][0]["state"] = "signed"
    open(path, "w").write(json.dumps(doc))
    s2 = Store(path, NET)
    assert not s2.attach_key(seal_key(SEED, NET)), "plan tampering must break the seal"
    app.store = s2
    eng.sync(app.gen)
    assert chain.broadcasts == [], "unapproved data: nothing may be broadcast"
    s2.close()


def test_forward_policy_rechecked_before_commit():
    """Codex P2 #2: switching auto-forward off while a forward is being planned stops it."""
    app, chain, eng, rec = setup()
    chain.pay(rec.address, 90_000)
    eng.sync(app.gen)
    real_fees = eng.api.fees

    def fees_and_switch_off():
        app.store.set_policy("autoforward", False)       # user flips the switch mid-planning
        return real_fees()
    eng.api.fees = fees_and_switch_off
    assert eng.autoforward(app.gen) == [] and chain.broadcasts == []
    assert app.store.reserved_outpoints("BTC") == set()


def test_confirmed_plan_recovers_from_reorg():
    """Codex P2 #4."""
    app, chain, eng, rec = setup()
    chain.pay(rec.address, 90_000)
    eng.sync(app.gen)
    p = eng.autoforward(app.gen)[0]
    chain.mine()
    eng.sync(app.gen)
    assert p.state == "confirmed"
    chain.hashes[p.block] = "cd" * 32                    # that block is replaced
    chain.txs[p.txid]["status"] = {"confirmed": False}   # tx back in the mempool
    eng.sync(app.gen)
    assert p.state == "broadcast" and app.store.reserved_outpoints("BTC"), "reservation restored"


def test_rejection_blocks_and_user_can_abandon():
    """Codex P2 #6: a rejected send is not silently failed or stuck forever."""
    app, chain, eng, rec = setup(autoforward=False)
    chain.pay(rec.address, 200_000)
    eng.sync(app.gen)
    p = eng.create_plan("send", TARGET, 50_000, 2.0, state="draft")
    chain.mode = "reject"
    eng.send(p)
    assert p.state == "blocked" and app.store.reserved_outpoints("BTC")
    eng.abandon(p)
    assert p.state == "failed" and app.store.reserved_outpoints("BTC") == set()


def test_taproot_program_length():
    """Codex P2 #7: a v1 address with a 20-byte program would be anyone-spendable."""
    from embit import bech32
    from methyl_wallet.validate import validate
    from methyl_wallet.utxo import TxError, script_for
    bad = bech32.bech32_encode(bech32.Encoding.BECH32M, "tb", [1] + bech32.convertbits(bytes(20), 8, 5))
    assert not validate("BTC", bad, "test")[0]
    try:
        script_for("BTC", "test", bad)
        raise AssertionError
    except TxError:
        pass


def test_recovery_scans_change_branch():
    """Codex P2 #5: change outputs must be found when restoring from words."""
    from methyl_wallet import recovery
    change0 = derive(SEED, "BTC", 0, True, 1).address
    orig = recovery.balances.balance
    recovery.balances.balance = lambda http, net, asset, addr: (5000, 5000, True) if addr == change0 else (0, 0, False)
    try:
        found, nxt, errors = recovery.scan(SEED, NET, None, gap=3)
    finally:
        recovery.balances.balance = orig
    ch = [r for r in found if r.branch == 1]
    assert len(ch) == 1 and ch[0].address == change0 and ch[0].forward_to == ""
    assert nxt["BTC/change"] == 1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
