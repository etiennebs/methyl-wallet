<p align="center">
  <img src="assets/icon_1024.png" width="112" alt="Methyl Wallet icon">
</p>

<h1 align="center">Methyl Wallet</h1>

<p align="center">
  A private, self-custody multi-chain wallet with a red&nbsp;and&nbsp;white soul.<br>
  Bitcoin · Litecoin · Ethereum · Solana · USDC
</p>

<p align="center">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-e22434">
  <img alt="platform" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-f2f0ea">
  <img alt="python" src="https://img.shields.io/badge/python-3.13-55525c">
  <img alt="status" src="https://img.shields.io/badge/status-testnet%20only-f6cc46">
</p>

<p align="center">
  <img src="screenshots/02_intro_logo.png" width="820" alt="Methyl Wallet start screen">
</p>

> [!WARNING]
> **Experimental, unaudited, testnet only.** Methyl Wallet is a personal project.
> Mainnet is switched off in this build on purpose. Do not use it for real money.

---

## Why

Methyl Wallet starts the way it looks: a Methylphenidat capsule assembles itself
from its beads, closes, and becomes the wallet. Everything is drawn as shaded
3D ASCII art in its own window, and underneath it is a careful wallet:

- **A fresh address for every payment.** Each receive request gets a brand-new,
  never-used address. Old ones stay listed with their history and balance.
- **Auto-forward.** When a payment is confirmed, everything on that address can
  be forwarded to your personal wallet - a default per coin, or a target set for
  that one address.
- **The full story of every payment.** Amount, EUR/USD estimate, txid, block,
  confirmations, input addresses, network fee, explorer link.
- **Your keys, your machine.** One 24-word seed, encrypted on disk, no account,
  no server, no telemetry. Optional Tor for every network request.

## Screenshots

| Dashboard | Payment received |
|---|---|
| <img src="screenshots/07_dashboard.png" alt="Dashboard"> | <img src="screenshots/08_payment_report.png" alt="Payment report"> |
| **Send - review before anything leaves** | **Recovery phrase (screenshots come out black)** |
| <img src="screenshots/09_send_review.png" alt="Send review"> | <img src="screenshots/04_recovery_words.png" alt="Recovery phrase, words masked"> |

<sub>The recovery-phrase screenshot is rendered with masked words. In the real app,
Windows blacks the window out in screenshots, recordings and screen sharing while
recovery words are on screen.</sub>

## Features

| | |
|---|---|
| **Receive** | New address per payment, QR code, label, per-address forward target |
| **Addresses** | Every address ever generated, filter by coin, balance, status, history |
| **Send** | Destination, amount or MAX, fee speed, review screen; nothing leaves until you type `SEND` |
| **Auto-forward** | Confirmed payments are swept to your target, with fee caps and safety gates |
| **Monitor** | Payments pop up live; reorgs and dropped transactions are detected |
| **Restore** | 12/24 words; a restore scan finds every address the seed used before |
| **Privacy** | Fresh addresses, no address reuse, local data only, optional Tor (SOCKS5) |
| **Window** | Resizable, `Ctrl +/-` zoom, screenshot protection on secret screens |

### Chain support

| Chain | Receive | Balance | Send | Auto-forward |
|---|:---:|:---:|:---:|:---:|
| Bitcoin (BIP84, native segwit) | ✅ | ✅ | ✅ | ✅ |
| Litecoin (BIP84) | ✅ | ✅ | ✅ | ✅ |
| Solana + USDC (SPL) | ✅ | ✅ | planned | planned |
| Ethereum + USDC (ERC-20) | ✅ | ✅ | planned | planned |

Derivation paths are the standard ones, so the same 24 words also restore in
Sparrow/Electrum (BTC), Electrum-LTC (LTC), MetaMask/Rabby (ETH) and
Phantom/Solflare (SOL).

## Install

