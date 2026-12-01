"""CSV export of every transaction, with the EUR value at the time (for taxes).

EUR value per row, best source first:
  1. the price the wallet recorded when it saw the transaction, if that was within an hour
     of the transaction itself ("price at receipt")
  2. CoinGecko's daily EUR price for the transaction's UTC date ("daily rate"), cached in
     price_history.json next to the wallet data, so repeated exports are fast and offline
  3. empty, with the reason in eur_source
Testnet coins have no value: their rows use mainnet prices and say so.
"""
import csv
import json
import os
import time
from datetime import datetime, timezone

from .derive import chain_of
from .chainmon import explorer_tx
from .prices import IDS
from .store import DECIMALS, from_units

HISTORY_URL = "https://api.coingecko.com/api/v3/coins/{id}/history"
COLUMNS = ["date_utc", "network", "asset", "direction", "amount", "fee", "fee_asset", "eur_value", "eur_price",
           "eur_source", "address", "address_label", "counterparty", "counterparty_name", "txid", "block", "status",
           "explorer"]


def documents_dir():
    for d in (os.path.join(os.path.expanduser("~"), "Documents"), os.path.expanduser("~")):
        if os.path.isdir(d):
            return d
    return os.getcwd()


def _fmt(asset, units):
    if units is None:
        return ""
    return f"{units / 10 ** DECIMALS[asset]:.{DECIMALS[asset]}f}"


def _captured_at(src):
    """'CoinGecko 2026-12-01 16:20' -> epoch seconds (local time), else None."""
    try:
        return time.mktime(time.strptime(src.split("CoinGecko ", 1)[1].strip(), "%Y-%m-%d %H:%M"))
    except (IndexError, ValueError):
        return None


class PriceHistory:
    def __init__(self, http, path):
        self.http, self.path = http, path
        try:
            with open(path, encoding="utf-8") as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            self.cache = {}

    def save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cache, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def eur(self, asset, ts):
        """Daily EUR price for the UTC date of ts, or (None, reason)."""
        cid = IDS.get(asset)
        day = datetime.fromtimestamp(ts, timezone.utc).strftime("%d-%m-%Y")
        key = f"{cid}:{day}"
        if key in self.cache:
            return self.cache[key], None
        if self.http is None:
            return None, "offline"
        try:
            doc = self.http.get(HISTORY_URL.format(id=cid), params={"date": day, "localization": "false"}).json()
            p = doc["market_data"]["current_price"]["eur"]
        except Exception as e:
            return None, f"no daily price ({str(e)[:40]})"
        self.cache[key] = p
        return p, None


def rows(store, network, http=None, history_path=None, progress=None):
    hist = PriceHistory(http, history_path or os.devnull)
    out = []
    txs = sorted(store.txs, key=lambda t: t.time or 0)
    for i, t in enumerate(txs):
        if progress:
            progress(i + 1, len(txs))
        rec = store.find_address(t.address, t.asset)
        amount = from_units(t.asset, t.amount)
        eur_value = eur_price = None
        src = ""
        cap = _captured_at(t.fiat_source or "")
        if t.fiat_eur is not None and cap is not None and t.time and abs(cap - t.time) <= 3600:
            eur_value, src = t.fiat_eur, "price at receipt (" + t.fiat_source + ")"
            eur_price = eur_value / amount if amount else None
        elif t.time:
            p, why = hist.eur(t.asset, t.time)
            if p is not None:
                eur_price, eur_value = p, p * amount
                src = "CoinGecko daily rate " + datetime.fromtimestamp(t.time, timezone.utc).strftime("%Y-%m-%d")
            else:
                src = why or ""
        if network == "test" and src:
            src += " - testnet coins have no value, mainnet price shown"
        cps = list(t.counterparty or [])
        names = [store.contact_name(c) or "" for c in cps]
        out.append({
            "date_utc": datetime.fromtimestamp(t.time, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if t.time else "",
            "network": "testnet" if network == "test" else "mainnet",
            "asset": t.asset, "direction": t.direction, "amount": _fmt(t.asset, t.amount),
            "fee": _fmt(t.fee_asset or t.asset, t.fee) if t.fee is not None else "",
            "fee_asset": t.fee_asset or t.asset,
            "eur_value": f"{eur_value:.2f}" if eur_value is not None else "",
            "eur_price": f"{eur_price:.6f}" if eur_price is not None else "",
            "eur_source": src,
            "address": t.address, "address_label": rec.label if rec else "",
            "counterparty": " ".join(cps), "counterparty_name": " ".join(n for n in names if n),
            "txid": t.txid, "block": t.block if t.block is not None else "", "status": t.status,
            "explorer": explorer_tx(network, chain_of(t.asset), t.txid),
        })
    hist.save()
    return out


def write_csv(path, data):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:      # BOM: Excel reads UTF-8 correctly
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(data)
    return path


def export(store, network, http, data_dir, out_dir=None, progress=None):
    data = rows(store, network, http, os.path.join(data_dir, "price_history.json"), progress)
    name = f"methyl-wallet-{'testnet' if network == 'test' else 'mainnet'}-transactions-" \
           f"{time.strftime('%Y%m%d-%H%M')}.csv"
    return write_csv(os.path.join(out_dir or documents_dir(), name), data), len(data)
