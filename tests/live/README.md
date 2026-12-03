# Live backtests

Opt-in checks against the real networks (pytest does not collect them). They
use throwaway seeds and need **no funds**: signed transactions spend coins
that do not exist, so the node decodes and verifies them and refuses them only
for the missing funds - which proves encoding, signatures and chain ids.

| script | what it checks |
|---|---|
| `live_utxo.py` | BTC testnet4 + LTC testnet: genesis, fees, history parsing of a real address vs the explorer, UTXO set = balance, signed tx decoded by the node |
| `live_sol.py`  | Solana devnet + mainnet (read-only): genesis, blockhash window, rent, real USDC holders' history (legacy, v0 and v1 transactions), balances, signed SOL + USDC transactions decoded and signature-verified |
| `live_eth.py`  | Sepolia + mainnet (read-only): chainId, finality lag, EIP-1559 fees, USDC Transfer logs + direct ETH transfers of real addresses, balances, signed tx refused only for funds, USDC gas estimate |
| `local_eth_roundtrip.py` | full ETH + USDC-ETH round trip on a local Hardhat node with Sepolia's chainId (no faucet needed): receive, send, auto-forward, USDC via gas tank, contract-sent ETH, checklist, restore from words - see the file header for the 3-line setup |
| `live_app.py`  | the whole app headless: new wallet, an address per coin, gas tanks, auto-forward on, two real refresh cycles over all engines + prices |

    python tests/live/live_utxo.py
    python tests/live/live_sol.py
    python tests/live/live_eth.py
    python tests/live/live_app.py

Real end-to-end sends still need test coins from faucets (the public Solana
devnet airdrop refuses requests from cloud servers).
