"""Restore scan (Codex R3/#6): after restoring from words, find every address this
seed used before, so they are listed again and their indices are never re-issued.

Per chain, indices are scanned from 1 upward until GAP_LIMIT consecutive
addresses show no history at all. History = any tx (BTC/LTC), nonce or balance
(ETH, incl. USDC balance), any signature or USDC token account (SOL).
Limitation: an ETH address that only ever RECEIVED tokens and was emptied by
someone else cannot be seen without an indexer; the scan says so.
"""
import time

from . import balances
from .derive import CHAINS, FIRST_RECEIVE_INDEX, derive
from .store import GAP_LIMIT, AddressRec

TOKENS_ON = {"ETH": "USDC-ETH", "SOL": "USDC-SOL"}


def scan(app_seed, network, http, progress=lambda msg: None, gap=GAP_LIMIT, max_index=5000):
    """Returns (found_records, next_index, errors). next_index keys: 'BTC', ... for receive
    addresses and 'BTC/change', 'LTC/change' for the change branch (Codex P2 #5)."""
    found, next_index, errors = [], {}, []
    testnet = network == "test"
    branches = [(c, 0) for c in CHAINS] + [("BTC", 1), ("LTC", 1)]
    for chain, branch in branches:
        start = FIRST_RECEIVE_INDEX if branch == 0 else 0
        empty_run, i, top, unknown_run = 0, start, start - 1, 0
        while empty_run < gap and i < max_index:
            if unknown_run >= 5:
                errors.append(f"{chain}: network unavailable - scan stopped at #{i}, run Settings > Rescan later")
                break
            k = derive(app_seed, chain, i, testnet, branch)
            progress(f"scanning {chain}{' change' if branch else ''} #{i}  {k.address[:14]}…  (found {len(found)})")
            used = unknown = False
            assets = [chain] + ([TOKENS_ON[chain]] if chain in TOKENS_ON and branch == 0 else [])
            for asset in assets:
                hist = None
                for attempt in range(3):
                    try:
                        bal, rec, hist = balances.balance(http, network, asset, k.address)
                        break
                    except Exception as e:
                        if attempt == 2:
                            errors.append(f"{asset} #{i}: {e}")
                            unknown = True
                        time.sleep(1 + attempt)
                if hist:
                    used = True
                    found.append(AddressRec(asset=asset, chain=chain, index=i, address=k.address, path=k.path,
                                            created=time.time(), label="change" if branch else "restored",
                                            status="paid" if bal else "empty", received=rec or 0,
                                            branch=branch, forward_to="" if branch else None))
            unknown_run = unknown_run + 1 if unknown else 0
            if used or unknown:
                # an index we could not check counts as possibly used: never re-issued
                top, empty_run = i, 0
            else:
                empty_run += 1
            i += 1
        if empty_run < gap and i >= max_index:
            errors.append(f"{chain}: scan stopped at the #{max_index} safety limit - rescan with a higher limit")
            top = max(top, i - 1)
        next_index[chain if branch == 0 else f"{chain}/change"] = top + 1
    return found, next_index, errors
