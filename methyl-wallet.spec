# PyInstaller build for Methyl Wallet (one-folder, windowed).
#   .venv\Scripts\pyinstaller methyl-wallet.spec --noconfirm
# Output: dist\Methyl Wallet\Methyl Wallet.exe
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas, binaries, hiddenimports = [], [], []
for pkg in ("bip_utils", "coincurve", "eth_account", "eth_hash", "eth_keys", "eth_utils", "solders", "embit", "segno"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += collect_submodules("eth_hash.backends")
datas += [("assets/icon_32.png", "assets"), ("assets/icon.ico", "assets")]

a = Analysis(
    ["run_wallet.py"],
    pathex=["."],
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    excludes=["tkinter.test", "pytest", "bitcointx", "PIL", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Methyl Wallet",
    console=False,
    icon="assets/icon.ico",
    version="version_info.txt",
)
coll = COLLECT(exe, a.binaries, a.datas, name="Methyl Wallet")
