"""Read-only balance lookups for every asset (public endpoints, no keys).

All amounts are INTEGER base units (sats, litoshi, wei, lamports, USDC 1e-6).
"""
from .derive import chain_of
from .net import ENDPOINTS, USDC
from .store import DECIMALS, from_units


def balance(http, network, asset, address):
    """Returns (balance_units incl. mempool, total_received_units or None, has_history or None)."""
    chain = chain_of(asset)
    url = ENDPOINTS[network][chain]
    if chain in ("BTC", "LTC"):
        d = http.get(f"{url}/address/{address}").json()
        cs, ms = d["chain_stats"], d["mempool_stats"]
        bal = cs["funded_txo_sum"] - cs["spent_txo_sum"] + ms["funded_txo_sum"] - ms["spent_txo_sum"]
        rec = cs["funded_txo_sum"] + ms["funded_txo_sum"]
        return bal, rec, (cs["tx_count"] + ms["tx_count"]) > 0
    if asset == "ETH":
        bal = int(http.rpc(url, "eth_getBalance", [address, "latest"]), 16)
        nonce = int(http.rpc(url, "eth_getTransactionCount", [address, "latest"]), 16)
        return bal, None, (bal > 0 or nonce > 0)
    if asset == "USDC-ETH":
        data = "0x70a08231" + address[2:].lower().rjust(64, "0")
        bal = int(http.rpc(url, "eth_call", [{"to": USDC[network]["ETH"], "data": data}, "latest"]), 16)
        return bal, None, bal > 0
    if asset == "SOL":
        bal = http.rpc(url, "getBalance", [address, {"commitment": "confirmed"}])["value"]
        sigs = http.rpc(url, "getSignaturesForAddress", [address, {"limit": 1}])
        return bal, None, bool(sigs)
    if asset == "USDC-SOL":
        res = http.rpc(url, "getTokenAccountsByOwner",
                       [address, {"mint": USDC[network]["SOL"]}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        total = sum(int(acc["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for acc in res["value"])
        return total, None, bool(res["value"])
    raise ValueError(asset)


def fmt_amount(asset, units):
    if units is None:
        return "-"
    d = {"BTC": 8, "LTC": 8, "ETH": 6, "SOL": 6}.get(asset, 2)
    return f"{from_units(asset, units):,.{d}f}"


__all__ = ["balance", "fmt_amount", "DECIMALS"]
