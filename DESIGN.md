# Methyl Wallet — design

A personal, self-custody, multi-chain wallet that runs in the terminal, with the
methylphenidate capsule animation as its startup and an ASCII interface themed
around the molecule.

Status: design v1, written by Claude, to be reviewed by Codex.

## 1. Goals

1. **Fresh receive addresses**: one never-used address per payment, per coin.
2. **See every address ever generated** with its balance, history and status, and
   spend from any of them ("cash out").
3. **Send** from the wallet to any address.
4. **Auto-forward**: when a payment to a receive address confirms, sweep the full
   amount (minus fee) to a forward target. The target is a global default from
   settings, or set per address when the address is generated.
5. **Payment report**: when a payment arrives, show what the chain says: txid,
   block, confirmations, sender(s), amount, fee, EUR/USD value, explorer link.
6. **Chains**: BTC, LTC, ETH, USDC (ERC-20), SOL, USDC (SPL).

Non-goals: splitting / multi-hop mixing (rejected), DeFi, swaps, NFTs, a GUI.

## 2. Safety model (most important section)

This wallet holds real private keys, so it is a hot wallet. Rules:

- **Testnet first.** The default network is test: BTC testnet4, LTC testnet,
  ETH Sepolia, SOL devnet. Mainnet is a setting that must be switched on
  explicitly, with a typed confirmation. Test and main use separate data files.
- **One seed.** A 24-word BIP39 mnemonic generated locally (`bip_utils`), shown
  once for backup, user must re-type 3 random words to confirm.
- **Encrypted at rest.** Seed encrypted with AES-256-GCM; key from scrypt
  (N=2^17, r=8, p=1) over the password plus a random 16-byte salt
  (`cryptography`). Nothing secret is ever written in plain text. Wrong password
  -> GCM tag fails -> clear error, no partial state.
- **Keys only in memory while unlocked**; auto-lock after idle timeout.
- **Every send is confirmed**: a summary screen (from, to, amount, fee, fiat
  value, network) and the user types `SEND`. Auto-forward is the only unattended
  send, and only to targets the user saved; targets are validated on save.
- **Address validation** everywhere: bech32/bech32m checksum + correct HRP for
  the network, EIP-55 checksum for ETH (all-lowercase accepted with warning),
  base58 32-byte pubkey for SOL.
- **Fee guards**: refuse a send whose fee is > 10 % of the amount (configurable);
  auto-forward skips "dust" (amount < 3 x fee) and leaves it for a later manual
  sweep.
- **No double spends of our own**: every broadcast is recorded as `pending` in
  the store *before* broadcasting (txid computed locally), and the forwarder never
  sweeps an address that has a pending outgoing tx.
- **Established libraries only for crypto**: `bip_utils` (BIP39/32/44/84,
  SLIP-10 ed25519), `embit` (BTC/LTC segwit tx + signing), `eth_account`
  (EIP-1559 signing), `solders` (Solana tx + signing). We never implement
  curves, hashing or signatures ourselves.
- **Verified with official test vectors** (BIP39, BIP84, ETH BIP44, Solana
  SLIP-10/Phantom path) before any network code runs.

## 3. Key derivation

