"""Testnet checklist: the proof that has to exist before mainnet unlocks (DESIGN.md §9, R23).

Everything is computed from what the testnet wallet actually recorded - confirmed incoming
payments, confirmed sends and forwards - except the restore proof, which the restore scan
records when it finds addresses the seed used before.
"""
from .derive import chain_of

CHAINS = ("BTC", "LTC", "ETH", "SOL")
NAMES = {"BTC": "Bitcoin", "LTC": "Litecoin", "ETH": "Ethereum", "SOL": "Solana"}
FAUCETS = {
    "BTC": "testnet4 faucet: mempool.space/testnet4/faucet",
    "LTC": "a Litecoin testnet faucet (search 'litecoin testnet faucet')",
    "ETH": "Sepolia faucet: cloud.google.com/application/web3/faucet/ethereum/sepolia",
    "SOL": "devnet faucet: faucet.solana.com",
    "USDC": "test USDC (Sepolia + Solana devnet): faucet.circle.com",
}


def items(store):
    """[(key, label, done, hint)] in the order they are best done."""
    txs, plans = store.txs, store.plans
    out = []
    for c in CHAINS:
        got = any(t.direction == "in" and t.status == "confirmed" and chain_of(t.asset) == c for t in txs)
        out.append((f"recv:{c}", f"receive {NAMES[c]}", got, FAUCETS[c]))
    for c in CHAINS:
        sent = any(p.chain == c and p.kind == "send" and p.state == "confirmed" for p in plans)
        out.append((f"send:{c}", f"send {NAMES[c]} (S on the dashboard)", sent,
                    "send a little back to the faucet or to your own other wallet"))
    fwd = any(p.kind == "forward" and p.state == "confirmed" for p in plans)
    out.append(("fwd", "auto-forward a payment end to end", fwd,
                "set a default forward target, switch auto-forward on, receive to a fresh address"))
    usdc = any(p.kind == "forward" and p.state == "confirmed" and p.asset in ("USDC-ETH", "USDC-SOL")
               for p in plans)
    out.append(("fwd:usdc", "auto-forward USDC through a gas tank", usdc,
                FAUCETS["USDC"] + "  - fund the gas tank first (Settings > Gas tanks)"))
    restored = bool(store.milestones.get("restore"))
    out.append(("restore", "restore from your paper words finds your old addresses", restored,
                "write down your words, close the app, rename %APPDATA%\\Methyl Wallet\\data\\test, start, 'Restore'"))
    return out


def complete(store):
    return all(done for _, _, done, _ in items(store))


def progress(store):
    it = items(store)
    return sum(1 for x in it if x[2]), len(it)
