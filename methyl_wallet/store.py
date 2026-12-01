"""Wallet data (no secrets): settings, generated addresses, transaction log.

One file per network: data/<test|main>/wallet.json, written atomically, guarded
by an inter-process lock (only one running Methyl Wallet per network).

Integrity seal: everything that decides WHERE money goes (forward policy,
per-address forward targets, the address list itself) is authenticated with
HMAC-SHA256 keyed from the seed (HKDF, bound to the network). It can only be
re-sealed while unlocked. A broken or missing seal disables auto-forward until
the user reviews and re-approves. Amounts are integer base units (sats,
litoshi, wei, lamports, USDC micro-units) - floats only for display.
"""
import hashlib
import hmac
from decimal import Decimal, InvalidOperation
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Optional

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .derive import ASSETS, CHAINS, FIRST_RECEIVE_INDEX
from .vault import atomic_write

DECIMALS = {"BTC": 8, "LTC": 8, "ETH": 18, "USDC-ETH": 6, "SOL": 9, "USDC-SOL": 6}
POLICY_KEYS = ("autoforward", "default_forward", "min_conf", "fee_cap_pct")
GAP_LIMIT = 20

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class StoreLocked(Exception):
    pass


@dataclass
class AddressRec:
    asset: str                  # BTC, LTC, ETH, USDC-ETH, SOL, USDC-SOL
    chain: str                  # BTC, LTC, ETH, SOL
    index: int
    address: str
    path: str
    created: float
    label: str = ""
    status: str = "fresh"       # fresh | paid | forwarded | empty
    # None = use the default from settings, "" = forwarding OFF for this address
    forward_to: Optional[str] = None
    received: int = 0           # total received, integer base units
    branch: int = 0             # 0 = receive, 1 = change (BTC/LTC)


@dataclass
class TxRec:
    asset: str
    txid: str
    direction: str              # in | out
    address: str                # our address involved
    amount: int                 # integer base units
    fee: Optional[int] = None
    fee_asset: Optional[str] = None
    counterparty: list = field(default_factory=list)
    block: Optional[int] = None
    block_hash: Optional[str] = None
    time: Optional[float] = None
    confirmations: int = 0
    status: str = "pending"     # pending | confirmed | failed | orphaned
    fiat_eur: Optional[float] = None
    fiat_usd: Optional[float] = None
    fiat_source: str = ""
    note: str = ""


@dataclass
class PlanRec:
    """A durable outgoing transaction (Codex R2): persisted with its exact signed bytes
    BEFORE broadcast. States: signed -> broadcast -> confirmed, or failed / dropped.
    Inputs of signed/broadcast plans are reserved; nothing else may spend them."""
    id: str
    asset: str
    chain: str
    kind: str                   # send | forward
    inputs: list                # [{txid, vout, value, address, index, branch}]
    outputs: list               # [{address, value, change}]
    fee: int
    feerate: float
    vsize: int
    raw_hex: str
    txid: str
    state: str = "signed"
    created: float = 0.0
    updated: float = 0.0
    attempts: int = 0
    error: str = ""
    source: str = ""            # forward: the receive address being swept
    block: Optional[int] = None
    block_hash: Optional[str] = None
    meta: dict = field(default_factory=dict)   # chain specifics: SOL last_valid_height, ETH nonce, ...


LIVE_PLAN_STATES = ("signed", "broadcast", "blocked")  # in flight (blocked = stuck, needs the user)
RESERVING_STATES = ("draft", "signed", "broadcast", "blocked")   # inputs may not be used by anything else
# "draft" = signed + saved, waiting for the user to type SEND. Never broadcast automatically.


def default_settings():
    return {
        "autoforward": False,
        "default_forward": {a: None for a in ASSETS},
        "min_conf": {"BTC": 1, "LTC": 2, "ETH": 12, "SOL": 1},
        "fee_cap_pct": 10.0,
        "fee_cap_abs": {"BTC": 50_000, "LTC": 2_000_000,     # absolute per-tx fee cap, base units
                        "ETH": 3_000_000_000_000_000, "SOL": 10_000_000},
        "proxy": None,                     # e.g. "socks5h://127.0.0.1:9050" for Tor
        "auto_lock_min": 10,
    }