| Coin | Path | Address |
|---|---|---|
| BTC | `m/84'/0'/0'/0/i` (test: coin 1') | P2WPKH bech32 `bc1q…` / `tb1q…` |
| LTC | `m/84'/2'/0'/0/i` (test: coin 1') | P2WPKH bech32 `ltc1q…` / `tltc1q…` |
| ETH + USDC-ERC20 | `m/44'/60'/0'/0/i` | EIP-55 `0x…` (same address holds ETH and USDC) |
| SOL + USDC-SPL | `m/44'/501'/i'/0'` (Phantom/Solflare standard) | base58 pubkey; USDC lands in its associated token account |

Index 0 of ETH and SOL is reserved as the **gas tank** (see 6). Receive
addresses start at index 1. Because the paths are standard, the seed can be
restored in Electrum/Sparrow (BTC), Electrum-LTC, MetaMask/Rabby (ETH) and
Phantom/Solflare (SOL) if this app ever breaks.

## 4. Chain backends (all free, no API keys; base URLs configurable)

| Chain | Main | Test | Incoming detection |
|---|---|---|---|
| BTC | mempool.space/api (Esplora) | mempool.space/testnet4/api | `/address/:a/txs` |
| LTC | litecoinspace.org/api (Esplora) | litecoinspace.org/testnet/api | `/address/:a/txs` |
| ETH | ethereum-rpc.publicnode.com | ethereum-sepolia-rpc.publicnode.com | scan each new block's txs for our addresses (cursor); USDC via `eth_getLogs` Transfer(to=addr) in block windows |
| SOL | api.mainnet-beta.solana.com | api.devnet.solana.com | `getSignaturesForAddress` on the address and on its USDC token account, then `getTransaction` |
| Prices | CoinGecko `/simple/price` (EUR, USD), cached 60 s | same | |

ETH caveat: plain-ETH deposits that arrive while the app is closed are found by
a balance change on next start; the block scan then covers the gap since the
last saved cursor (capped; beyond the cap the report says "tx not located").

Optional **Tor / SOCKS5 proxy** for all HTTP (`requests[socks]`), so the public
APIs don't see the user's IP. No telemetry, all data local.

## 5. Data (all under `data/<network>/`)

- `vault.json` — `{version, kdf: {salt, n, r, p}, nonce, ciphertext}`.
- `wallet.json` — settings + addresses + tx log (no secrets):
  - address: `{chain, index, address, label, created, status: fresh|paid|forwarded|empty, forward_to|null}`
  - tx: `{chain, txid, direction, address, amount, fee, block, time, fiat: {eur, usd}, status}`
  - settings: `{default_forward: {chain: addr}, autoforward: bool, min_conf: {chain: n}, fee_cap_pct, proxy}`
- Writes are atomic (write temp file, `os.replace`).

## 6. Auto-forward

Runs in the monitor loop after a payment reaches `min_conf` (BTC 1, LTC 2,
ETH 12 blocks, SOL finalized).

- **BTC/LTC**: spend all UTXOs of that address to the target, one output, fee
  from mempool fee estimate (`/v1/fees/recommended`; LTC: fixed sat/vB setting
  if unavailable).
- **ETH**: send `balance - gas_limit * maxFeePerGas` to target.
- **USDC-ERC20**: the receive address has no ETH for gas. The gas tank (index 0)
  first sends exactly the gas needed, then the token is transferred. The user
  funds the gas tank once. Shown in UI as a "fuel" gauge.
- **SOL**: send `balance - fee` (account fully drained, so no rent issue).
- **USDC-SPL**: transfer full token balance to target's associated token account
  (create it, idempotently, if missing — rent paid by gas tank), gas tank is fee
  payer, then close the emptied token account (rent comes back to gas tank).

## 7. UI

- `intro` — the pill animation (any key skips) ending in the METHYL WALLET logo.
- Unlock / create-wallet / restore-from-seed screens.
- Dashboard: total in EUR/USD, per-coin balances, a slowly rotating ASCII
  methylphenidate molecule as the side panel, recent activity, monitor status.
- Receive: pick coin -> fresh address (+ ASCII QR code), optional per-address
  forward target and label.
- Addresses: list of all generated addresses per coin with balance/status,
  select one -> details, history, "send / sweep from here".
- Send: from (address or "whole coin"), to, amount or MAX, fee preview, `SEND`.
- Payment report: full-screen panel with all chain data, triggered live.
- Settings: forward targets, autoforward on/off, confirmations, fee cap,
  network (test/main), proxy, change password.
- Windows input via `msvcrt` (non-blocking keys); ANSI 24-bit colour.

## 8. Build order

1. Core: vault, derivation (+ test vectors), store, prices, address generation,
   UI shell with intro, receive + address list. **(phase 1)**
2. BTC/LTC monitor + payment report + send + auto-forward, tested on testnet.
3. SOL + USDC-SPL.
4. ETH + USDC-ERC20 (gas tank).

Each phase: Codex reviews the code; findings fixed before the next phase.

## 9. Review round 1 (Codex design review) - decisions

Codex verdict: derivation sound; recovery and unattended sending underspecified;
no mainnet auto-forward yet. Accepted unless noted.

**Fixed in phase 1 (now):**
- R1 *Forwarding policy integrity* - the forward policy (default targets,
  per-address targets, autoforward flag, confirmations, fee cap) is MACed with
  a key derived from the seed (HKDF-SHA256). A mismatch on unlock disables
  auto-forward and asks the user to re-approve. Changes are only possible while
  unlocked. Re-verified again at signing time (phase 2).
- R4 *Vault payload* - payload is the English BIP39 mnemonic, metadata
  `payload: bip39-mnemonic`, `language: english`, BIP39 passphrase empty; the
  vault password never enters BIP39 derivation.
- R5/R6 *KDF/GCM bounds* - n in [2^15, 2^20], r = 8, p in [1, 4], 16-byte salt,
  12-byte nonce and full tag validated before any allocation; password change
  writes the new vault atomically over the old one (no window without a vault).
- R7 *Auto-lock* - monotonic clock, reset only by key presses. Limits of
  Python memory hygiene are documented (no guarantee strings are wiped; Windows
  paging/hibernation/crash dumps can contain secrets).
- R3 *Gap-limit warning* - warn when generating an address would put more than
  20 unused addresses in a row; `next_index` is the persisted high-water mark.
- R23 *Mainnet stays locked* until restore + send + forward are proven on
  testnet (phase 2 exit criteria). Tests extended to high indices and a full
  mnemonic -> vault -> unlock -> address restore path.

**Phase 2 requirements (BTC/LTC send + monitor + forward):**
- R2 Durable tx plans: one planner thread; UTXO reservations; signed raw tx +
  txid + intent persisted *before* broadcast; ambiguous responses reconciled and
  the identical bytes rebroadcast; a timeout never counts as failure.
- R10 Sweep only individually eligible (>= min_conf), unreserved UTXOs; real
  vsize fee; LTC-specific relay/dust policy; outgoing RBF tracking.
- R11 Store block hashes; recheck inclusion; roll back orphaned events.
- R16 Paginate Esplora history to the saved cursor; reconcile UTXOs separately.
- R8 Pin chain identity (Esplora genesis/HRP, ETH chainId, SOL genesis hash);
  enforce bech32/bech32m per witness version; legacy BTC/LTC destinations
  stay rejected (explicit).
- R9 Integer base units, separate fee asset, event ids (txid:vout, tx+log
  index), block hash.
- R21 Fee economics: minimum net proceeds + absolute native fee cap; cooldown
  and retry budget; self-forward / cycles among own addresses rejected.
- R22 Report separates observed inputs, tx-wide fee and *estimated* fiat
  (source + time shown).
- R3 Recovery scan (resumable, bounded) on restore; documented restore steps
  for Sparrow/Electrum-LTC/MetaMask/Phantom incl. raising the gap limit.
- R20 Backoff with jitter, Retry-After, visible sync lag; automation pauses
  when the chain view is stale.

**Phase 3 (SOL / USDC-SPL):** R14 getFeeForMessage + lastValidBlockHeight +
signature reconciliation; R15 CreateIdempotent + TransferChecked atomically,
**receive ATAs stay open** (accepting Codex's point: auto-closing breaks later
senders); R19 discover all owner token accounts for the pinned mint, parse
inner instructions and token balance deltas.

**Phase 4 (ETH / USDC-ERC20):** R12 MAX is conservative (remainder below a
threshold is left), estimateGas, receipt check; R13 gas-tank funding as one
staged durable operation with budgets, tank excluded from forwarding and
top-ups reserved against native sweeps; R17 history from direct txs only is
labelled "direct transfers only"; R18 USDC logs filtered by pinned contract +
topic + padded recipient, deduped by tx+log index; R11 unattended forwarding
waits for the `finalized` head.

**Review round 2 (Codex code review + re-review of the fixes) - all fixed:**
- forward OFF (`""`) no longer falls back to the default target;
- restore reused indices -> resumable restore scan; `restore_pending` is
  persisted and blocks address issuing until a scan completes; unknown lookups,
  5 failures in a row and the max-index cutoff all leave it pending; the scan
  worker captures seed/network/store/generation and drops its result after a
  lock or network switch;
- ordinary saves no longer re-seal unapproved data (parked key until approval);
- address records are checked for asset/chain consistency + re-derivation;
- refresher: generation check and commit under one lock; proxy change bumps the
  generation so no request uses the old (non-Tor) client;
- exact Decimal unit conversion, legacy float amounts migrated;
- Retry-After (seconds or HTTP-date) honoured, long waits deferred;
- process lock, atomic password change, KDF bounds, ETH `0x`/checksum,
  Solana owner check, cache-only prices, monotonic idle timer.

**Where we disagree / differ:**
- R4 "full backup verification": we keep a partial check (now 4 random words
  instead of 3) because retyping 24 words at setup gets skipped in practice;
  the real proof is the phase 2 exit test: wipe `data/`, restore from paper,
  see the same addresses and balances.
- R23 "defer animation": the intro and molecule panel stay - they are
  separate modules, cost nothing at runtime when skipped, and are part of the
  product's identity. Agreed that they never gate a safety feature.

## Live backtest findings (Dec 2026)

Run against BTC testnet4, LTC testnet, Solana devnet + mainnet and Sepolia +
Ethereum mainnet (`tests/live/`). Fixed:

- **Solana v1 transactions**: `getTransaction` asked for version <= 0. On
  mainnet 36 of the last 60 USDC transactions were v1, so most real incoming
  payments would have failed to load and aborted the sync. Now version <= 1;
  a newer version is skipped and reported instead of crashing.
- **One failing address stalled a whole chain**: an explorer refusal for one
  address (LTC "too many unspent outputs") aborted the sync of every address
  on that chain. Failures are now per address.
- **USDC-SOL balance** counted every token account of the owner, but the wallet
  can only watch and spend its associated token account; the balance now
  counts that account only.
- **Rent changed on-chain** (devnet 329 600, mainnet 650 240 lamports for an
  empty account); the engine reads rent live, so nothing was hard-coded.
- **ETH MAX forward leftover**: the unused fee budget stays on the address by
  design (R12); it no longer makes the address look unforwarded.
