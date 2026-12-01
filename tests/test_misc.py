"""Units, Retry-After parsing, recovery cutoffs, foreign-record detection (Codex re-review)."""
import os
import sys
import tempfile
import time
from email.utils import formatdate

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from methyl_wallet import recovery
from methyl_wallet.net import _retry_after
from methyl_wallet.store import from_units, to_units

SEED_WORDS = "abandon " * 11 + "about"


def test_units_exact():
    assert to_units("BTC", "0.1") == 10_000_000
    assert to_units("BTC", 0.1) == 10_000_000
    assert to_units("ETH", "1.000000000000000001") == 10 ** 18 + 1
    assert to_units("USDC-SOL", "12.34") == 12_340_000
    for bad in ("0.000000001", "abc"):
        try:
            to_units("BTC", bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert from_units("BTC", 150_000_000) == 1.5


def test_retry_after_forms():
    assert _retry_after("7") == 7
    d = _retry_after(formatdate(time.time() + 30, usegmt=True))
    assert 25 < d <= 31, d
    assert _retry_after("garbage") is None and _retry_after(None) is None


def test_recovery_cutoff_is_incomplete():
    """Hitting max_index without a clean gap must be reported as an incomplete scan."""
    from methyl_wallet.derive import seed_from_mnemonic
    orig = recovery.balances.balance
    recovery.balances.balance = lambda *a: (1, 1, True)        # every index "used"
    try:
        found, nxt, errors = recovery.scan(seed_from_mnemonic(SEED_WORDS), "test", None, gap=3, max_index=6)
    finally:
        recovery.balances.balance = orig
    assert any("scan stopped" in e for e in errors), errors
    assert all(v == 6 for v in nxt.values()), nxt


def test_asset_chain_mismatch_is_foreign():
    import methyl_wallet.app as A
    from methyl_wallet import term
    from methyl_wallet.derive import derive, seed_from_mnemonic
    from methyl_wallet.store import AddressRec
    tmp = tempfile.mkdtemp()
    A.DATA, A.CONFIG = tmp, os.path.join(tmp, "config.json")
    term.Terminal.size = staticmethod(lambda: (150, 44))
    app = A.App()
    seed = seed_from_mnemonic(SEED_WORDS)
    eth = derive(seed, "ETH", 1, True)
    # a "BTC" record that carries a genuinely derived ETH address must be caught
    app.store.addresses.append(AddressRec(asset="BTC", chain="ETH", index=1, address=eth.address,
                                          path=eth.path, created=0))
    app.unlocked(SEED_WORDS)
    assert eth.address in app.foreign and not app.integrity_ok
    app.lock()
    app.store.close()


def test_lock_cancels_pending_draft():
    """Codex P2 #8: locking while a send waits for 'SEND' must free its coins."""
    import methyl_wallet.app as A
    from methyl_wallet.store import PlanRec
    tmp = tempfile.mkdtemp()
    A.DATA, A.CONFIG = tmp, os.path.join(tmp, "config.json")
    app = A.App()
    app.unlocked(SEED_WORDS)
    app.store.add_plan(PlanRec(id="x", asset="BTC", chain="BTC", kind="send",
                               inputs=[{"txid": "aa" * 32, "vout": 0, "value": 1, "address": "a", "index": 1, "branch": 0}],
                               outputs=[], fee=0, feerate=0, vsize=0, raw_hex="00", txid="bb" * 32, state="draft"))
    assert app.store.reserved_outpoints("BTC")
    app.lock(silent=True)
    assert app.store.plans[0].state == "failed" and not app.store.reserved_outpoints("BTC")
    app.store.close()


def test_history_pagination_resumes():
    """Codex P2 #10: a history longer than the page limit continues next sync instead of being skipped."""
    from methyl_wallet.utxo import Esplora
    txs = [{"txid": f"{i:064x}", "status": {"confirmed": True}} for i in range(100)]

    class H:
        timeout = 5

        def get(self, url):
            class R:
                pass
            r = R()
            if url.endswith("/txs"):
                r.json = lambda: txs[:25]
            else:
                after = url.rsplit("/", 1)[1]
                i = next(n for n, t in enumerate(txs) if t["txid"] == after)
                r.json = lambda: txs[i + 1:i + 26]
            return r
    api = Esplora.__new__(Esplora)
    api.http, api.base = H(), "x"
    first, cur = api.address_txs("addr", max_pages=2)
    assert len(first) == 50 and cur == txs[49]["txid"]
    rest, cur2 = api.address_txs("addr", after=cur, max_pages=10)
    assert len(first) + len(rest) == 100 and cur2 is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
