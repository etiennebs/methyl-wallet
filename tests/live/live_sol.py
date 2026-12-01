"""Live Solana backtest without funds: devnet + mainnet (read-only)."""
import os, sys, tempfile, time, base64
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from methyl_wallet import solchain as S, derive as D
from methyl_wallet.net import Http, USDC
from methyl_wallet.prices import Prices
from methyl_wallet.store import Store, AddressRec, seal_key
from solders.keypair import Keypair

ok = True
def check(name, cond, info=""):
    global ok
    ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, info)

seed = D.seed_from_mnemonic(D.new_mnemonic())
for net in ("test", "main"):
    class App: pass
    app = App()
    app.store = Store(os.path.join(tempfile.mkdtemp(), "w.json"), net); app.store.attach_key(seal_key(seed, net))
    app.seed, app.network, app.gen = seed, net, 1
    app.foreign, app.bal_cache, app.bal_err = set(), {}, {}
    app.integrity_ok = True; app.http = Http(); app.prices = Prices(app.http)
    eng = S.SolEngine(app); api = eng.api; mint = USDC[net]["SOL"]
    api.verify_identity(); check(f"[{net}] cluster genesis", True)
    bh, lv = api.latest_blockhash(); hgt = api.block_height()
    check(f"[{net}] blockhash valid window", 100 < lv - hgt <= 160, lv - hgt)
    check(f"[{net}] rent minimums", 0 < api.rent_min(0) < api.rent_min(165), (api.rent_min(0), api.rent_min(165)))
    # find real USDC holders from recent mint activity
    sigs = api.signatures(mint, limit=40)
    owners = []
    for s in sigs:
        if s.get("err"): continue
        tx = api.tx(s["signature"])
        if not tx: continue
        for b in (tx["meta"].get("postTokenBalances") or []):
            if b.get("mint") == mint and b.get("owner") and b["owner"] not in owners:
                owners.append(b["owner"])
        if len(owners) >= 3: break
    check(f"[{net}] found real USDC holders", owners, len(owners))
    for o in owners[:2]:
        for asset in ("SOL", "USDC-SOL"):
            rec = AddressRec(asset=asset, chain="SOL", index=7, address=o, path="watch", created=0)
            app.store.add_address(rec)
    t0 = time.time(); eng.sync(app.gen)
    check(f"[{net}] engine sync of real addresses", eng.error == "", f"{len(app.store.txs)} events in {time.time()-t0:.0f}s {eng.error}")
    for o in owners[:2]:
        eng.sync(app.gen)                                   # busy addresses: compare right after a sync
        rb = api.token_balance(o, mint)
        check(f"[{net}] USDC balance {o[:8]}… matches RPC", eng.balances.get(("USDC-SOL", o)) == rb, rb)
        ev = [t for t in app.store.txs if t.address == o]
        ins = sum(1 for t in ev if t.direction == "in"); outs = len(ev) - ins
        check(f"[{net}] parsed events {o[:8]}…", True, f"{ins} in / {outs} out, assets {sorted({t.asset for t in ev})}")
    # cross-check a parsed event against the raw tx: delta of owner's token balance
    sample = next((t for t in app.store.txs if t.asset == "USDC-SOL"), None)
    if sample:
        raw = api.tx(sample.txid)["meta"]
        tok = lambda lst: sum(int(b["uiTokenAmount"]["amount"]) for b in lst or [] if b.get("mint") == mint and b.get("owner") == sample.address)
        d = tok(raw["postTokenBalances"]) - tok(raw["preTokenBalances"])
        check(f"[{net}] event amount equals on-chain delta", (d > 0) == (sample.direction == "in") and abs(d) == sample.amount, f"{d} vs {sample.direction} {sample.amount}")
    if net == "test":
        # signed transfers from an unfunded key: the node must decode + verify, then refuse for funds
        bh, lv = api.latest_blockhash()
        kp = Keypair(); src = str(kp.pubkey()); dst = owners[0]
        msg = S.message([S.ix_sol(src, dst, 1_000_000)], src, bh)
        fee = api.fee_for(msg); check("[test] getFeeForMessage on our message", fee == 5000, fee)
        raw, sig = S.sign(msg, [kp], bh)
        try:
            api.send(raw); check("[test] unfunded SOL transfer refused", False)
        except S.SolRejected as e:
            check("[test] node decoded our SOL tx, refused only for funds", "debit" in str(e) or "AccountNotFound" in str(e) or "InvalidAccountForFee" in str(e) or "pay transaction fees" in str(e) or "insufficient" in str(e).lower(), str(e)[:110])
        ixs = [S.ix_create_ata_idempotent(src, dst, mint), S.ix_transfer_checked(src, dst, mint, 1000)]
        msg2 = S.message(ixs, src, bh); raw2, _ = S.sign(msg2, [kp], bh)
        r = app.http.rpc(api.url, "simulateTransaction", [raw2, {"encoding": "base64", "sigVerify": True, "commitment": "confirmed"}])["value"]
        check("[test] USDC CreateIdempotent+TransferChecked decodes + sigs verify (sim)", r["err"] is not None and "SignatureFailure" not in str(r["err"]), f"{r['err']} {(r.get('logs') or [''])[-1:] }")
        check("[test] unknown signature -> status None", api.status(sig) is None)
print("ALL PASS" if ok else "SOME FAILED")
