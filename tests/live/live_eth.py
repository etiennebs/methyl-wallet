"""Live Sepolia (+ mainnet read-only) backtest of EthEngine (no funds needed)."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from methyl_wallet import ethchain as E, derive as D
from methyl_wallet.net import Http, NetError
from methyl_wallet.prices import Prices
from methyl_wallet.store import Store, AddressRec, seal_key
from methyl_wallet.utxo import TxError

ok = True
def check(name, cond, info=""):
    global ok
    ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, info, flush=True)

seed = D.seed_from_mnemonic(D.new_mnemonic())
for net in ("test", "main"):
    class App: pass
    app = App()
    app.store = Store(os.path.join(tempfile.mkdtemp(), "w.json"), net); app.store.attach_key(seal_key(seed, net))
    app.seed, app.network, app.gen = seed, net, 1
    app.foreign, app.bal_cache, app.bal_err = set(), {}, {}
    app.integrity_ok = True; app.http = Http(); app.prices = Prices(app.http)
    eng = E.EthEngine(app); api = eng.api
    api.verify_identity(); check(f"[{net}] chainId", True)
    head, fin = api.head(), api.finalized()
    check(f"[{net}] finalized lags head by ~2 epochs", 30 <= head - fin <= 200, head - fin)
    mf, tip = api.fees(); check(f"[{net}] EIP-1559 fees", mf > tip > 0, f"max {mf/1e9:.3f} gwei, tip {tip/1e9:.3f}")
    # real USDC activity in the last blocks: pick recipients
    logs = api.logs(head - 200, head, [E.TRANSFER_TOPIC])
    check(f"[{net}] USDC Transfer logs found", logs, len(logs))
    rcv = []
    for lg in reversed(logs):
        a = E.checksum(E._unpad(lg["topics"][2]))
        if a not in rcv and api.code(a) == "0x": rcv.append(a)
        if len(rcv) >= 2: break
    # ETH direct: recipients of plain transfers in the head block
    blk = api.block(head)
    eth_rcv = next((E.checksum(t["to"]) for t in blk["transactions"] if t.get("to") and int(t["value"], 16) > 0
                    and t.get("input", "0x") == "0x"), None)
    for a in rcv:
        app.store.add_address(AddressRec(asset="USDC-ETH", chain="ETH", index=7, address=a, path="watch", created=0))
    if eth_rcv:
        app.store.add_address(AddressRec(asset="ETH", chain="ETH", index=8, address=eth_rcv, path="watch", created=0))
    app.store.cursors[f"ETH:{net}:usdc"] = head - 201
    app.store.cursors[f"ETH:{net}:blocks"] = head - 1
    t0 = time.time(); eng.sync(app.gen)
    check(f"[{net}] engine sync", eng.error == "", f"{len(app.store.txs)} events, {time.time()-t0:.0f}s {eng.error}")
    for a in rcv:
        ev = [t for t in app.store.txs if t.address == a and t.asset == "USDC-ETH"]
        check(f"[{net}] USDC events for {a[:10]}…", ev, f"{[(t.direction, t.amount, t.status) for t in ev][:3]}")
        check(f"[{net}] USDC balance {a[:10]}… = balanceOf", eng.balances[("USDC-ETH", a)] == api.usdc_balance(a))
    if eth_rcv:
        ev = [t for t in app.store.txs if t.address == eth_rcv]
        check(f"[{net}] direct ETH transfer in head block seen", any(t.direction == "in" for t in ev), len(ev))
    if net == "test":
        rec_i = app.store.reserve_index("ETH")
        k = D.derive(seed, "ETH", rec_i, True)
        rec = AddressRec(asset="ETH", chain="ETH", index=rec_i, address=k.address, path=k.path, created=0)
        app.store.add_address(rec)
        eng.balances[("ETH", rec.address)] = 10 ** 17           # pretend: unfunded on chain
        p = eng.create_plan("send", rcv[0], 10 ** 15, asset="ETH", state="draft")
        try:
            h = api.send(p.raw_hex); check("[test] unfunded tx refused", False, h)
        except E.EthRejected as e:
            check("[test] node decoded + recovered our signed tx, refused only for funds",
                  "insufficient funds" in str(e).lower(), str(e)[:120])
        check("[test] unknown hash -> no receipt, no tx", api.receipt(p.txid) is None and api.tx(p.txid) is None)
        g = eng.usdc_gas(rcv[0], rcv[1], 1000)
        check("[test] USDC transfer gas estimate from a real holder", 30_000 < g < 150_000, g)
print("ALL PASS" if ok else "SOME FAILED")
