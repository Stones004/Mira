"""Start with Windows: one entry in this user's own startup list. No admin rights needed.
It also shows in Task Manager > Startup apps, where it can be switched off."""
import sys
from pathlib import Path

from .config import ROOT

KEY, NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "Mira"


def command():
    exe = Path(sys.executable).with_name("pythonw.exe")
    return f'"{exe}" "{ROOT / "start_mira.pyw"}"'


def autostart(action):
    if sys.platform != "win32":
        return "Autostart is only for Windows."
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
        try:
            now = winreg.QueryValueEx(k, NAME)[0]
        except FileNotFoundError:
            now = None
        if action == "on":
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, command())
            return "Mira will start in the background when you log in to Windows."
        if action == "off":
            if now is not None:
                winreg.DeleteValue(k, NAME)
            return "Mira won't start with Windows any more."
    return f"Autostart is {'on' if now else 'off'}." + (" It points to an old folder: turn it on again."
                                                       if now and now != command() else "")
