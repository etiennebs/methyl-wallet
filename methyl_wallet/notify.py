"""Desktop notifications: a toast when money arrives or a forward completes - also while the
window is minimised.

Windows: a tray icon (Shell_NotifyIcon) whose balloon Windows 10/11 shows as a toast in the
notification centre; plain ctypes, no extra package. The taskbar button flashes too.
Linux: notify-send if installed. Anything that fails is silently skipped - a notification is
never worth an error.
"""
import ctypes
import os
import shutil
import subprocess
import sys

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_ICON, NIF_TIP, NIF_INFO = 0x02, 0x04, 0x10
NIIF_USER, NIIF_LARGE_ICON = 0x04, 0x20
TRAY_ID = 0x4D50          # 'MP'


def _icon_path():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    p = os.path.join(base, "assets", "icon.ico")
    return p if os.path.isfile(p) else None


class Notifier:
    def __init__(self, hwnd=None, enabled=True):
        self.hwnd = hwnd
        self.enabled = enabled
        self.added = False
        self.sent = []                 # (title, text) - also what tests look at
        self._nid = None

    # ------------------------------------------------------------ windows
    def _win_struct(self):
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                        ("d", ctypes.c_ubyte * 8)]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
                        ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                        ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                        ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                        ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON)]
        return NOTIFYICONDATAW

    def _win_add(self):
        user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
        NID = self._win_struct()
        nid = NID()
        nid.cbSize = ctypes.sizeof(NID)
        nid.hWnd = self.hwnd
        nid.uID = TRAY_ID
        icon = None
        p = _icon_path()
        if p:
            user32.LoadImageW.restype = ctypes.c_void_p
            icon = user32.LoadImageW(None, p, 1, 0, 0, 0x10)            # IMAGE_ICON, LR_LOADFROMFILE
        if not icon:
            user32.LoadIconW.restype = ctypes.c_void_p
            icon = user32.LoadIconW(None, ctypes.c_void_p(32512))       # IDI_APPLICATION
        nid.hIcon = icon
        nid.hBalloonIcon = icon
        nid.uFlags = NIF_ICON | NIF_TIP
        nid.szTip = "Methyl Wallet"
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            return False
        self._nid, self.added = nid, True
        return True

    def _win_show(self, title, text):
        if not self.added and not self._win_add():
            return False
        nid = self._nid
        nid.uFlags = NIF_INFO | NIF_ICON | NIF_TIP
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        nid.dwInfoFlags = NIIF_USER | NIIF_LARGE_ICON
        return bool(ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))

    # ------------------------------------------------------------ windows fallback
    @staticmethod
    def _ps_toast(title, text):
        """WinRT toast through PowerShell - used when the tray balloon is refused."""
        from xml.sax.saxutils import escape
        xml = (f"<toast><visual><binding template='ToastGeneric'><text>{escape(title)}</text>"
               f"<text>{escape(text)}</text></binding></visual></toast>").replace("'", "''")
        aumid = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]"
            " | Out-Null; [Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,"
            "ContentType=WindowsRuntime] | Out-Null; $x = New-Object Windows.Data.Xml.Dom.XmlDocument; "
            f"$x.LoadXml('{xml}'); $t = New-Object Windows.UI.Notifications.ToastNotification $x; "
            f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{aumid}').Show($t)")
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command",
                          script], creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    # ------------------------------------------------------------ public
    def show(self, title, text, window=None):
        if not self.enabled:
            return False
        self.sent.append((title, text))
        ok = False
        try:
            if os.name == "nt":
                ok = bool(self.hwnd) and self._win_show(title, text)
                if not ok:
                    ok = self._ps_toast(title, text)
            elif shutil.which("notify-send"):
                subprocess.Popen(["notify-send", "-a", "Methyl Wallet", title, text],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                ok = True
        except Exception:
            ok = False
        try:                                   # taskbar button flashes until the window is focused
            if window is not None and not window.focused:
                import pygame
                window.flash(pygame.FLASH_UNTIL_FOCUSED)
        except Exception:
            pass
        return ok

    def close(self):
        if self.added and os.name == "nt":
            try:
                ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            except Exception:
                pass
        self.added = False
