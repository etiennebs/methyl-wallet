"""Whole app, headless, live testnets: create wallet, one receive address per asset, gas tanks,
autoforward on, run the real refresher for two cycles, render every main screen."""
import os, sys, tempfile, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
OUT = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp()
from methyl_wallet import app as A, derive, gui, ethchain, solchain
A.DATA = tempfile.mkdtemp(); A.CONFIG = os.path.join(A.DATA, "config.json")
app = A.App()
app.win = gui.Window(size=(1280, 720), headless=True)
words = derive.new_mnemonic()
app.unlocked(words)
other = derive.seed_from_mnemonic(derive.new_mnemonic())
for asset in derive.ASSETS:
    chain = derive.chain_of(asset)
    tgt = derive.derive(other, chain, 0, True).address
    app.store.set_policy("default_forward", {**app.store.settings["default_forward"], asset: tgt})
    A.ReceivePick().create(asset, f"test {asset}", None)
solchain.ensure_tank(app); ethchain.ensure_tank(app)
app.store.set_policy("autoforward", True)
th = threading.Thread(target=app._refresher, daemon=True); th.start()
for cycle in range(2):
    t0 = time.time(); last = app.last_refresh
    while app.last_refresh == last and time.time() - t0 < 240:
        time.sleep(1)
    print(f"cycle {cycle+1}: {app.refresh_status}  ({time.time()-t0:.0f}s)")
    for c, e in app.engines.items():
        print(f"   {c:4} identity={e.identity_ok} fresh={e.fresh()} error={e.error!r}")
    app.refresh_now()
bad = {k: v for k, v in app.bal_err.items()}
print("balance errors:", bad)
print("prices:", bool(app.prices.stamp), "status line:", app.status_text())
for name, scr in (("dashboard", A.Dashboard()), ("addresses", A.AddressList()), ("settings", A.Settings())):
    app.goto(scr); app.redraw(); app.win.screenshot(f"{OUT}/{name}.png")
app.running = False
print("OK" if not bad and all(e.identity_ok and not e.error for e in app.engines.values()) else "PROBLEMS")
