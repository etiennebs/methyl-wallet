"""Bitcoin / Litecoin: Esplora chain client, coin selection, transaction building + signing.

Signing uses embit (BIP143 segwit-v0 sighash, P2WPKH). Every signature is
verified locally before a transaction is returned, and the tests verify the
whole script with an independent implementation (python-bitcointx).

Policy numbers (from Bitcoin Core / Litecoin Core policy.h):
  min relay fee   BTC 1 sat/vB      LTC 1 litoshi/vB
  dust relay fee  BTC 3 sat/vB      LTC 30 litoshi/vB   (Litecoin is 10x!)
"""
import math
import secrets
import time

from embit import bech32, ec
from embit.transaction import SIGHASH, Transaction, TransactionInput, TransactionOutput, Witness
from embit.script import Script, p2pkh

from .net import ENDPOINTS, NetError

GENESIS = {
    ("BTC", "main"): "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f",
    ("BTC", "test"): "00000000da84f2bafbbc53dee25a72ae507ff4914b867c565be350b0da8bf043",   # testnet4
    ("LTC", "main"): "12a765e31ffd4059bada1e25190f6e98c99d9714d334efa41a195a7e7e04bfe2",
    ("LTC", "test"): "4966625a4b2851d9fdee139e56211a0d88575f59ed816ff5e6a63deb4e3e29a0",
}
HRP = {("BTC", "main"): "bc", ("BTC", "test"): "tb", ("LTC", "main"): "ltc", ("LTC", "test"): "tltc"}
DUST_RATE = {"BTC": 3, "LTC": 30}            # base units per vB used for the dust threshold
MIN_FEERATE = {"BTC": 1.0, "LTC": 1.0}
MAX_FEERATE = {"BTC": 500.0, "LTC": 500.0}   # sanity ceiling against a broken fee API
INPUT_VB = 68                                # P2WPKH input incl. worst-case 72-byte signature
OVERHEAD_VB = 11                             # version, counts, locktime, segwit marker/flag
RBF_SEQUENCE = 0xFFFFFFFD


class TxError(Exception):
    pass


class BroadcastRejected(TxError):
    """The node definitively refused the transaction (HTTP 400). Safe to treat as failed."""


# ----------------------------------------------------------------- scripts
def script_for(chain, network, address) -> bytes:
    """scriptPubKey for a bech32/bech32m address of this chain+network (checksum enforced)."""
    ver, prog = bech32.decode(HRP[(chain, network)], address.lower())
    if ver is None:
        raise TxError(f"invalid {chain} {network} address: {address}")
    if ver == 0 and len(prog) not in (20, 32):
        raise TxError("invalid segwit v0 program")
    if ver == 1 and len(prog) != 32:
        raise TxError("invalid Taproot program length")
    if ver > 1:
        raise TxError(f"segwit v{ver} outputs are not supported")
    return bytes([0x00 if ver == 0 else 0x50 + ver, len(prog)]) + bytes(prog)


def output_vb(script: bytes) -> int:
    return 8 + 1 + len(script)


def dust_threshold(chain, script: bytes) -> int:
    """Bitcoin Core GetDustThreshold for witness outputs: (size + 67) * dust_rate."""
    return (output_vb(script) + 67) * DUST_RATE[chain]


def estimate_vsize(n_inputs, out_scripts) -> int:
    return OVERHEAD_VB + n_inputs * INPUT_VB + sum(output_vb(s) for s in out_scripts)


# ----------------------------------------------------------------- coin selection
def select(utxos, chain, feerate, dest_script, amount=None, change_script=None):
    """Pick inputs. amount=None means MAX (all given utxos, no change).

    utxos: list of dicts with 'value' (base units). Largest-first.
    Returns dict(inputs, send, change, fee, vsize). Raises TxError if impossible.
    """
    if not utxos:
        raise TxError("no spendable coins")
    feerate = min(max(feerate, MIN_FEERATE[chain]), MAX_FEERATE[chain])
    pool = sorted(utxos, key=lambda u: -u["value"])
    if amount is None:
        vsize = estimate_vsize(len(pool), [dest_script])
        fee = math.ceil(vsize * feerate)
        send = sum(u["value"] for u in pool) - fee
        if send < dust_threshold(chain, dest_script):
            raise TxError("balance too small to cover the fee (would create dust)")
        return {"inputs": pool, "send": send, "change": 0, "fee": fee, "vsize": vsize}
    if amount < dust_threshold(chain, dest_script):
        raise TxError(f"amount below the dust limit ({dust_threshold(chain, dest_script)} base units)")
    chosen, total = [], 0
    for u in pool:
        chosen.append(u)
        total += u["value"]
        vs_change = estimate_vsize(len(chosen), [dest_script, change_script])
        fee_change = math.ceil(vs_change * feerate)
        change = total - amount - fee_change
        if change >= dust_threshold(chain, change_script):
            return {"inputs": chosen, "send": amount, "change": change, "fee": fee_change, "vsize": vs_change}
        vs_none = estimate_vsize(len(chosen), [dest_script])
        fee_none = math.ceil(vs_none * feerate)
        if total - amount >= fee_none:
            # leftover too small for a change output: it goes to the fee (shown to the user)
            return {"inputs": chosen, "send": amount, "change": 0, "fee": total - amount, "vsize": vs_none}
    raise TxError("insufficient funds for amount + fee")


