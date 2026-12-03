"""End-to-end ETH + USDC-ETH round trip against a real local Ethereum node (Hardhat), the wallet
code unchanged: the node runs with Sepolia's chainId, a standard ERC-20 is placed at the pinned
Sepolia USDC address, and the app's own engine, plans, gas tank and restore scan do the rest.

    cd <somewhere> && npm i hardhat@2.22.17 @openzeppelin/contracts@4.9.6
    hardhat.config.js: module.exports = {networks: {hardhat: {chainId: 11155111, hardfork: "cancun"}}}
    npx hardhat node --port 8545 &
    python tests/live/local_eth_roundtrip.py <path to node_modules>
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from eth_utils import keccak  # noqa: E402

from methyl_wallet import net  # noqa: E402

RPC = os.environ.get("LOCAL_ETH_RPC", "http://127.0.0.1:8545")
net.ENDPOINTS["test"]["ETH"] = RPC                     # the only change: Sepolia -> the local node

from methyl_wallet import app as A, derive, ethchain, checklist, gui  # noqa: E402
from methyl_wallet.net import Http, USDC  # noqa: E402

NODE_MODULES = sys.argv[1] if len(sys.argv) > 1 else "node_modules"
FAUCET = "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"   # Hardhat's unlocked dev account #0
TOKEN = USDC["test"]["ETH"]
ETH = 10 ** 18
ok_all = True


def check(name, cond, info=""):
    global ok_all
    ok_all &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, info, flush=True)


http = Http()


def rpc(method, params=None):
    return http.rpc(RPC, method, params or [])


def pad(x):
    return x[2:].lower().rjust(64, "0") if isinstance(x, str) else hex(x)[2:].rjust(64, "0")


def faucet_eth(to, wei):
    return rpc("eth_sendTransaction", [{"from": FAUCET, "to": to, "value": hex(wei)}])


def faucet_usdc(to, units):
    data = "0xa9059cbb" + pad(to) + pad(units)
    return rpc("eth_sendTransaction", [{"from": FAUCET, "to": TOKEN, "data": data, "gas": hex(100_000)}])


def usdc_of(a):
    return int(rpc("eth_call", [{"to": TOKEN, "data": "0x70a08231" + pad(a)}, "latest"]), 16)


def eth_of(a):
    return int(rpc("eth_getBalance", [a, "latest"]), 16)


def cycle(app, n=1):
    eng = app.engines["ETH"]
    new = []
    for _ in range(n):
        new += eng.sync(app.gen)
        eng.autoforward(app.gen)
    return new


# ---------------------------------------------------------------- chain setup
art = json.load(open(os.path.join(NODE_MODULES, "@openzeppelin/contracts/build/contracts/ERC20.json")))
rpc("hardhat_setCode", [TOKEN, art["deployedBytecode"]])            # ERC-20 at the pinned USDC address
slot = "0x" + keccak(bytes.fromhex(pad(FAUCET) + pad(0))).hex()     # _balances[FAUCET] (slot 0)
rpc("hardhat_setStorageAt", [TOKEN, slot, "0x" + pad(10 ** 12)])
check("local node = Sepolia chainId, test USDC in place", int(rpc("eth_chainId"), 16) == 11155111
      and usdc_of(FAUCET) == 10 ** 12)

# ---------------------------------------------------------------- the wallet
data = tempfile.mkdtemp()
A.DATA, A.CONFIG = data, os.path.join(data, "config.json")
app = A.App()
app.win = gui.Window(size=(1280, 720), headless=True)
words = derive.new_mnemonic()
app.unlocked(words)
app.cfg["notify"] = True
other = derive.seed_from_mnemonic(derive.new_mnemonic())
PERSONAL = derive.derive(other, "ETH", 0, True).address              # "your own other wallet"
SHOP = derive.derive(other, "ETH", 7, True).address

A.ReceivePick().create("ETH", "faucet test", "")                       # forwarding OFF for this one
r_eth = app.screen.rec
A.ReceivePick().create("ETH", "auto-forward test", PERSONAL)
r_fwd = app.screen.rec
A.ReceivePick().create("USDC-ETH", "usdc test", PERSONAL)
r_usdc = app.screen.rec
tank = ethchain.ensure_tank(app)
app.store.set_policy("autoforward", True)
eng = app.engines["ETH"]
cycle(app)                                                             # identity + cursors at the head

# 1. receive
h1 = faucet_eth(r_eth.address, ETH)
new = cycle(app)
got = [t for t in new if t.txid == h1]
check("1. incoming ETH detected (direct transfer)", got and got[0].amount == ETH, got and got[0].status)
for _ in range(3):
    rpc("evm_mine")
cycle(app)
t1 = next(t for t in app.store.txs if t.txid == h1)
check("   ... and confirmed once final", t1.status == "confirmed")

# 2. send (the send flow's engine path: draft -> user types SEND -> broadcast)
before = eth_of(SHOP)
p = eng.create_plan("send", SHOP, ETH // 4, asset="ETH", state="draft")
eng.send(p)
for _ in range(3):
    rpc("evm_mine")
cycle(app)
check("2. send 0.25 ETH: broadcast, mined, final", p.state == "confirmed", p.state + " " + p.error)
check("   recipient received exactly 0.25 ETH", eth_of(SHOP) - before == ETH // 4)
check("   sender paid at most the fee budget", eth_of(r_eth.address) >= ETH - ETH // 4 - p.fee)

# 3. auto-forward ETH
before = eth_of(PERSONAL)
faucet_eth(r_fwd.address, ETH // 2)
cycle(app)
fw = [x for x in app.store.plans if x.kind == "forward" and x.source == r_fwd.address]
check("3. auto-forward created as soon as the payment is final", len(fw) == 1, fw and fw[0].state)
for _ in range(3):
    rpc("evm_mine")
cycle(app)
check("   forward confirmed", fw and fw[0].state == "confirmed", fw and fw[0].error)
moved = eth_of(PERSONAL) - before
check("   personal wallet received the payment minus the fee", 0 < ETH // 2 - moved <= fw[0].fee, moved)
check("   address shows as forwarded", r_fwd.status == "forwarded", r_fwd.status)

# 4. USDC via the gas tank
faucet_eth(tank.address, ETH // 100)                                    # fund the tank (0.01 ETH)
faucet_usdc(r_usdc.address, 25_000_000)                                 # 25 USDC
new = cycle(app)
check("4. incoming USDC detected (Transfer log)", any(t.asset == "USDC-ETH" and t.amount == 25_000_000
                                                      for t in new))
for _ in range(3):
    rpc("evm_mine")
cycle(app)
tops = [x for x in app.store.plans if x.kind == "topup"]
check("   gas tank top-up sent first (address had no ETH)", len(tops) == 1, tops and tops[0].state)
for _ in range(4):
    rpc("evm_mine")
    cycle(app)
uf = [x for x in app.store.plans if x.kind == "forward" and x.asset == "USDC-ETH"]
for _ in range(4):
    rpc("evm_mine")
    cycle(app)
check("   then the USDC forward, confirmed", uf and uf[0].state == "confirmed", uf and (uf[0].state, uf[0].error))
check("   personal wallet received 25 USDC", usdc_of(PERSONAL) == 25_000_000, usdc_of(PERSONAL))
check("   receive address is empty", usdc_of(r_usdc.address) == 0)

# 5. ETH arriving through a contract (no direct tx): the balance change is reported
rpc("hardhat_setBalance", [r_eth.address, hex(eth_of(r_eth.address) + ETH // 10)])
rpc("evm_mine")
new = cycle(app)
check("5. contract-sent ETH detected from the balance change",
      any(t.txid.startswith("balance:") and t.amount == ETH // 10 for t in new))

# 6. checklist (ETH rows) from the real records
items = {k: d for k, _, d, _ in checklist.items(app.store)}
check("6. checklist: receive / send ETH and both forward items ticked",
      items["recv:ETH"] and items["send:ETH"] and items["fwd"] and items["fwd:usdc"], items)

# 7. restore from the 24 words into an empty data folder
app.store.close()
data2 = tempfile.mkdtemp()
A.DATA, A.CONFIG = data2, os.path.join(data2, "config.json")
app2 = A.App()
app2.win = gui.Window(size=(1280, 720), headless=True)
app2.unlocked(words, restored=True)
scan = A.RestoreScan()
t0 = time.time()
scan._run()
found = sorted((a.chain, a.index) for a in app2.store.addresses if a.chain == "ETH")
check("7. restore scan finds the used ETH addresses again", {("ETH", 1), ("ETH", 2), ("ETH", 3)} <= set(found),
      f"{found} in {time.time() - t0:.0f}s")
check("   new addresses continue after the highest used index", app2.store.next_index["ETH"] >= 4,
      app2.store.next_index["ETH"])
k = derive.derive(derive.seed_from_mnemonic(words), "ETH", 1, True)
check("   same seed -> same addresses", k.address == r_eth.address)
app2.store.close()
print("ALL PASS" if ok_all else "SOME FAILED")
