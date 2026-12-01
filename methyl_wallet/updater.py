"""Update check against the GitHub releases of the project, and in-app update.

check()    : newest published release (drafts / pre-releases are never offered)
install()  : installed build only - downloads MethylWallet-Setup-<v>.exe and SHA256SUMS.txt from
             that release, checks the installer's SHA-256 against the list, starts it silently
             with /RELAUNCH (the installer reopens the wallet when done) and the app quits.
             The wallet data in %APPDATA% is never touched by the installer.
             Portable / source builds: the release page opens in the browser instead.

The checksum proves the download is complete and unmodified on the way; it cannot prove who
published the release (the installer is not code-signed yet) - GitHub account security is
what that rests on.
"""
import hashlib
import os
import re
import subprocess
import sys
import tempfile

from . import __version__

REPO = "etiennebs/methyl-wallet"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
CHECK_EVERY = 6 * 3600


def parse(v):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def newer(latest, current=None):
    return parse(latest) > parse(current or __version__)


def check(http):
    """-> dict(version, url, notes, setup, sums) or None if the current version is the newest."""
    r = http.get(API, headers={"Accept": "application/vnd.github+json"})
    d = r.json()
    if d.get("draft") or d.get("prerelease"):
        return None
    tag = d.get("tag_name", "")
    if not newer(tag):
        return None
    assets = {a["name"]: a["browser_download_url"] for a in d.get("assets", [])}
    v = ".".join(map(str, parse(tag)))
    return {"version": v, "url": d.get("html_url", PAGE), "notes": (d.get("body") or "").strip(),
            "setup": assets.get(f"MethylWallet-Setup-{v}.exe"), "sums": assets.get("SHA256SUMS.txt")}


def install_mode():
    """'installer' (Inno Setup install), 'portable' (unzipped build) or 'source'."""
    if not getattr(sys, "frozen", False):
        return "source"
    d = os.path.dirname(sys.executable)
    return "installer" if any(n.lower().startswith("unins") and n.lower().endswith(".exe")
                              for n in os.listdir(d)) else "portable"


def expected_hash(sums_text, filename):
    for line in sums_text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == filename:
            h = parts[0].lower()
            if re.fullmatch(r"[0-9a-f]{64}", h):
                return h
    return None


def download(http, info, progress=None, folder=None):
    """Download + verify the installer. Returns its path. Raises ValueError if anything is off."""
    if not info.get("setup") or not info.get("sums"):
        raise ValueError("this release has no installer / checksum file")
    name = f"MethylWallet-Setup-{info['version']}.exe"
    want = expected_hash(http.get(info["sums"]).text, name)
    if not want:
        raise ValueError("installer is not listed in SHA256SUMS.txt")
    folder = folder or tempfile.mkdtemp(prefix="methyl-update-")
    path = os.path.join(folder, name)
    r = http.s.get(info["setup"], stream=True, timeout=60)
    r.raise_for_status()
    total = int(r.headers.get("Content-Length") or 0)
    h = hashlib.sha256()
    got = 0
    with open(path, "wb") as f:
        for chunk in r.iter_content(256 * 1024):
            f.write(chunk)
            h.update(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    if h.hexdigest() != want:
        os.remove(path)
        raise ValueError("checksum mismatch - the download was damaged or altered, nothing was installed")
    return path


def launch_installer(path):
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0     # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/RELAUNCH"],
                     creationflags=flags, close_fds=True)