**Installer** - download `MethylWallet-Setup-<version>.exe` from
[Releases](https://github.com/etiennebs/methyl-wallet/releases), run it, start
*Methyl Wallet* from the Start menu. Compare the file with `SHA256SUMS.txt`:

```powershell
Get-FileHash .\MethylWallet-Setup-0.2.0.exe -Algorithm SHA256
```

**Portable** - unzip `MethylWallet-<version>-portable-win64.zip` and run
`Methyl Wallet.exe`.

Your wallet data lives in `%APPDATA%\Methyl Wallet` and is kept when you
uninstall. Windows SmartScreen may warn because the build is not code-signed.

**From source** (Python 3.13):

```powershell
git clone https://github.com/etiennebs/methyl-wallet.git
cd methyl-wallet
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python run_wallet.py
```

## Try it on testnet

1. Create a wallet, write the 24 words on paper, set a password.
2. **Settings** → *Default forward BTC* → an address of another testnet wallet
   you control → turn **Auto-forward** on.
3. **R** → *BTC* → copy the new address and get coins from a testnet4 faucet.
4. Watch the payment report pop up, then the forward go out after one
   confirmation (**T** shows it in flight, then confirmed).

| Key | | Key | |
|---|---|---|---|
| `R` | receive | `T` | activity |
| `S` | send | `G` | settings |
| `A` | addresses | `L` | lock |
| `Ctrl +/-` | zoom | `Esc` | back |

## Security

Methyl Wallet is a **hot wallet**: the encrypted seed is on your computer.
The design was reviewed in several rounds (see [DESIGN.md](DESIGN.md)); the
main protections:

- **Vault** - seed encrypted with scrypt (N=2^17) + AES-256-GCM, header
  authenticated, parameters bounds-checked, atomic writes.
- **Tamper seal** - forward targets, the address list and outgoing
  transactions are sealed with a key derived from the seed. Changes made while
  the wallet was locked switch auto-forward off until you review them.
- **Every address re-derives** from the seed on unlock; anything that doesn't
  is marked FOREIGN and can't be used.
- **Durable sends** - each transaction is signed and saved *before* it is
  broadcast; after a timeout the identical bytes are re-sent, never a second
  transaction. Coins of a pending send stay reserved.
- **Auto-forward only** with an unlocked, approved wallet, a fresh view of
  the chain, confirmed coins, fee caps and a minimum net amount.
- **Signatures** are verified by an independent implementation in the tests.
- **Screenshot protection** on recovery-phrase screens.

Limits: Python cannot guarantee that secrets are wiped from memory; Windows
paging or crash dumps can contain them while the wallet is unlocked.

Found a problem? Please report it privately - see [SECURITY.md](SECURITY.md).

## Development

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
foreach ($t in "derive","vault","store","validate","restore","misc","utxo","engine") { .venv\Scripts\python tests\test_$t.py }
```

- `methyl_wallet/` - app (`app.py`), window (`gui.py`), look (`look.py`, `pill_anim.py`),
  vault, derivation, BTC/LTC engine (`utxo.py`, `chainmon.py`), send UI (`ui_send.py`)
- `tests/` - derivation vectors, vault attacks, tamper seal, validation,
  restore, a simulated blockchain for send/monitor/forward
- `build.ps1` - tests → PyInstaller → self-test → portable zip → Inno Setup installer → SHA-256
- `.github/workflows/release.yml` - the same build on every `v*` tag, published as a draft Release

## Roadmap

- [x] Phase 1 - vault, receive, addresses, balances, restore scan, tamper seal
- [x] Phase 2 - BTC/LTC monitor, payment reports, send, auto-forward
- [ ] Phase 3 - Solana + USDC send and auto-forward
- [ ] Phase 4 - Ethereum + USDC send and auto-forward (gas tank)
- [ ] Mainnet - after restore, send and forward are proven on testnet

## License

[MIT](LICENSE) © The Methyl Wallet authors
