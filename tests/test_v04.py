"""v0.4: settings arrows, look picker, secret, testnet checklist, QR card."""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_AUDIODRIVER"] = "dummy"

import pytest  # noqa: E402

from methyl_wallet import app as A  # noqa: E402
from methyl_wallet import checklist, derive, gui, look  # noqa: E402
from methyl_wallet.store import PlanRec, TxRec  # noqa: E402


@pytest.fixture
def app(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setattr(A, "DATA", d)
    monkeypatch.setattr(A, "CONFIG", os.path.join(d, "config.json"))
    a = A.App()
    a.win = gui.Window(size=(1280, 720), headless=True)
    a.unlocked(derive.new_mnemonic())
    yield a
    a.store.close()


def test_settings_arrows_change_values_in_place(app):
    st = A.Settings()
    app.goto(st)
    labels = [it[0] for it in st.items]
    st.sel = labels.index("Glass look")
    st.key("right")
    assert app.cfg["glass"] == "frost" and app.screen.sel == st.sel
    app.screen.key("right")
    assert app.cfg["glass"] == "glass"                # opaque -> frosted (dark) -> glassy (bright)
    app.screen.key("left")
    assert app.cfg["glass"] == "frost"
    s2 = app.screen
    s2.sel = labels.index("Auto-lock")
    s2.key("right")
    assert app.store.settings["auto_lock_min"] == 15
    app.screen.key("left"), app.screen.key("left")
    assert app.store.settings["auto_lock_min"] == 5
    s3 = app.screen
    s3.sel = labels.index("Fee cap")
    s3.key("left")
    assert app.store.settings["fee_cap_pct"] == 7.5


def test_look_picker_on_first_start(app):
    app.cfg.pop("glass", None)
    done = []
    app._start_screen = A.App._start_screen.__get__(app)
    app.goto(A.LookPicker(lambda: done.append(1)))
    assert [o[0] for o in A.LookPicker.OPTIONS] == ["off", "frost", "glass"]
    assert app.screen.sel == 0                                           # opens on opaque
    app.screen.key("right")
    app.redraw()
    app.screen.key("enter")
    assert done and app.cfg["glass"] == "frost"
    assert app.win.set_glass("clear") is False and app.win.glass == "glass"   # 0.4 clear -> glassy


def test_secret_toggles_capsule_theme(app):
    app.goto(A.Dashboard())
    for k in "233.31":
        app.screen.key(k)
    egg = app.screen
    assert isinstance(egg, look.DoseScreen)
    egg.t0 = time.time() - 2
    app.redraw()
    egg.t0 = time.time() - 999
    app.redraw()
    assert app.capsule.theme == "blue" and app.cfg["capsule"] == "blue"
    assert isinstance(app.screen, A.Dashboard)
    g = look.recolor([[("#", (225, 30, 45)), None, ("@", (240, 240, 232))]], "blue")
    assert g[0][0][1][2] > g[0][0][1][0] and g[0][2][1] == (240, 240, 232)


def test_checklist_counts_real_records_and_unlocks(app):
    s = app.store
    d, n = checklist.progress(s)
    assert d == 0 and not checklist.complete(s)
    app.goto(A.Settings())
    app.screen.switch_net()
    assert isinstance(app.screen, A.Checklist) and app.network == "test"
    for c, asset in (("BTC", "BTC"), ("LTC", "LTC"), ("ETH", "ETH"), ("SOL", "SOL")):
        s.txs.append(TxRec(asset=asset, txid=c, direction="in", address="x", amount=1, status="confirmed"))
        s.plans.append(PlanRec(id=c, asset=asset, chain=c, kind="send", inputs=[], outputs=[], fee=1, feerate=0,
                               vsize=0, raw_hex="", txid=c, state="confirmed"))
    s.plans.append(PlanRec(id="f", asset="USDC-SOL", chain="SOL", kind="forward", inputs=[], outputs=[], fee=1,
                           feerate=0, vsize=0, raw_hex="", txid="f", state="confirmed"))
    assert checklist.progress(s) == (n - 1, n)
    s.milestones["restore"] = 1
    assert checklist.complete(s)
    app.redraw()


def test_qr_card_draws(app):
    rec = None
    A.ReceivePick().create("BTC", "", None)
    rec = app.screen.rec
    cv = app.redraw()
    assert cv.overlays, "QR overlay present"
    app.screen.key("q")
    assert not app.screen.show_qr
    zx = pytest.importorskip("zxingcpp")
    from PIL import Image
    app.screen.key("q")
    app.redraw()
    path = os.path.join(tempfile.mkdtemp(), "a.png")
    app.win.screenshot(path)
    assert [b.text for b in zx.read_barcodes(Image.open(path))] == [rec.address]
