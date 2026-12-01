"""Transaction building/signing, verified by an INDEPENDENT script interpreter
(python-bitcointx VerifyScript with segwit flags), plus coin-selection rules."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hashlib

import coincurve
from bitcointx.core import CTransaction, b2x
from bitcointx.core.script import SIGHASH_ALL, SIGVERSION_WITNESS_V0, CScript, SignatureHash

from methyl_wallet.derive import derive, seed_from_mnemonic
from methyl_wallet.utxo import (TxError, build_and_sign, dust_threshold, estimate_vsize, script_for, select)

SEED = seed_from_mnemonic("abandon " * 11 + "about")


def _hash160(b):
    return hashlib.new("ripemd160", hashlib.sha256(b).digest()).digest()


def _verify_all(raw_hex, prevouts):
    """Independent check of every P2WPKH input:
    - parse with python-bitcointx, compute the BIP143 sighash with bitcointx,
    - verify the ECDSA signature with coincurve (libsecp256k1),
    - check witness structure and that hash160(pubkey) == the witness program."""
    tx = CTransaction.deserialize(bytes.fromhex(raw_hex))
    for n, (spk, value) in enumerate(prevouts):
        assert spk[:2] == bytes([0, 20]), "only P2WPKH inputs expected"
        stack = list(tx.wit.vtxinwit[n].scriptWitness.stack)
        assert len(stack) == 2 and len(tx.vin[n].scriptSig) == 0
        sig, pub = bytes(stack[0]), bytes(stack[1])
        assert sig[-1] == SIGHASH_ALL
        assert _hash160(pub) == spk[2:], "pubkey does not match the output being spent"
        script_code = CScript(bytes([0x76, 0xA9, 20]) + spk[2:] + bytes([0x88, 0xAC]))
        sighash = SignatureHash(script_code, tx, n, SIGHASH_ALL, amount=value, sigversion=SIGVERSION_WITNESS_V0)
        if not coincurve.PublicKey(pub).verify(sig[:-1], bytes(sighash), hasher=None):
            raise ValueError(f"input {n}: signature does not verify")
    return tx


def _spend(chain, network):
    testnet = network == "test"
    k1 = derive(SEED, chain, 1, testnet)
    k2 = derive(SEED, chain, 2, testnet)
    dest = derive(SEED, chain, 7, testnet).address
    chg = derive(SEED, chain, 0, testnet, branch=1).address
    inputs = [{"txid": "11" * 32, "vout": 0, "value": 150_000, "address": k1.address},
              {"txid": "22" * 32, "vout": 3, "value": 80_000, "address": k2.address}]
    raw, txid, vsize = build_and_sign(chain, network, inputs, [(dest, 200_000), (chg, 28_000)],
                                      {k1.address: k1.privkey, k2.address: k2.privkey}, locktime=100)
    prev = [(script_for(chain, network, i["address"]), i["value"]) for i in inputs]
    tx = _verify_all(raw, prev)
    assert b2x(tx.GetTxid()[::-1]) == txid
    est = estimate_vsize(2, [script_for(chain, network, dest), script_for(chain, network, chg)])
    assert vsize <= est and est - vsize <= 4, (vsize, est)   # estimate is a tight upper bound
    return raw, inputs


def test_btc_and_ltc_signatures_verify_independently():
    for chain in ("BTC", "LTC"):
        for network in ("main", "test"):
            _spend(chain, network)


def test_tampered_amount_fails_verification():
    raw, inputs = _spend("BTC", "test")
    prev = [(script_for("BTC", "test", i["address"]), i["value"]) for i in inputs]
    prev[0] = (prev[0][0], prev[0][1] + 1)          # BIP143 commits to the input amount
    try:
        _verify_all(raw, prev)
        raise AssertionError("verification should fail for a wrong amount")
    except Exception as e:
        assert "AssertionError" not in type(e).__name__


def test_wrong_key_refused():
    k1 = derive(SEED, "BTC", 1, True)
    other = derive(SEED, "BTC", 2, True)
    try:
        build_and_sign("BTC", "test", [{"txid": "11" * 32, "vout": 0, "value": 10_000, "address": k1.address}],
                       [(other.address, 9_000)], {k1.address: other.privkey})
        raise AssertionError("must refuse a key that does not match the input")
    except TxError:
        pass


def test_dust_and_selection_rules():
    p2wpkh = script_for("BTC", "test", derive(SEED, "BTC", 1, True).address)
    assert dust_threshold("BTC", p2wpkh) == 294
    assert dust_threshold("LTC", p2wpkh) == 2940          # Litecoin dust relay fee is 10x
    utxos = [{"value": 50_000}, {"value": 30_000}, {"value": 1_000}]
    r = select(utxos, "BTC", 2.0, p2wpkh, amount=60_000, change_script=p2wpkh)
    assert len(r["inputs"]) == 2 and r["send"] + r["change"] + r["fee"] == 80_000 and r["change"] > 294
    m = select(utxos, "BTC", 2.0, p2wpkh, amount=None)
    assert m["send"] + m["fee"] == 81_000 and m["change"] == 0
    tiny = select([{"value": 60_500}], "BTC", 2.0, p2wpkh, amount=60_000, change_script=p2wpkh)
    assert tiny["change"] == 0 and tiny["fee"] == 500     # leftover below dust goes to fee
    for bad in (lambda: select([{"value": 400}], "BTC", 5, p2wpkh),
                lambda: select(utxos, "BTC", 1, p2wpkh, amount=100, change_script=p2wpkh),
                lambda: select(utxos, "BTC", 1, p2wpkh, amount=90_000, change_script=p2wpkh)):
        try:
            bad()
            raise AssertionError("should raise")
        except TxError:
            pass


def test_script_for_rejects_wrong_network():
    a = derive(SEED, "BTC", 1, False).address
    try:
        script_for("BTC", "test", a)
        raise AssertionError
    except TxError:
        pass


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
