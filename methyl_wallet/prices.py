"""EUR / USD market prices from CoinGecko (free endpoint).

refresh() is network I/O and is only called from the background worker.
value() is cache-only, so drawing the UI never waits on the network.
Values are labelled as estimates (source + time), never as the historical
value of a deposit.
"""
import time

from .store import from_units

IDS = {"BTC": "bitcoin", "LTC": "litecoin", "ETH": "ethereum", "SOL": "solana",
       "USDC-ETH": "usd-coin", "USDC-SOL": "usd-coin"}
URL = "https://api.coingecko.com/api/v3/simple/price"
TTL = 60
SOURCE = "CoinGecko"


class Prices:
    def __init__(self, http):
        self.http = http
        self.cache = {}
        self.stamp = 0.0
        self.error = None

    def refresh(self, force=False):
        if not force and time.time() - self.stamp < TTL and self.cache:
            return
        try:
            ids = ",".join(sorted(set(IDS.values())))
            doc = self.http.get(URL, params={"ids": ids, "vs_currencies": "eur,usd"}).json()
            self.cache = {a: doc[cid] for a, cid in IDS.items() if cid in doc}
            self.stamp = time.time()
            self.error = None
        except Exception as e:          # prices are nice-to-have, never fatal
            self.error = str(e)[:80]

    @property
    def stale(self):
        return not self.cache or time.time() - self.stamp > 10 * TTL

    def value(self, asset, units, fiat="eur"):
        """Fiat estimate for integer base units, from cache only. None if unknown."""
        if units is None:
            return None
        p = self.cache.get(asset, {}).get(fiat)
        return None if p is None else from_units(asset, units) * p
