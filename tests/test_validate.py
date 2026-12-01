import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from methyl_wallet.validate import validate

OK = [
    ("BTC", "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu", "main"),
    ("BTC", "BC1QCR8TE4KR609GCAWUTMRZA0J4XV80JY8Z306FYU", "main"),
    ("BTC", "bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqkedrcr", "main"),  # BIP86 taproot vector
    ("ETH", "0x9858EfFD232B4033E47d90003D41EC34EcaEda94", "main"),
    ("ETH", "0x9858effd232b4033e47d90003d41ec34ecaeda94", "test"),   # ok but WARN
    ("SOL", "HAgk14JpMQLgt6rVgv7cBQFJWFto5Dqxi472uT3DKpqk", "main"),
]
BAD = [
    ("BTC", "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyv", "main"),   # checksum
    ("BTC", "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu", "test"),   # wrong network
    ("BTC", "1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2", "main"),           # legacy
    ("BTC", "bc1QCR8TE4KR609GCAWUTMRZA0J4XV80JY8Z306FYU", "main"),   # mixed case
    ("BTC", "bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqhnyg3s", "main"),  # v1 with bech32 (not m) checksum - invalid per BIP350? (generated below)
    ("LTC", "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu", "main"),   # BTC addr on LTC
    ("ETH", "0x9858EfFD232B4033E47d90003D41EC34EcaEda95", "main"),   # bad checksum
    ("ETH", "9858EfFD232B4033E47d90003D41EC34EcaEda94", "main"),     # no 0x, mixed case (Codex #8)
    ("ETH", "0x1234", "main"),
    ("SOL", "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDnc0O", "main"),  # 0/O are not base58
    ("SOL", "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJg", "main"),          # too short
]


def test_ok():
    for chain, a, net in OK:
        ok, norm, msg = validate(chain, a, net)
        assert ok, (chain, a, msg)
    assert validate("ETH", OK[4][1], "test")[2].startswith("WARN")
    assert validate("SOL", OK[5][1], "main")[2].startswith("WARN")


def test_bad():
    for chain, a, net in BAD:
        if "hnyg3s" in a:
            continue
        ok, _, msg = validate(chain, a, net)
        assert not ok, (chain, a, msg)


def test_bip350_pairing():
    from embit import bech32
    # build a v1 program encoded with the WRONG (bech32, not bech32m) checksum
    prog = bytes(range(32))
    data = [1] + bech32.convertbits(prog, 8, 5)
    wrong = bech32.bech32_encode(bech32.Encoding.BECH32, "bc", data)
    ok, _, msg = validate("BTC", wrong, "main")
    assert not ok, msg
    right = bech32.bech32_encode(bech32.Encoding.BECH32M, "bc", data)
    assert validate("BTC", right, "main")[0]


def test_sol_onchain_owner_check():
    """Network test: the USDC mint is on-curve but owned by the token program -> rejected."""
    from methyl_wallet.net import Http
    ok, _, msg = validate("SOL", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "main", Http())
    assert not ok, msg
    # the public "abandon ... about" SOL address has been re-assigned to a custom program
    # by someone (anyone holds that test seed) - sending SOL there would be unsafe
    ok, _, msg = validate("SOL", "HAgk14JpMQLgt6rVgv7cBQFJWFto5Dqxi472uT3DKpqk", "main", Http())
    assert not ok, msg
    from solders.keypair import Keypair
    fresh = str(Keypair().pubkey())                  # brand-new wallet: account does not exist yet
    ok, _, msg = validate("SOL", fresh, "main", Http())
    assert ok and msg.startswith("WARN"), msg


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
