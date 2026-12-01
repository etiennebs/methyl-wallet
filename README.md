# Methyl Wallet

A personal, self-custody, multi-chain wallet for the terminal. It starts with
the methylphenidate capsule intro and is themed around the molecule
(C14H19NO2) throughout.

**Start:** double-click `run_wallet.bat` (add `--no-intro` to skip the intro).
Maximize the window to get the rotating molecule panel on the dashboard.

## What works now (phase 1)

- Create a wallet (24 words, backup check) or restore from 12/24 words.
- Seed encrypted on disk with your password (scrypt + AES-256-GCM).
- **Receive**: a fresh, never-used address per payment for BTC, LTC, ETH,
  USDC (Ethereum), SOL, USDC (Solana), with QR code, label and a per-address
  forward target.
- **Addresses**: every address ever generated, filterable by coin, with live
  balance, status (fresh / paid / forwarded) and details.
- Dashboard with balances in EUR and USD.
- Settings: default forward targets per coin, auto-forward switch, fee cap,
  auto-lock, Tor/SOCKS5 proxy, test/main network, change password, show words.

## Phase 2 (Bitcoin + Litecoin)

- **Payment monitor**: every BTC/LTC address is watched; a new payment pops
  up a full report: amount, EUR/USD estimate (source + time), txid, block,
  confirmations, your address + label, input addresses, network fee,
  explorer link, auto-forward state. `[T]` activity lists everything, Enter
  opens the report again.
- **Send** (`[S]`, or `[S]` on an address to spend only from it): destination
  -> amount or MAX -> fee speed -> review. The review screen signs and saves a
  *draft*; nothing leaves until you type `SEND`. Change goes to a new address
  on the standard change branch (restorable in Sparrow/Electrum).
- **Auto-forward**: when a payment to a receive address has the required
  confirmations (BTC 1, LTC 2), everything on that address is sent to its
  forward target. Safety gates: wallet unlocked, data sealed/approved, chain
  view fresh, only confirmed coins, minimum net amount (3x fee), fee caps,
  max 3 failures per address per day.

### Testing phase 2 on testnet

1. Settings: set **Default forward BTC** to an address of *another* testnet
   wallet you control, turn **Auto-forward** ON.
2. `[R]` BTC -> copy the new address.
3. Get free testnet4 coins from a testnet4 faucet (search "testnet4 faucet"),
   or Litecoin testnet coins from a Litecoin testnet faucet.
4. Watch: the payment report pops up, then after 1 confirmation the
   forward goes out (`[T]` shows it in flight, then confirmed).
5. Try a manual `[S]`end back to yourself.

Mainnet unlocks after: restore from paper words works, a send works, a
forward works (see Settings > Network).

## Coming next

- Phase 3: SOL + USDC on Solana. Phase 4: ETH + USDC on Ethereum (gas tank).

## Safety

- **It starts on TESTNET** (test coins, no value). Switch to mainnet only in
  Settings, by typing `MAINNET`, once sending and forwarding are proven.
- Your 24 words are the wallet. They restore in Sparrow/Electrum (BTC),
  Electrum-LTC, MetaMask/Rabby (ETH) and Phantom/Solflare (SOL).
- `data/` holds the encrypted vault and your address list - back it up, never
  share it.

Free test coins: BTC testnet4 and LTC testnet faucets, Sepolia ETH faucets,
`solana airdrop` / faucet.solana.com for devnet SOL, faucet.circle.com for test
USDC on Sepolia and Solana devnet.

## Tests

```
.venv\Scripts\python tests\test_derive.py
.venv\Scripts\python tests\test_vault.py
.venv\Scripts\python tests\test_store.py
.venv\Scripts\python tests\test_validate.py   (needs internet: Solana check)
.venv\Scripts\python tests\test_restore.py
.venv\Scripts\python tests\test_misc.py
.venv\Scripts\python tests\test_utxo.py     (signatures verified by an independent implementation)
.venv\Scripts\python tests\test_engine.py   (send / monitor / forward on a simulated chain)
```

Mainnet is switched off in this build (`MAINNET_ENABLED` in app.py) until
restore, send and auto-forward have been proven on testnet.
