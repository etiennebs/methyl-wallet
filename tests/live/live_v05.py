"""Live checks for 0.5: GitHub update check + verified installer download, historical EUR prices."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from methyl_wallet import updater, export
from methyl_wallet.net import Http

ok = True
def check(name, cond, info=""):
    global ok
    ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, info, flush=True)

http = Http()
updater.__version__ = "0.0.1"                       # pretend to be old: the newest release must be offered
info = updater.check(http)
check("newest GitHub release found", info and info["setup"] and info["sums"], info and info["version"])
t = time.time()
path = updater.download(http, info, folder=tempfile.mkdtemp())
check("installer downloaded + SHA-256 matches SHA256SUMS.txt", os.path.getsize(path) > 10_000_000,
      f"{os.path.getsize(path) / 1e6:.1f} MB in {time.time() - t:.0f}s")
with open(path, "rb") as f:
    check("it is a Windows executable", f.read(2) == b"MZ")
updater.__version__ = info["version"]
check("same version -> no update offered", updater.check(http) is None)

h = export.PriceHistory(http, os.devnull)
p, why = h.eur("BTC", time.time() - 86400 * 20)
check("CoinGecko daily EUR price 20 days ago", p and 1000 < p < 1_000_000, p or why)
p2, _ = h.eur("USDC-SOL", time.time() - 86400 * 20)
check("USDC daily EUR price ~0.9", p2 and 0.7 < p2 < 1.1, p2)
print("ALL PASS" if ok else "SOME FAILED")
