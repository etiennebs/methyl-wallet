"""Derivation checks: published test vectors + an independent second library per chain.

Run:  .venv\\Scripts\\python -m pytest tests -q   (or just run this file)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from embit import bip32, bip39, script
from eth_account import Account
from solders.keypair import Keypair

from methyl_wallet.derive import derive, is_valid_mnemonic, new_mnemonic, seed_from_mnemonic

ABANDON = "abandon " * 11 + "about"
SEED = seed_from_mnemonic(ABANDON)
LTC_MAIN = {"bech32": "ltc", "bip32": 2}
LTC_TEST = {"bech32": "tltc", "bip32": 1}


def embit_p2wpkh(path, hrp):
    root = bip32.HDKey.from_seed(bip39.mnemonic_to_seed(ABANDON))
    pub = root.derive(path).key
    return script.p2wpkh(pub).address({"bech32": hrp})


def test_bip84_official_vectors():
    # BIP-84 spec, mnemonic "abandon ... about"
    assert derive(SEED, "BTC", 0, False).address == "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"
    assert derive(SEED, "BTC", 1, False).address == "bc1qnjg0jd8228aq7egyzacy8cys3knf9xvrerkf9g"


def test_btc_matches_embit():
    for i in range(5):
        for testnet, hrp, coin in ((False, "bc", 0), (True, "tb", 1)):
            assert derive(SEED, "BTC", i, testnet).address == embit_p2wpkh(f"m/84h/{coin}h/0h/0/{i}", hrp)


def test_ltc_matches_embit():
    for i in range(5):
        assert derive(SEED, "LTC", i, False).address == embit_p2wpkh(f"m/84h/2h/0h/0/{i}", "ltc")
        assert derive(SEED, "LTC", i, True).address == embit_p2wpkh(f"m/84h/1h/0h/0/{i}", "tltc")


def test_eth_matches_eth_account_and_vector():
    assert derive(SEED, "ETH", 0, False).address == "0x9858EfFD232B4033E47d90003D41EC34EcaEda94"
    Account.enable_unaudited_hdwallet_features()
    for i in range(5):
        acct = Account.from_mnemonic(ABANDON, account_path=f"m/44'/60'/0'/0/{i}")
        k = derive(SEED, "ETH", i, False)
        assert k.address == acct.address
        assert k.privkey == bytes(acct.key)


def test_sol_matches_solders():
    for i in range(5):
        kp = Keypair.from_seed_and_derivation_path(SEED, f"m/44'/501'/{i}'/0'")
        k = derive(SEED, "SOL", i, False)
        assert k.address == str(kp.pubkey())
        assert k.privkey == bytes(kp)[:32]


def test_mnemonic_roundtrip():
    m = new_mnemonic()
    assert len(m.split()) == 24 and is_valid_mnemonic(m)
    assert not is_valid_mnemonic(ABANDON.replace("about", "abandon"))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
