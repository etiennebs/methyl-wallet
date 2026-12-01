"""Payment request links (what the QR code carries when an amount / note is set).

BTC / LTC   BIP21        bitcoin:<addr>?amount=0.0015&label=..&message=..   (litecoin: for LTC)
ETH         EIP-681      ethereum:<addr>@<chainId>?value=<wei>
USDC-ETH    EIP-681      ethereum:<usdc contract>@<chainId>/transfer?address=<addr>&uint256=<units>
SOL         Solana Pay   solana:<addr>?amount=1.5&label=..&message=..
USDC-SOL    Solana Pay   solana:<addr>?amount=12.5&spl-token=<mint>&label=..&message=..

EIP-681 has no field for a note, so for Ethereum the note is only shown on screen.
"""
from decimal import Decimal
from urllib.parse import quote

from .derive import chain_of
from .net import USDC
from .store import DECIMALS

CHAIN_IDS = {"main": 1, "test": 11155111}


def decimal_str(asset, units):
    """Exact decimal text of base units, no exponent, no trailing zeros: 150000 sat -> '0.0015'."""
    d = (Decimal(units) / (Decimal(10) ** DECIMALS[asset])).normalize()
    t = format(d, "f")
    return t


def _q(text):
    return quote(text, safe="")


def uri(asset, network, address, amount=None, note="", label="Methyl Wallet"):
    """amount: integer base units or None (= any amount)."""
    chain = chain_of(asset)
    if chain in ("BTC", "LTC"):
        params = []
        if amount:
            params.append("amount=" + decimal_str(asset, amount))
        if label:
            params.append("label=" + _q(label))
        if note:
            params.append("message=" + _q(note))
        scheme = "bitcoin" if chain == "BTC" else "litecoin"
        return f"{scheme}:{address}" + ("?" + "&".join(params) if params else "")
    if chain == "ETH":
        cid = CHAIN_IDS[network]
        if asset == "ETH":
            return f"ethereum:{address}@{cid}" + (f"?value={amount}" if amount else "")
        token = USDC[network]["ETH"]
        return f"ethereum:{token}@{cid}/transfer?address={address}" + (f"&uint256={amount}" if amount else "")
    if chain == "SOL":
        params = []
        if amount:
            params.append("amount=" + decimal_str(asset, amount))
        if asset == "USDC-SOL":
            params.append("spl-token=" + USDC[network]["SOL"])
        if label:
            params.append("label=" + _q(label))
        if note:
            params.append("message=" + _q(note))
        return f"solana:{address}" + ("?" + "&".join(params) if params else "")
    raise ValueError(asset)


def note_in_qr(asset):
    return chain_of(asset) != "ETH"
