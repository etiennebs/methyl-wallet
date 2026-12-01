"""Entry point for the packaged app (PyInstaller) and for `python run_wallet.py`."""
import sys


def selftest(path):
    """Used by the build to check the frozen exe: imports, crypto, derivation, window backend."""
    lines = []
    try:
        from methyl_wallet import app, chainmon, derive, ethchain, gui, solchain, ui_send, utxo, vault  # noqa: F401
        seed = derive.seed_from_mnemonic("abandon " * 11 + "about")
        lines.append("btc " + derive.derive(seed, "BTC", 0, False).address)
        lines.append("eth " + derive.derive(seed, "ETH", 0, False).address)
        lines.append("sol " + derive.derive(seed, "SOL", 0, False).address)
        lines.append("data " + app.DATA)
        w = gui.Window(headless=True)
        lines.append(f"window {w.size()}")
        w.close()
        lines.append("OK")
    except Exception as e:  # pragma: no cover
        import traceback
        lines.append("FAIL " + "".join(traceback.format_exception(e)))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--selftest":
        selftest(sys.argv[2])
    else:
        from methyl_wallet.app import main
        main()
