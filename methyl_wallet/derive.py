"""Key derivation for all supported chains (BIP39 seed -> addresses + keys).

Only bip_utils does the cryptography here. Paths follow the standards common
wallets use, so the seed restores in Electrum/Sparrow (BTC), Electrum-LTC (LTC),
MetaMask/Rabby (ETH) and Phantom/Solflare (SOL).
"""
from dataclasses import dataclass

from bip_utils import (
    Bip39MnemonicGenerator, Bip39MnemonicValidator, Bip39SeedGenerator, Bip39WordsNum,
    Bip44, Bip44Changes, Bip44Coins, Bip84, Bip84Coins,
)

# chain id -> (family, coin for main, coin for test)
CHAINS = {
    "BTC":  ("utxo", Bip84Coins.BITCOIN, Bip84Coins.BITCOIN_TESTNET),
    "LTC":  ("utxo", Bip84Coins.LITECOIN, Bip84Coins.LITECOIN_TESTNET),
    "ETH":  ("evm", Bip44Coins.ETHEREUM, Bip44Coins.ETHEREUM),
    "SOL":  ("sol", Bip44Coins.SOLANA, Bip44Coins.SOLANA),
}
# tokens live on the address of their parent chain
TOKENS = {"USDC-ETH": "ETH", "USDC-SOL": "SOL"}
ASSETS = ["BTC", "LTC", "ETH", "USDC-ETH", "SOL", "USDC-SOL"]

GAS_TANK_INDEX = 0          # ETH / SOL index 0 pays fees for token sweeps
FIRST_RECEIVE_INDEX = 1


@dataclass(frozen=True)
class DerivedKey:
    chain: str
    index: int
    path: str
    address: str
    privkey: bytes          # 32 raw bytes (secp256k1 or ed25519 seed)
    pubkey: bytes


def new_mnemonic() -> str:
    return str(Bip39MnemonicGenerator().FromWordsNumber(Bip39WordsNum.WORDS_NUM_24))


def is_valid_mnemonic(words: str) -> bool:
    return Bip39MnemonicValidator().IsValid(" ".join(words.split()))


def seed_from_mnemonic(words: str, passphrase: str = "") -> bytes:
    return Bip39SeedGenerator(" ".join(words.split())).Generate(passphrase)


def chain_of(asset: str) -> str:
    return TOKENS.get(asset, asset)


def path_for(chain: str, index: int, testnet: bool, branch: int = 0) -> str:
    if branch not in (0, 1) or (branch and chain not in ("BTC", "LTC")):
        raise ValueError("change branch only exists for BTC/LTC")
    if chain == "BTC":
        return f"m/84'/{1 if testnet else 0}'/0'/{branch}/{index}"
    if chain == "LTC":
        return f"m/84'/{1 if testnet else 2}'/0'/{branch}/{index}"
    if chain == "ETH":
        return f"m/44'/60'/0'/0/{index}"
    if chain == "SOL":
        return f"m/44'/501'/{index}'/0'"
    raise ValueError(chain)


def derive(seed: bytes, chain: str, index: int, testnet: bool, branch: int = 0) -> DerivedKey:
    """branch 0 = receive (external), 1 = change (internal, BTC/LTC only)."""
    family, main_coin, test_coin = CHAINS[chain]
    coin = test_coin if testnet else main_coin
    path = path_for(chain, index, testnet, branch)
    if family == "utxo":
        ch = Bip44Changes.CHAIN_INT if branch else Bip44Changes.CHAIN_EXT
        node = (Bip84.FromSeed(seed, coin).Purpose().Coin().Account(0)
                .Change(ch).AddressIndex(index))
    elif family == "evm":
        node = (Bip44.FromSeed(seed, coin).Purpose().Coin().Account(0)
                .Change(Bip44Changes.CHAIN_EXT).AddressIndex(index))
    else:  # Solana: m/44'/501'/index'/0'  (all hardened, ed25519 / SLIP-10)
        node = Bip44.FromSeed(seed, coin).Purpose().Coin().Account(index).Change(Bip44Changes.CHAIN_EXT)
    return DerivedKey(
        chain=chain,
        index=index,
        path=path,
        address=node.PublicKey().ToAddress(),
        privkey=node.PrivateKey().Raw().ToBytes(),
        pubkey=node.PublicKey().RawCompressed().ToBytes(),
    )
