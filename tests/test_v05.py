"""0.5: address book, payment requests, notifications, CSV export, updates, molecule panel, rattle."""
import csv
import hashlib
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_AUDIODRIVER"] = "dummy"

import pytest  # noqa: E402

from methyl_wallet import app as A  # noqa: E402
from methyl_wallet import derive, export, gui, payreq, sound, updater  # noqa: E402
from methyl_wallet.store import PlanRec, Store, TxRec, seal_key  # noqa: E402

OTHER = derive.seed_from_mnemonic("legal winner thank year wave sausage worth useful legal winner thank yellow")
BTC_T = derive.derive(OTHER, "BTC", 0, True).address
SOL_T = derive.derive(OTHER, "SOL", 0, True).address
ETH_T = derive.derive(OTHER, "ETH", 0, True).address


@pytest.fixture
def app(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setattr(A, "DATA", d)
    monkeypatch.setattr(A, "CONFIG", os.path.join(d, "config.json"))
    a = A.App()
    a.http = None                                    # nothing in here may touch the network
    a.win = gui.Window(size=(1280, 720), headless=True)
    a.unlocked(derive.new_mnemonic())
    yield a
    a.store.close()


# ------------------------------------------------------------------ address book
def test_contacts_sealed_and_old_seals_stay_valid(app):
    s = app.store
    seal_before = s.seal
    s.save()
    assert s.seal == seal_before                     # empty book: content unchanged, old seals valid
    s.add_contact("Kraken", "BTC", BTC_T)
    with pytest.raises(ValueError):
        s.add_contact("Kraken again", "BTC", BTC_T)
    assert s.contact_name(BTC_T) == "Kraken" and [c["name"] for c in s.contacts_for("BTC")] == ["Kraken"]
    path, key = s.path, seal_key(app.seed, "test")
    s.close()
    doc = json.load(open(path))
    doc["contacts"][0]["address"] = SOL_T             # someone swaps a saved address on disk
    json.dump(doc, open(path, "w"))
    s2 = Store(path, "test")
    assert s2.attach_key(key) is False               # broken seal -> integrity review
    s2.close()
    app.store = Store(path, "test")                  # (fixture teardown)


def test_tab_picks_from_address_book_and_usdc_destination_regression(app):
    app.store.add_contact("Phantom", "SOL", SOL_T)
    from methyl_wallet import ui_send
    flow = ui_send.SendFlow(app, "USDC-SOL")
    app.engines["SOL"].balances[("USDC-SOL", "x")] = 5_000_000
    flow.ask_dest()
    pr = app.screen
    assert isinstance(pr, A.Prompt) and pr.picks == [("Phantom", SOL_T)]
    pr.key("tab")
    assert isinstance(app.screen, A.Menu)
    app.screen.key("enter")
    assert app.screen is pr and pr.text == SOL_T
    ok, val, msg = pr.validator(pr.text)              # 0.3/0.4 bug: USDC-SOL was "unknown chain"
    assert ok and val == SOL_T, msg
    app.redraw()


def test_address_book_screen_add_and_delete(app):
    app.goto(A.AddressBook())
    app.screen.key("n")
    app.screen.key("enter")                          # first chain = Bitcoin
    p = app.screen
    p.text = BTC_T
    p.key("enter")
    if "WARN" in (p.err or "") or app.screen is p:
        p.key("enter")
    app.screen.text = "cold storage"
    app.screen.key("enter")
    assert app.store.contact_name(BTC_T) == "cold storage"
    ab = A.AddressBook()
    app.goto(ab)
    app.redraw()
    ab.key("d")
    ab.key("y")
    assert not app.store.contacts


# ------------------------------------------------------------------ payment requests
def test_payment_uris():
    assert payreq.uri("BTC", "test", "tb1qx", 150_000, "invoice 42") == \
        "bitcoin:tb1qx?amount=0.0015&label=Methyl%20Wallet&message=invoice%2042"
    assert payreq.uri("LTC", "main", "ltc1qx") == "litecoin:ltc1qx?label=Methyl%20Wallet"
    assert payreq.uri("ETH", "test", "0xAb", 10 ** 16) == "ethereum:0xAb@11155111?value=10000000000000000"
    assert payreq.uri("USDC-ETH", "main", "0xAb", 12_500_000) == \
        "ethereum:0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48@1/transfer?address=0xAb&uint256=12500000"
    u = payreq.uri("USDC-SOL", "main", "Abc", 12_500_000, "a&b")
    assert u.startswith("solana:Abc?amount=12.5&spl-token=EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
    assert u.endswith("message=a%26b")
    assert payreq.decimal_str("SOL", 1) == "0.000000001" and payreq.decimal_str("BTC", 10 ** 8) == "1"


def test_request_screen_qr_carries_the_uri(app):
    A.ReceivePick().create("BTC", "", None)
    scr = app.screen
    scr.key("p")
    app.screen.text = "0.0015"
    app.screen.key("enter")
    app.screen.text = "invoice 42"
    app.screen.key("enter")
    assert app.screen is scr and scr.request[1] == 150_000
    assert scr.rec.label == "invoice 42"
    zx = pytest.importorskip("zxingcpp")
    from PIL import Image
    app.redraw()
    path = os.path.join(tempfile.mkdtemp(), "r.png")
    app.win.screenshot(path)
    assert [b.text for b in zx.read_barcodes(Image.open(path))] == [scr.request[0]]
    scr.key("esc")
    assert scr.request is None and app.screen is scr


# ------------------------------------------------------------------ notifications
class FakeNotifier:
    def __init__(self):
        self.sent = []

    def show(self, title, text, window=None):
        self.sent.append((title, text))


def test_notifications_for_payment_and_forward(app):
    app.notifier = FakeNotifier()
    rec_tx = TxRec(asset="BTC", txid="t1", direction="in", address="tb1qx", amount=150_000, status="pending",
                   fiat_eur=97.5)
    done_tx = TxRec(asset="ETH", txid="t2", direction="in", address="0xab", amount=10 ** 16, status="confirmed")
    app.notify_q.append(("in", rec_tx))
    p = PlanRec(id="p1", asset="SOL", chain="SOL", kind="forward", inputs=[], outputs=[
        {"address": SOL_T, "value": 10 ** 9, "change": False}], fee=5000, feerate=0, vsize=0, raw_hex="", txid="s",
        state="confirmed")
    app.store.add_contact("Phantom", "SOL", SOL_T)
    app.notify_q.append(("fwd", p))
    app.notify_q.append(("in", done_tx))
    app.flush_notifications()
    t, x = app.notifier.sent[0]
    assert t == "+0.00150000 BTC incoming" and x.startswith("not final yet") and "€97.50" in x   # pending: tell now
    assert app.notifier.sent[1] == ("Forwarded 1.000000 SOL", "to Phantom  ·  confirmed")
    assert app.notifier.sent[2][0] == "+0.010000 ETH received"
    assert len(app.notices) == 2                      # in-window notices (newest two)
    cv = app.redraw()
    assert "+0.010000 ETH received" in "\n".join("".join(r) for r in cv.ch)


def test_notifier_disabled_and_offline_safe():
    from methyl_wallet.notify import Notifier
    n = Notifier(None, enabled=False)
    assert n.show("a", "b") is False and n.sent == []
    n = Notifier(None, enabled=True)
    n.show("a", "b")                                  # no hwnd, maybe no notify-send: must not raise
    assert n.sent == [("a", "b")]
    n.close()


# ------------------------------------------------------------------ CSV export
class FakeResp:
    def __init__(self, doc):
        self.doc = doc

    def json(self):
        return self.doc


class FakeHttp:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, **kw):
        self.calls.append((url, params))
        return FakeResp({"market_data": {"current_price": {"eur": 50_000.0}}})


def test_csv_export_values_at_the_time(app):
    s = app.store
    t0 = time.time() - 86400 * 30
    stamp = "CoinGecko " + time.strftime("%Y-%m-%d %H:%M", time.localtime(t0 + 60))
    s.txs.append(TxRec(asset="BTC", txid="a", direction="in", address="tb1qx", amount=10 ** 7, time=t0,
                       status="confirmed", fiat_eur=6000.0, fiat_source=stamp, fee=141, fee_asset="BTC"))
    s.txs.append(TxRec(asset="BTC", txid="b", direction="out", address="tb1qx", amount=5 * 10 ** 6,
                       time=t0 - 86400 * 60, status="confirmed", fiat_eur=1.0,
                       fiat_source="CoinGecko 2020-01-01 00:00", counterparty=[BTC_T]))
    s.add_contact("Kraken", "BTC", BTC_T)
    http = FakeHttp()
    d = tempfile.mkdtemp()
    path, n = export.export(s, "test", http, d, out_dir=d)
    assert n == 2 and os.path.basename(path).startswith("methyl-wallet-testnet-transactions-")
    raw = open(path, "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf")             # BOM for Excel
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    assert [r["txid"] for r in rows] == ["b", "a"]     # oldest first
    assert rows[1]["eur_value"] == "6000.00" and rows[1]["eur_source"].startswith("price at receipt")
    assert rows[0]["eur_value"] == "2500.00" and "daily rate" in rows[0]["eur_source"]
    assert rows[0]["counterparty_name"] == "Kraken" and rows[1]["fee"] == "0.00000141"
    assert "testnet" in rows[0]["eur_source"] and rows[0]["explorer"].startswith("https://mempool.space/testnet4/")
    assert len(http.calls) == 1
    export.export(s, "test", http, d, out_dir=d)        # daily rate cached on disk
    assert len(http.calls) == 1


# ------------------------------------------------------------------ updates
def test_version_compare_and_checksum_parsing():
    assert updater.newer("v0.5.1", "0.5.0") and not updater.newer("v0.5.0", "0.5.0")
    assert not updater.newer("v0.4.9", "0.5.0") and updater.newer("v1.0.0", "0.9.9")
    sums = "abc  other.zip\n" + "a" * 64 + "  MethylWallet-Setup-0.5.1.exe\n"
    assert updater.expected_hash(sums, "MethylWallet-Setup-0.5.1.exe") == "a" * 64
    assert updater.expected_hash(sums, "nope.exe") is None
    assert updater.install_mode() == "source"


class StreamResp:
    def __init__(self, data):
        self.data, self.headers, self.text = data, {"Content-Length": str(len(data))}, ""

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i:i + n]