def to_units(asset, x) -> int:
    """Exact conversion of a decimal amount (str/int/float) to integer base units.
    Rejects more precision than the asset has."""
    try:
        d = Decimal(str(x))
    except InvalidOperation:
        raise ValueError(f"not a number: {x!r}") from None
    units = d.scaleb(DECIMALS[asset])
    if units != units.to_integral_value():
        raise ValueError(f"{asset} has only {DECIMALS[asset]} decimals")
    return int(units)


def from_units(asset, n) -> Optional[float]:
    return None if n is None else n / 10 ** DECIMALS[asset]


def seal_key(seed: bytes, network: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"methyl-wallet",
                info=b"store-seal/v1/" + network.encode()).derive(seed)


class Store:
    def __init__(self, path: str, network: str):
        self.path = path
        self.network = network
        self.lock = threading.RLock()
        self.settings = default_settings()
        self.addresses: list[AddressRec] = []
        self.txs: list[TxRec] = []
        self.next_index = {c: FIRST_RECEIVE_INDEX for c in CHAINS}
        self.next_change = {"BTC": 0, "LTC": 0}
        self.plans: list[PlanRec] = []
        self.seal = None
        self.restore_pending = False   # True from "restore" until the restore scan finished
        self.cursors = {}              # chain scan positions (ETH: last scanned block), not sealed
        self.milestones = {}           # testnet checklist proofs, e.g. {"restore": timestamp}
        self.contacts = []             # address book: {"name", "chain", "address", "created"} (sealed)
        self._key = None               # sealing key - only while the data is approved
        self._pending_key = None       # unlocked, but data not approved yet: never re-seal
        self._lockfile = None
        self._acquire_process_lock()
        if os.path.isfile(path):
            self._load()

    # ---------------------------------------------------------- process lock
    def _acquire_process_lock(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        f = open(self.path + ".lock", "a+")
        try:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            raise StoreLocked("Methyl Wallet is already running for this network") from None
        self._lockfile = f

    def close(self):
        if self._lockfile:
            try:
                if os.name == "nt":
                    self._lockfile.seek(0)
                    msvcrt.locking(self._lockfile.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self._lockfile.close()
            self._lockfile = None

    # ---------------------------------------------------------- persistence
    def _load(self):
        with open(self.path, encoding="utf-8") as f:
            doc = json.load(f)
        s = default_settings()
        stored = doc.get("settings", {})
        for k, v in stored.items():               # nested defaults (e.g. a new chain's fee cap) survive
            s[k] = {**s[k], **v} if isinstance(s.get(k), dict) and isinstance(v, dict) else v
        self.settings = s
        recs = []
        for a in doc.get("addresses", []):
            if isinstance(a.get("received"), float):          # phase-1 beta stored floats
                a["received"] = to_units(a["asset"], a["received"])
            recs.append(AddressRec(**a))
        self.addresses = recs
        txs = []
        for t in doc.get("txs", []):
            for k in ("amount", "fee"):                       # phase-1 beta stored floats
                if isinstance(t.get(k), float):
                    t[k] = to_units(t.get("fee_asset") or t["asset"] if k == "fee" else t["asset"], t[k])
            txs.append(TxRec(**t))
        self.txs = txs
        self.next_index.update(doc.get("next_index", {}))
        self.next_change.update(doc.get("next_change", {}))
        self.plans = [PlanRec(**x) for x in doc.get("plans", [])]
        for pl in self.plans:                    # a draft from a crashed session was never confirmed
            if pl.state == "draft":
                pl.state, pl.error = "failed", "abandoned before the user confirmed it"
        self.restore_pending = bool(doc.get("restore_pending", False))
        self.cursors = dict(doc.get("cursors", {}))
        self.milestones = dict(doc.get("milestones", {}))
        self.contacts = list(doc.get("contacts", []))
        self.seal = doc.get("seal")

    def save(self):
        with self.lock:
            if self._key is not None:
                self.seal = self._compute_seal()
            doc = {
                "version": 2,
                "network": self.network,
                "settings": self.settings,
                "next_index": self.next_index,
                "addresses": [asdict(a) for a in self.addresses],
                "txs": [asdict(t) for t in self.txs],
                "plans": [asdict(x) for x in self.plans],
                "next_change": self.next_change,
                "restore_pending": self.restore_pending,
                "cursors": self.cursors,
                "milestones": self.milestones,
                "contacts": self.contacts,
                "seal": self.seal,
            }
            atomic_write(self.path, json.dumps(doc, indent=2))

    # ---------------------------------------------------------- integrity seal
    def _sealed_content(self) -> bytes:
        content = {
            "network": self.network,
            "policy": {k: self.settings[k] for k in POLICY_KEYS},
            "addresses": sorted([a.asset, a.chain, a.index, a.branch, a.address, a.path, a.forward_to]
                                for a in self.addresses),
            "next_index": self.next_index,
            "next_change": self.next_change,
            "restore_pending": self.restore_pending,
            # outgoing transactions: a tampered state (e.g. cancelled -> signed) breaks the seal (Codex P2 #1)
            "plans": sorted([x.id, x.state, x.kind, x.txid, hashlib.sha256(x.raw_hex.encode()).hexdigest(),
                             [[o["address"], o["value"]] for o in x.outputs]] for x in self.plans),
        }
        if self.contacts:          # address book: a swapped saved address breaks the seal (absent when empty,
            content["contacts"] = sorted([c["chain"], c["address"], c["name"]] for c in self.contacts)  # old seals stay valid)
        return json.dumps(content, sort_keys=True, separators=(",", ":")).encode()

    def _compute_seal(self) -> str:
        return hmac.new(self._key, self._sealed_content(), hashlib.sha256).hexdigest()

    def attach_key(self, key: bytes) -> bool:
        """Called on unlock. Returns True if the stored seal is valid (or the store is brand new).
        A broken/missing seal is NEVER refreshed by ordinary saves: the key is parked until
        the user reviews and calls approve_and_seal() (Codex re-review)."""
        with self.lock:
            self._key = self._pending_key = None
            fresh = (self.seal is None and not self.addresses
                     and not any(self.settings["default_forward"].values()))
            if fresh:
                self._key = key
                self.save()                                   # brand-new store: seal it
                return True
            self._key = key                                   # temporarily, to compute
            ok = self.seal is not None and hmac.compare_digest(self.seal, self._compute_seal())
            if not ok:
                self._key, self._pending_key = None, key
            return ok

    def approve_and_seal(self):
        with self.lock:
            key = self._key or self._pending_key
            if key is None:
                raise PermissionError("unlock first")
            self._key, self._pending_key = key, None
            self.save()

    def detach_key(self):
        self._key = self._pending_key = None

    @property
    def unlocked(self):
        return self._key is not None or self._pending_key is not None

    @property
    def approved(self):
        return self._key is not None

    def add_contact(self, name, chain, address):
        with self.lock:
            if not self.unlocked:
                raise PermissionError("wallet is locked")
            name = name.strip()[:40]
            if any(c["chain"] == chain and c["address"] == address for c in self.contacts):
                raise ValueError("this address is already in the address book")
            if any(c["name"].lower() == name.lower() and c["chain"] == chain for c in self.contacts):
                raise ValueError("a contact with this name already exists for this chain")
            self.contacts.append({"name": name, "chain": chain, "address": address, "created": time.time()})
            self.save()

    def remove_contact(self, chain, address):
        with self.lock:
            if not self.unlocked:
                raise PermissionError("wallet is locked")
            self.contacts = [c for c in self.contacts if not (c["chain"] == chain and c["address"] == address)]
            self.save()

    def contacts_for(self, chain):
        with self.lock:
            return sorted((c for c in self.contacts if c["chain"] == chain), key=lambda c: c["name"].lower())

    def contact_name(self, address):
        with self.lock:
            return next((c["name"] for c in self.contacts if c["address"].lower() == (address or "").lower()), None)

    def set_policy(self, key, value):
        """Change a policy setting (forward targets, autoforward, ...). Only while unlocked."""
        with self.lock:
            if not self.unlocked:
                raise PermissionError("wallet is locked")
            self.settings[key] = value
            self.save()

    # ---------------------------------------------------------- addresses
    def reserve_index(self, chain: str) -> int:
        """Hand out the next never-used index for a chain (persisted before it is shown)."""
        with self.lock:
            if not self.unlocked:
                raise PermissionError("wallet is locked")
            if self.restore_pending:
                raise PermissionError("finish the restore scan first (it prevents address reuse)")
            i = self.next_index[chain]
            self.next_index[chain] = i + 1
            self.save()
            return i

    def reserve_change_index(self, chain: str) -> int:
        with self.lock:
            if not self.unlocked:
                raise PermissionError("wallet is locked")
            i = self.next_change[chain]
            self.next_change[chain] = i + 1
            self.save()
            return i

    # ---------------------------------------------------------- plans
    @staticmethod
    def _reservations(plan: "PlanRec") -> set:
        """UTXO chains reserve outpoints. SOL reserves (address, asset). ETH reserves the address
        itself: ETH and USDC sends from one address share its nonce, so only one may be in flight."""
        return {(i["txid"], i["vout"]) if "txid" in i else
                ("account", i["address"], plan.asset if plan.chain == "SOL" else "nonce")
                for i in plan.inputs}

    def reserved_outpoints(self, chain: str) -> set:
        with self.lock:
            return {r for p in self.plans if p.chain == chain and p.state in RESERVING_STATES
                    for r in self._reservations(p)}

    def add_plan(self, plan: "PlanRec"):
        with self.lock:
            clash = self.reserved_outpoints(plan.chain) & self._reservations(plan)
            if clash:
                raise ValueError("inputs already reserved by another pending transaction")
            self.plans.append(plan)
            self.save()                      # durable BEFORE any broadcast

    def update_plan(self, plan: "PlanRec", **changes):
        with self.lock:
            for k, v in changes.items():
                setattr(plan, k, v)
            plan.updated = time.time()
            self.save()

    def live_plans(self, chain=None):
        with self.lock:
            return [p for p in self.plans if p.state in LIVE_PLAN_STATES and (chain is None or p.chain == chain)]

    def unused_tail(self, chain: str) -> int:
        """How many issued addresses at the top of this chain's index range never received anything."""
        with self.lock:
            used = [a.index for a in self.addresses
                    if a.chain == chain and a.branch == 0 and (a.received > 0 or a.status != "fresh")]
            top = max(used) if used else FIRST_RECEIVE_INDEX - 1
            return self.next_index[chain] - 1 - top

    def add_address(self, rec: AddressRec):
        with self.lock:
            if any(a.address == rec.address and a.asset == rec.asset for a in self.addresses):
                raise ValueError("address already in the wallet")
            self.addresses.append(rec)
            self.save()

    def update_address(self, rec: AddressRec, **changes):
        with self.lock:
            for k, v in changes.items():
                setattr(rec, k, v)
            self.save()

    def addresses_for(self, asset: Optional[str] = None):
        with self.lock:
            return [a for a in self.addresses if asset is None or a.asset == asset]

    def find_address(self, address: str, asset: Optional[str] = None):
        with self.lock:
            for a in self.addresses:
                if a.address.lower() == address.lower() and (asset is None or a.asset == asset):
                    return a
        return None

    def forward_target(self, rec: AddressRec) -> Optional[str]:
        if rec.forward_to == "":
            return None                                       # explicitly off
        if rec.forward_to is not None:
            return rec.forward_to
        return self.settings["default_forward"].get(rec.asset)

    # ---------------------------------------------------------- transactions
    def upsert_tx(self, tx: TxRec) -> bool:
        """Insert or update; returns True if it is new."""
        with self.lock:
            for i, t in enumerate(self.txs):
                if (t.asset, t.txid, t.direction, t.address) == (tx.asset, tx.txid, tx.direction, tx.address):
                    self.txs[i] = tx
                    self.save()
                    return False
            self.txs.append(tx)
            self.save()
            return True


def now() -> float:
    return time.time()
