"""HTTP access (optional SOCKS5/Tor proxy) and network endpoints."""
import random
import time
from email.utils import parsedate_to_datetime

import requests

USER_AGENT = "methyl-wallet/0.1"

ENDPOINTS = {
    "main": {
        "BTC": "https://mempool.space/api",
        "LTC": "https://litecoinspace.org/api",
        "ETH": "https://ethereum-rpc.publicnode.com",
        "SOL": "https://api.mainnet-beta.solana.com",
    },
    "test": {
        "BTC": "https://mempool.space/testnet4/api",
        "LTC": "https://litecoinspace.org/testnet/api",
        "ETH": "https://ethereum-sepolia-rpc.publicnode.com",
        "SOL": "https://api.devnet.solana.com",
    },
}

EXPLORERS = {
    "main": {
        "BTC": "https://mempool.space/tx/{}",
        "LTC": "https://litecoinspace.org/tx/{}",
        "ETH": "https://etherscan.io/tx/{}",
        "SOL": "https://explorer.solana.com/tx/{}",
    },
    "test": {
        "BTC": "https://mempool.space/testnet4/tx/{}",
        "LTC": "https://litecoinspace.org/testnet/tx/{}",
        "ETH": "https://sepolia.etherscan.io/tx/{}",
        "SOL": "https://explorer.solana.com/tx/{}?cluster=devnet",
    },
}

# USDC contract / mint addresses (Circle official)
USDC = {
    "main": {"ETH": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
             "SOL": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"},
    "test": {"ETH": "0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238",
             "SOL": "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"},
}


class NetError(Exception):
    pass


def _retry_after(value):
    """Seconds from a Retry-After header (delta-seconds or HTTP-date), or None."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


class Http:
    def __init__(self, proxy=None, timeout=15):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT
        if proxy:
            # explicit proxy wins: ignore HTTP(S)_PROXY env vars so nothing bypasses Tor
            self.s.trust_env = False
            self.s.proxies = {"http": proxy, "https": proxy}
        self.timeout = timeout

    def get(self, url, **kw):
        return self._req("GET", url, **kw)

    def post(self, url, **kw):
        return self._req("POST", url, **kw)

    def _req(self, method, url, retries=3, **kw):
        last = None
        for attempt in range(retries):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
                if r.status_code == 429 or r.status_code >= 500:
                    last = NetError(f"{r.status_code} from {url.split('?')[0]}")
                    wait = _retry_after(r.headers.get("Retry-After"))
                    if wait is None:
                        wait = 1.5 * 2 ** attempt
                    if wait > 60:                              # provider wants a long pause: defer
                        raise NetError(f"rate limited by {url.split('/')[2]} for {int(wait)} s")
                    time.sleep(wait + random.random())
                    continue
                r.raise_for_status()
                return r
            except requests.RequestException as e:
                last = NetError(str(e)[:120])
                time.sleep(2 ** attempt * 0.5 + random.random() * 0.5)
        raise last

    def rpc(self, url, method, params=None):
        r = self.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []})
        doc = r.json()
        if "error" in doc:
            raise NetError(f"{method}: {doc['error']}")
        return doc["result"]