# ----------------------------------------------------------------- build + sign
def build_and_sign(chain, network, inputs, outputs, keys, locktime=0):
    """inputs: [{txid, vout, value, address}], outputs: [(address, value)],
    keys: {address: 32-byte private key}. Returns (raw_hex, txid, vsize)."""
    vin = [TransactionInput(bytes.fromhex(i["txid"]), i["vout"], sequence=RBF_SEQUENCE) for i in inputs]
    vout = [TransactionOutput(v, Script(script_for(chain, network, a))) for a, v in outputs]
    tx = Transaction(version=2, vin=vin, vout=vout, locktime=locktime)
    for n, inp in enumerate(inputs):
        priv = ec.PrivateKey(keys[inp["address"]])
        pub = priv.get_public_key()
        own = script_for(chain, network, inp["address"])
        if own != bytes([0, 20]) + _hash160(pub.sec()):
            raise TxError(f"key does not match input address {inp['address']}")
        h = tx.sighash_segwit(n, p2pkh(pub), inp["value"], SIGHASH.ALL)
        sig = priv.sign(h)
        if not pub.verify(sig, h):                     # paranoid local check
            raise TxError("signature self-check failed")
        tx.vin[n].witness = Witness([sig.serialize() + bytes([SIGHASH.ALL]), pub.sec()])
    raw = tx.serialize()
    base = len(Transaction(version=2, vin=[TransactionInput(i.txid, i.vout, sequence=i.sequence) for i in tx.vin],
                           vout=tx.vout, locktime=locktime).serialize())
    vsize = math.ceil((base * 3 + len(raw)) / 4)
    return raw.hex(), tx.txid().hex(), vsize


def _hash160(b):
    from embit.hashes import hash160
    return hash160(b)


def new_plan_id():
    return time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


# ----------------------------------------------------------------- Esplora client
class Esplora:
    def __init__(self, http, chain, network):
        self.http, self.chain, self.network = http, chain, network
        self.base = ENDPOINTS[network][chain]

    def _get(self, path):
        return self.http.get(self.base + path)

    def verify_identity(self):
        g = self._get("/block-height/0").text.strip()
        if g != GENESIS[(self.chain, self.network)]:
            raise NetError(f"{self.chain} backend is on the wrong chain (genesis {g[:16]}…)")

    def tip(self):
        h = int(self._get("/blocks/tip/height").text)
        return h, self._get("/blocks/tip/hash").text.strip()

    def block_hash(self, height):
        return self._get(f"/block-height/{height}").text.strip()

    def fees(self):
        """dict: fast / normal / slow / minimum in base units per vB."""
        try:
            f = self._get("/v1/fees/recommended").json()
            return {"fast": f["fastestFee"], "normal": f["halfHourFee"], "slow": f["hourFee"],
                    "minimum": f.get("minimumFee", 1)}
        except Exception:
            return {"fast": 2, "normal": 1, "slow": 1, "minimum": 1}

    def utxos(self, address):
        return self._get(f"/address/{address}/utxo").json()

    def tx(self, txid):
        return self._get(f"/tx/{txid}").json()

    def tx_status(self, txid):
        """dict with confirmed/block_height/block_hash, or None if the backend does not know the tx.
        Uses /tx/:txid (404 = unknown). /tx/:txid/status cannot be used: it answers
        {"confirmed": false} for txids it has never seen. Any other error raises NetError."""
        try:
            r = self.http.s.get(self.base + f"/tx/{txid}", timeout=self.http.timeout)
        except Exception as e:
            raise NetError(f"status lookup failed: {e}") from None
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise NetError(f"status lookup failed: HTTP {r.status_code}")
        try:
            st = r.json()["status"]
            if not isinstance(st.get("confirmed"), bool):
                raise ValueError
            if st["confirmed"] and not (isinstance(st.get("block_height"), int) and st.get("block_hash")):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise NetError("malformed status response") from None
        return st

    def outspend(self, txid, vout):
        r = self.http.s.get(self.base + f"/tx/{txid}/outspend/{vout}", timeout=self.http.timeout)
        if r.status_code != 200:
            raise NetError(f"outspend lookup failed: HTTP {r.status_code}")
        return r.json()

    def address_txs(self, address, stop_txids=frozenset(), max_pages=20, after=None):
        """Newest first, paginated until a known confirmed txid (Codex R16).
        Returns (txs, cursor): cursor is None when the history is complete, else the
        txid to continue from on the next sync (nothing is silently skipped)."""
        if after is None:
            out = self._get(f"/address/{address}/txs").json()
            page = [t for t in out if t["status"]["confirmed"]]
        else:
            out = page = self._get(f"/address/{address}/txs/chain/{after}").json()
        pages = 1
        while len(page) >= 25 and not any(t["txid"] in stop_txids for t in page):
            if pages >= max_pages:
                return out, page[-1]["txid"]
            nxt = self._get(f"/address/{address}/txs/chain/{page[-1]['txid']}").json()
            if not nxt:
                break
            out.extend(nxt)
            page = nxt
            pages += 1
        return out, None

    def broadcast(self, raw_hex):
        """Returns txid. Raises BroadcastRejected on a definitive refusal,
        NetError when the outcome is unknown (must be reconciled, never assumed failed)."""
        try:
            r = self.http.s.post(self.base + "/tx", data=raw_hex, timeout=self.http.timeout)
        except Exception as e:
            raise NetError(f"broadcast outcome unknown: {e}") from None
        if r.status_code == 200:
            return r.text.strip()
        if r.status_code == 400:
            raise BroadcastRejected(r.text.strip()[:200])
        raise NetError(f"broadcast outcome unknown: HTTP {r.status_code}")
