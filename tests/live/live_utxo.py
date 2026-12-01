"""Live testnet backtest of the BTC/LTC engine (no funds needed)."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from methyl_wallet import chainmon, derive as D, utxo
from methyl_wallet.net import Http
from methyl_wallet.prices import Prices
from methyl_wallet.store import Store, AddressRec, seal_key

seed = D.seed_from_mnemonic(D.new_mnemonic())
ok = True
def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, info)

for chain in ("BTC", "LTC"):
    class App: pass
    app = App()
    app.store = Store(os.path.join(tempfile.mkdtemp(), "w.json"), "test"); app.store.attach_key(seal_key(seed, "test"))
    app.seed, app.network, app.gen = seed, "test", 1
    app.foreign, app.bal_cache, app.bal_err = set(), {}, {}
    app.integrity_ok = True; app.http = Http(); app.prices = Prices(app.http)
    eng = chainmon.Engine(app, chain)
    api = eng.api
    api.verify_identity(); check(f"{chain} genesis matches testnet", True)
    h, bh = api.tip(); check(f"{chain} tip", h > 0, h)
    f = api.fees(); check(f"{chain} fee estimates", f["fast"] >= f["slow"] >= 1, f)
    # pick a P2WPKH output from a recent block as a real address to watch
    addr = None
    for back in range(0, 30):
        txs = app.http.get(f"{api.base}/block/{api.block_hash(h - back)}/txs").json()
        for t in txs[1:]:
            for o in t["vout"]:
                if o.get("scriptpubkey_type") == "v0_p2wpkh":
                    a = o["scriptpubkey_address"]
                    if app.http.s.get(f"{api.base}/address/{a}/utxo").status_code == 200:
                        addr = a; break
            if addr: break
        if addr: break
    stats = app.http.get(f"{api.base}/address/{addr}").json()
    rec = AddressRec(asset=chain, chain=chain, index=99, address=addr, path="watch", created=0)
    app.store.add_address(rec)
    eng.sync(app.gen)
    inc = sum(t.amount for t in app.store.txs if t.direction == "in" and t.status == "confirmed")
    funded = stats["chain_stats"]["funded_txo_sum"]
    n = stats["chain_stats"]["tx_count"]
    check(f"{chain} monitor parsed real history of {addr[:14]}…", len(app.store.txs) > 0,
          f"{len(app.store.txs)} events / {n} txs, received {inc} vs explorer funded {funded}")
    utx = sum(u["value"] for u in eng.utxos.get(addr, []))
    m = stats["mempool_stats"]
    bal = funded - stats["chain_stats"]["spent_txo_sum"] + m["funded_txo_sum"] - m["spent_txo_sum"]
    pend = [(t.direction, t.status) for t in app.store.txs if t.status == "pending"]
    print("   mempool:", m["tx_count"], "tx; pending events:", pend)
    check(f"{chain} UTXO set matches explorer balance", utx == bal, f"{utx} vs {bal}")
    # signed tx spending a non-existent coin: the node must parse it and only complain the input is missing
    k = D.derive(seed, chain, 1, True)
    fake = [{"txid": os.urandom(32).hex(), "vout": 0, "value": 50_000, "address": k.address}]
    raw, txid, vs = utxo.build_and_sign(chain, "test", fake, [(addr, 40_000)], {k.address: k.privkey}, locktime=h)
    try:
        api.broadcast(raw); check(f"{chain} broadcast of fake-input tx refused", False)
    except utxo.BroadcastRejected as e:
        check(f"{chain} node decoded our signed tx (rejects only the missing input)",
              "missing" in str(e).lower() or "orphan" in str(e).lower(), str(e)[:90])
    st = api.tx_status(txid)
    check(f"{chain} unknown txid -> status None", st is None)
print("ALL PASS" if ok else "SOME FAILED")
