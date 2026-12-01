"""Destination-address validation per chain and network.

validate() returns (ok, normalized_address, message). When ok is True but the
message starts with "WARN:", the UI must show it and get an explicit second
confirmation before using the address.

Used for every send and every saved forward target.
"""
from embit import bech32
from eth_utils import is_checksum_address, is_hex, to_checksum_address
from solders.pubkey import Pubkey

HRP = {("BTC", "main"): "bc", ("BTC", "test"): "tb",
       ("LTC", "main"): "ltc", ("LTC", "test"): "tltc"}
SYSTEM_PROGRAM = "11111111111111111111111111111111"


def validate(chain: str, address: str, network: str, http=None):
    a = address.strip()
    if not a:
        return False, a, "empty address"
    if chain in ("BTC", "LTC"):
        return _utxo(chain, a, network)
    if chain == "ETH":
        return _eth(a)
    if chain == "SOL":
        return _sol(a, network, http)
    return False, a, f"unknown chain {chain}"


def _utxo(chain, a, network):
    hrp = HRP[(chain, network)]
    if a != a.lower() and a != a.upper():
        return False, a, "mixed-case bech32 address is invalid"
    low = a.lower()
    # embit.bech32.decode enforces BIP350: v0 must use bech32, v1+ must use bech32m
    ver, prog = bech32.decode(hrp, low)
    if ver is None:
        other = HRP[(chain, "main" if network == "test" else "test")]
        if low.startswith(other + "1"):
            return False, a, f"that is a {'mainnet' if network == 'test' else 'testnet'} address"
        if a[:1] in "13mn2LM":
            return False, a, "legacy (non-segwit) addresses are not supported - use a bech32 address"
        return False, a, f"not a valid {chain} address (must start with {hrp}1)"
    if ver == 0 and len(prog) not in (20, 32):
        return False, a, "invalid segwit v0 program length"
    if ver == 1 and len(prog) != 32:
        return False, a, "invalid Taproot address (v1 program must be 32 bytes) - funds would be anyone-spendable"
    if ver > 1:
        return False, a, f"segwit v{ver} is not spendable/standard yet - refusing"
    kind = {(0, 20): "P2WPKH", (0, 32): "P2WSH", (1, 32): "Taproot"}.get((ver, len(prog)), f"v{ver}")
    return True, low, kind


def _eth(a):
    if not a.startswith(("0x", "0X")):
        return False, a, "Ethereum addresses start with 0x"
    body = a[2:]
    if len(body) != 40 or not is_hex("0x" + body):
        return False, a, "not a valid Ethereum address (needs 0x + 40 hex characters)"
    full = "0x" + body
    if body != body.lower() and body != body.upper():
        if not is_checksum_address(full):
            return False, a, "checksum mismatch - this address has a typo"
        return True, full, "checksum ok"
    return True, to_checksum_address(full), "WARN: address has no checksum (all one case) - a typo would not be caught"


def _sol(a, network, http):
    try:
        pk = Pubkey.from_string(a)
    except Exception:
        return False, a, "not a valid Solana address"
    if str(pk) != a:
        return False, a, "not a valid Solana address"
    if not pk.is_on_curve():
        return False, a, "program-derived address (e.g. a token account) - not a wallet"
    if http is not None:
        from .net import ENDPOINTS
        try:
            info = http.rpc(ENDPOINTS[network]["SOL"], "getAccountInfo",
                            [a, {"encoding": "base64", "commitment": "confirmed"}])["value"]
        except Exception as e:
            return True, a, f"WARN: could not check the account on-chain ({str(e)[:40]}) - Solana has no checksum, verify it carefully"
        if info is not None and info["owner"] != SYSTEM_PROGRAM:
            return False, a, "this is a token/program account on-chain, not a wallet address"
        if info is not None and info.get("executable"):
            return False, a, "this is a program, not a wallet"
    return True, a, "WARN: Solana addresses have no checksum - compare first and last 6 characters: " \
                    f"{a[:6]}…{a[-6:]}"
