import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from methyl_wallet import vault

WORDS = "abandon " * 11 + "about"
PW = "correct horse battery"


def _path():
    return os.path.join(tempfile.mkdtemp(), "vault.json")


def _expect(exc, fn, *a):
    try:
        fn(*a)
    except exc:
        return
    raise AssertionError(f"expected {exc.__name__}")


def test_roundtrip_and_wrong_password():
    p = _path()
    vault.create(p, WORDS, PW)
    assert vault.unlock(p, PW) == WORDS
    _expect(vault.WrongPassword, vault.unlock, p, "wrong password!!")
    assert WORDS not in open(p).read()
    doc = json.load(open(p))
    assert doc["payload"] == "bip39-mnemonic" and doc["language"] == "english"


def test_header_tamper_detected():
    p = _path()
    vault.create(p, WORDS, PW)
    doc = json.load(open(p))
    doc["kdf"]["n"] = 2 ** 16                      # in range, but authenticated -> must fail
    open(p, "w").write(json.dumps(doc))
    _expect(vault.WrongPassword, vault.unlock, p, PW)


def test_hostile_kdf_params_rejected_before_kdf():
    p = _path()
    vault.create(p, WORDS, PW)
    for field, val in (("n", 2 ** 30), ("n", 1000), ("r", 64), ("p", 1000)):
        doc = json.load(open(p))
        doc["kdf"][field] = val
        q = _path()
        open(q, "w").write(json.dumps(doc))
        t = time.time()
        _expect(vault.VaultError, vault.unlock, q, PW)
        assert time.time() - t < 0.5, f"{field}={val} was not rejected up front"
    for field, val in (("nonce", "AAAA"), ("ciphertext", "!!notb64")):
        doc = json.load(open(p))
        doc[field] = val
        q = _path()
        open(q, "w").write(json.dumps(doc))
        _expect(vault.VaultError, vault.unlock, q, PW)


def test_no_overwrite_and_short_password():
    p = _path()
    vault.create(p, WORDS, PW)
    _expect(vault.VaultError, vault.create, p, WORDS, "another long pw")
    _expect(vault.VaultError, vault.create, _path(), WORDS, "short")
    assert vault.unlock(p, PW) == WORDS


def test_change_password_atomic():
    p = _path()
    vault.create(p, WORDS, PW)
    vault.change_password(p, PW, "new long password")
    assert vault.unlock(p, "new long password") == WORDS
    _expect(vault.WrongPassword, vault.unlock, p, PW)
    leftovers = [f for f in os.listdir(os.path.dirname(p)) if f != "vault.json"]
    assert not leftovers, leftovers
    _expect(vault.WrongPassword, vault.change_password, p, "bad old password", "x" * 12)
    assert vault.unlock(p, "new long password") == WORDS


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
