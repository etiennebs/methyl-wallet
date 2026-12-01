"""Encrypted seed vault: scrypt + AES-256-GCM, atomic writes.

File format (JSON):
  {"version": 1, "payload": "bip39-mnemonic", "language": "english",
   "kdf": {"name": "scrypt", "salt": b64(16), "n": 131072, "r": 8, "p": 1},
   "nonce": b64(12), "ciphertext": b64}
The plaintext is the English BIP39 mnemonic (UTF-8). The BIP39 passphrase is
always empty; the vault password never enters BIP39 derivation.
The header is bound to the ciphertext as AES-GCM associated data. KDF
parameters and field lengths are bounds-checked BEFORE the KDF runs, so a
damaged or hostile file cannot make unlock allocate huge memory.

Limits (documented, not hidden): Python cannot guarantee that strings/bytes
holding the mnemonic or seed are wiped from memory; Windows paging,
hibernation and crash dumps may contain them while the wallet is unlocked.
"""
import base64
import binascii
import json
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

VERSION = 1
KDF_N, KDF_R, KDF_P = 2 ** 17, 8, 1
N_MIN, N_MAX = 2 ** 15, 2 ** 20
MIN_PASSWORD_LEN = 10
MAX_CIPHERTEXT = 4096


class VaultError(Exception):
    pass


class WrongPassword(VaultError):
    pass


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _unb64(s, expect_len=None, what="field"):
    try:
        b = base64.b64decode(s.encode(), validate=True)
    except (binascii.Error, AttributeError, ValueError):
        raise VaultError(f"vault file is damaged ({what})") from None
    if expect_len is not None and len(b) != expect_len:
        raise VaultError(f"vault file is damaged ({what} length)")
    return b


def _kdf(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(password.encode("utf-8"))


def _aad(header: dict) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode()


def _header(salt: bytes) -> dict:
    return {"version": VERSION, "payload": "bip39-mnemonic", "language": "english",
            "kdf": {"name": "scrypt", "salt": _b64(salt), "n": KDF_N, "r": KDF_R, "p": KDF_P}}


def _write_file(path, data, overwrite):
    """Write to a temp file, fsync, then rename. overwrite=False never replaces an existing file."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp-{secrets.token_hex(4)}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        if overwrite:
            os.replace(tmp, path)
        elif os.name == "nt":
            os.rename(tmp, path)          # Windows: fails if path exists -> never overwrites
        else:
            os.link(tmp, path)            # POSIX: hard link fails if path exists
            os.remove(tmp)
    except FileExistsError:
        os.remove(tmp)
        raise VaultError("a vault already exists here - refusing to overwrite it") from None


def atomic_write(path: str, data: str) -> None:
    _write_file(path, data, overwrite=True)


def exists(path: str) -> bool:
    return os.path.isfile(path)


def _encrypt(mnemonic: str, password: str) -> str:
    if len(password) < MIN_PASSWORD_LEN:
        raise VaultError(f"password must be at least {MIN_PASSWORD_LEN} characters")
    salt = secrets.token_bytes(16)
    header = _header(salt)
    key = _kdf(password, salt, KDF_N, KDF_R, KDF_P)
    nonce = secrets.token_bytes(12)                      # fresh nonce for every encryption
    ct = AESGCM(key).encrypt(nonce, mnemonic.encode("utf-8"), _aad(header))
    return json.dumps({**header, "nonce": _b64(nonce), "ciphertext": _b64(ct)}, indent=2)


def _decrypt(doc: dict, password: str) -> str:
    try:
        kdf = doc["kdf"]
        header = {"version": doc["version"], "payload": doc["payload"], "language": doc["language"], "kdf": kdf}
        if doc["version"] != VERSION or doc["payload"] != "bip39-mnemonic" or kdf.get("name") != "scrypt":
            raise VaultError("unsupported vault format")
        n, r, p = kdf["n"], kdf["r"], kdf["p"]
        if not (isinstance(n, int) and N_MIN <= n <= N_MAX and n & (n - 1) == 0 and r == 8
                and isinstance(p, int) and 1 <= p <= 4):
            raise VaultError("vault file is damaged (KDF parameters out of range)")
        salt = _unb64(kdf["salt"], 16, "salt")
        nonce = _unb64(doc["nonce"], 12, "nonce")
        ct = _unb64(doc["ciphertext"], None, "ciphertext")
        if not 16 < len(ct) <= MAX_CIPHERTEXT:
            raise VaultError("vault file is damaged (ciphertext length)")
    except (KeyError, TypeError, AttributeError):
        raise VaultError("vault file is damaged (missing fields)") from None
    try:
        pt = AESGCM(_kdf(password, salt, n, r, p)).decrypt(nonce, ct, _aad(header))
    except InvalidTag:
        raise WrongPassword("wrong password, or the vault file was modified") from None
    return pt.decode("utf-8")


def create(path: str, mnemonic: str, password: str) -> None:
    if exists(path):
        raise VaultError("a vault already exists here - refusing to overwrite it")
    _write_file(path, _encrypt(mnemonic, password), overwrite=False)


def unlock(path: str, password: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise VaultError(f"cannot read vault: {e}") from None
    return _decrypt(doc, password)


def change_password(path: str, old: str, new: str) -> None:
    """New vault is written + verified in a temp file, then atomically replaces the old one.
    At every instant exactly one complete vault exists at `path`."""
    mnemonic = unlock(path, old)
    data = _encrypt(mnemonic, new)
    if _decrypt(json.loads(data), new) != mnemonic:       # verify before replacing
        raise VaultError("re-encryption check failed - vault left unchanged")
    _write_file(path, data, overwrite=True)
