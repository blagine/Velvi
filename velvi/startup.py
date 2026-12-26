"""Windows startup registry management (HKCU Run key)."""

from __future__ import annotations

from pathlib import Path
import sys
import winreg

from .config import PROJECT_ROOT

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Velvi"


def _resolve_pythonw() -> Path:
    exe = Path(sys.executable).resolve()
    if exe.name.lower() == "pythonw.exe":
        return exe
    candidate = exe.with_name("pythonw.exe")
    if candidate.is_file():
        return candidate
    return exe


def build_startup_command() -> str:
    """Build the HKCU Run command launching Velvi silently (no console window)."""
    pythonw = _resolve_pythonw()
    launcher = PROJECT_ROOT / "launch_velvi.pyw"
    if launcher.is_file():
        return f'"{pythonw}" "{launcher}"'
    return f'"{pythonw}" -m velvi'


def is_startup_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(value and str(value).strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def get_startup_command() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return str(value)
    except OSError:
        return None


def set_startup_enabled(enabled: bool) -> str | None:
    """Enable or disable automatic launch on Windows sign-in."""
    if sys.platform != "win32":
        return None
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        RUN_KEY_PATH,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_READ,
    ) as key:
        if enabled:
            cmd = build_startup_command()
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, cmd)
            return cmd
        try:
            winreg.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            pass
        return None
