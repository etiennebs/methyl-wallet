import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from methyl_wallet.derive import derive, seed_from_mnemonic
from methyl_wallet.store import AddressRec, Store, StoreLocked, seal_key

SEED = seed_from_mnemonic("abandon " * 11 + "about")
KEY = seal_key(SEED, "test")


def _new():
    p = os.path.join(tempfile.mkdtemp(), "wallet.json")
    s = Store(p, "test")
    assert s.attach_key(KEY)
    return s, p


def _rec(s, asset="BTC", chain="BTC"):
    i = s.reserve_index(chain)
    k = derive(SEED, chain, i, True)
    r = AddressRec(asset=asset, chain=chain, index=i, address=k.address, path=k.path, created=0)
    s.add_address(r)
    return r


def test_seal_roundtrip_and_tamper():
    s, p = _new()
    _rec(s)
    s.set_policy("default_forward", {**s.settings["default_forward"], "BTC": "tb1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"})
    s.close()
    s2 = Store(p, "test")
    assert s2.attach_key(KEY)
    s2.close()
    doc = json.load(open(p))
    doc["settings"]["default_forward"]["BTC"] = "tb1qattackerattackerattackerattackerxxxxxx"
    open(p, "w").write(json.dumps(doc))
    s3 = Store(p, "test")
    assert not s3.attach_key(KEY), "tampered forward target must break the seal"
    s3.close()
    doc["addresses"][0]["address"] = "tb1qswapped"
    open(p, "w").write(json.dumps(doc))
    s4 = Store(p, "test")
    assert not s4.attach_key(KEY)
    assert not s4.attach_key(seal_key(SEED, "main")), "seal is bound to the network"
    s4.close()


def test_policy_needs_unlock():
    s, p = _new()
    s.detach_key()
    for fn in (lambda: s.set_policy("autoforward", True), lambda: s.reserve_index("BTC")):
        try:
            fn()
            raise AssertionError("must refuse while locked")
        except PermissionError:
            pass
    s.close()


def test_forward_off_is_respected():
    s, p = _new()
    r = _rec(s)
    s.set_policy("default_forward", {**s.settings["default_forward"], "BTC": "tb1qdefault"})
    assert s.forward_target(r) == "tb1qdefault"
    s.update_address(r, forward_to="")
    assert s.forward_target(r) is None, "explicit OFF must not fall back to the default"
    s.update_address(r, forward_to="tb1qother")
    assert s.forward_target(r) == "tb1qother"
    s.close()


def test_single_instance_lock():
    s, p = _new()
    try:
        Store(p, "test")
        raise AssertionError("second instance must be refused")
    except StoreLocked:
        pass
    s.close()
    Store(p, "test").close()          # free again after close


def test_unused_tail():
    s, p = _new()
    recs = [_rec(s) for _ in range(5)]
    assert s.unused_tail("BTC") == 5
    s.update_address(recs[2], status="paid", received=1000)
    assert s.unused_tail("BTC") == 2
    s.close()


def test_unapproved_data_is_never_resealed():
    """Codex re-review: ordinary saves must not bless tampered data."""
    s, p = _new()
    _rec(s)
    s.close()
    doc = json.load(open(p))
    doc["settings"]["default_forward"]["BTC"] = "tb1qattacker"
    open(p, "w").write(json.dumps(doc))
    s2 = Store(p, "test")
    assert not s2.attach_key(KEY)
    assert s2.unlocked and not s2.approved
    s2.update_address(s2.addresses[0], label="harmless edit", status="paid")   # ordinary save
    s2.close()
    s3 = Store(p, "test")
    assert not s3.attach_key(KEY), "an ordinary save re-sealed tampered data!"
    s3.approve_and_seal()
    s3.close()
    s4 = Store(p, "test")
    assert s4.attach_key(KEY)
    s4.close()


def test_restore_pending_blocks_issuing():
    s, p = _new()
    with s.lock:
        s.restore_pending = True
        s.save()
    s.close()
    s2 = Store(p, "test")
    assert s2.attach_key(KEY) and s2.restore_pending
    try:
        s2.reserve_index("BTC")
        raise AssertionError("must block while the restore scan is unfinished")
    except PermissionError:
        pass
    s2.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
