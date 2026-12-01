# Security

Methyl Wallet is a **hot wallet**: your encrypted seed lives on your computer.
It is a personal project, not audited. Use small amounts and keep your
24-word backup offline.

## What protects your funds

- Seed encrypted with scrypt + AES-256-GCM; never written in plain text.
- Keys derived with established libraries (`bip_utils`, `embit`,
  `eth-account`, `solders`), checked against official test vectors.
- Testnet is the default; mainnet must be switched on explicitly.
- Every send needs a typed confirmation; addresses are validated per chain.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's
private vulnerability reporting (Security tab -> "Report a vulnerability").
