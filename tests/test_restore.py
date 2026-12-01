"""Full recovery path: words -> vault -> unlock -> addresses, at low and high indices,
each checked against an independent library with an explicit derivation path (Codex R3/R23)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from embit import bip32, bip39, script
from eth_account import Account
from solders.keypair import Keypair

from methyl_wallet import vault
from methyl_wallet.derive import derive, new_mnemonic, seed_from_mnemonic

INDICES = [0, 1, 2, 19, 20, 21, 250, 1000, 2 ** 31 - 1]


def independent(words, chain, i, testnet):
    seed = bip39.mnemonic_to_seed(words)
    if chain in ("BTC", "LTC"):
        coin = 1 if testnet else (0 if chain == "BTC" else 2)
        hrp = {("BTC", False): "bc", ("BTC", True): "tb", ("LTC", False): "ltc", ("LTC", True): "tltc"}[(chain, testnet)]
        pub = bip32.HDKey.from_seed(seed).derive(f"m/84h/{coin}h/0h/0/{i}").key
        return script.p2wpkh(pub).address({"bech32": hrp})
    if chain == "ETH":
        Account.enable_unaudited_hdwallet_features()
        return Account.from_mnemonic(words, account_path=f"m/44'/60'/0'/0/{i}").address
    if chain == "SOL":
        return str(Keypair.from_seed_and_derivation_path(seed, f"m/44'/501'/{i}'/0'").pubkey())


def test_full_restore_roundtrip():
    words = new_mnemonic()
    path = os.path.join(tempfile.mkdtemp(), "vault.json")
    vault.create(path, words, "restore test password")
    restored = vault.unlock(path, "restore test password")
    assert restored == words
    seed = seed_from_mnemonic(restored)
    for testnet in (False, True):
        for chain in ("BTC", "LTC", "ETH", "SOL"):
            for i in INDICES:
                if chain == "SOL" and i >= 2 ** 31 - 1:
                    i = 2 ** 31 - 2          # hardened index range
                ours = derive(seed, chain, i, testnet).address
                assert ours == independent(words, chain, i, testnet), (chain, i, testnet)


if __name__ == "__main__":
    test_full_restore_roundtrip()
    print("ok  test_full_restore_roundtrip")