class UpdHttp:
    def __init__(self, release, payload, sums):
        self.release, self.payload, self.sums = release, payload, sums
        self.s = self

    def get(self, url, headers=None, stream=False, timeout=None, **kw):
        if url == updater.API:
            return FakeResp(self.release)
        if url.endswith("SHA256SUMS.txt"):
            r = StreamResp(b"")
            r.text = self.sums
            return r
        return StreamResp(self.payload)


def test_update_check_and_verified_download(monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.5.0")
    payload = os.urandom(1000)
    good = hashlib.sha256(payload).hexdigest() + "  MethylWallet-Setup-0.6.0.exe\n"
    rel = {"tag_name": "v0.6.0", "html_url": "u", "body": "notes", "draft": False, "prerelease": False,
           "assets": [{"name": "MethylWallet-Setup-0.6.0.exe", "browser_download_url": "x/setup.exe"},
                      {"name": "SHA256SUMS.txt", "browser_download_url": "x/SHA256SUMS.txt"}]}
    info = updater.check(UpdHttp(rel, payload, good))
    assert info["version"] == "0.6.0" and info["setup"] == "x/setup.exe"
    path = updater.download(UpdHttp(rel, payload, good), info, folder=tempfile.mkdtemp())
    assert open(path, "rb").read() == payload
    bad = "0" * 64 + "  MethylWallet-Setup-0.6.0.exe\n"
    with pytest.raises(ValueError, match="checksum"):
        updater.download(UpdHttp(rel, payload, bad), info, folder=tempfile.mkdtemp())
    assert updater.check(UpdHttp({**rel, "tag_name": "v0.5.0"}, payload, good)) is None
    assert updater.check(UpdHttp({**rel, "prerelease": True}, payload, good)) is None


def test_update_screen_and_dashboard_notice(app):
    app.update = {"version": "9.9.9", "url": "u", "notes": "**new** things", "setup": None, "sums": None}
    app.goto(A.Dashboard())
    cv = app.redraw()
    assert "update 9.9.9 available" in "\n".join("".join(r) for r in cv.ch)
    app.goto(A.UpdateScreen())
    app.redraw()
    app.screen.key("i")
    assert "only the installed version" in app.screen.msg


# ------------------------------------------------------------------ molecule + rattle
def test_molecule_panel_switch(app):
    st = A.Settings()
    app.goto(st)
    st.sel = [i[0] for i in st.items].index("Dashboard panel")
    st.key("right")
    assert app.cfg["panel"] == "molecule" and app.capsule.mode == "molecule"
    app.goto(A.Dashboard())
    t = time.time()
    app.redraw()
    assert time.time() - t < 0.5                     # the molecule builds in the background
    for _ in range(100):
        if app.capsule._mol is not None:
            break
        time.sleep(0.05)
    g = app.capsule._render((40, 20, 2.0, "molecule"), 1.0)
    assert any(c for row in g for c in row)


def test_payment_sound_modes(app):
    assert sound.mode(app) == "chime"                 # default: a soft chime
    app.cfg["rattle"] = True
    assert sound.mode(app) == "rattle"                # 0.5 setting carried over
    app.cfg.pop("rattle")
    for d in (sound.synth(), sound.chime()):
        assert d.shape[1] == 2 and d.dtype.name == "int16" and 10000 < abs(d).max() <= 32767
    st = A.Settings()
    app.goto(st)
    st.sel = [i[0] for i in st.items].index("Payment sound")
    st.key("right")
    assert app.cfg["sound"] == "rattle"
    app.screen.key("right")
    assert app.cfg["sound"] == "off" and sound.play(app) is False
    app.screen.sel = [i[0] for i in app.screen.items].index("Notifications")
    app.screen.key("enter")                           # Enter = test notification
    assert app.notices and "notification" in app.screen.note.lower()


def test_jerrycan_renders_and_fill_level_changes_colour():
    from methyl_wallet.jerrycan import JerryCan
    j = JerryCan()
    purple = (153, 69, 255)

    def coloured(g):
        return sum(1 for row in g for c in row if c and c[1][2] > c[1][1] + 60)   # purple-ish cells
    full, empty = j.render(30, 16, 0.4, 1.0, purple), j.render(30, 16, 0.4, 0.0, purple)
    assert sum(1 for row in full for c in row if c) > 150          # a solid can, not a few dots
    assert coloured(full) > 3 * max(1, coloured(empty))
    a, b = j.render(30, 16, 0.0, 0.5, purple), j.render(30, 16, 1.5, 0.5, purple)
    assert a != b                                                  # it rotates
