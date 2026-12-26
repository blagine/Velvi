"""Universal Windows selected-text capture: UI Automation primary + safe clipboard Ctrl+C fallback."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import time

log = logging.getLogger("velvi.capture")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_MENU = 0x12
VK_C = 0x43

ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", KEYBDINPUT),
        ("mi", MOUSEINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HANDLE


def _capture_via_uia() -> str:
    """Read selected text directly via Windows UI Automation (no clipboard touch)."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            ctrl = auto.GetFocusedControl()
            if not ctrl:
                return ""
            # Check focused control and walk up a couple ancestors (covers Chromium/Electron quirks)
            cur = ctrl
            for _ in range(4):
                if cur is None:
                    break
                try:
                    tp = cur.GetTextPattern()
                    if tp is not None:
                        ranges = tp.GetSelection()
                        if ranges:
                            parts = []
                            for r in ranges:
                                txt = r.GetText(-1)
                                if txt:
                                    parts.append(txt)
                            joined = "\n".join(parts).strip()
                            if joined:
                                # Gently collapse selection on UIA-capable apps without destructive key presses
                                try:
                                    r0 = ranges[0]
                                    r0.MoveEndpointByRange(1, r0, 0)
                                    r0.Select()
                                except Exception:
                                    pass
                                return joined
                except Exception:
                    pass
                try:
                    cur = cur.GetParentControl()
                except Exception:
                    break
    except Exception as exc:
        log.debug("UIA capture skipped/failed: %s", exc)
    return ""


def _open_clipboard_retry(retries: int = 8, delay_s: float = 0.01) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay_s)
    return False


def _get_clipboard_text() -> str | None:
    if not _open_clipboard_retry():
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _set_clipboard_text(text: str | None) -> None:
    if not _open_clipboard_retry():
        return
    try:
        user32.EmptyClipboard()
        if text is None:
            return
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        user32.SetClipboardData(CF_UNICODETEXT, handle)
    finally:
        user32.CloseClipboard()


def _key_pressed(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _send_ctrl_c() -> None:
    inputs = (INPUT * 4)()
    # Ctrl down
    inputs[0].type = INPUT_KEYBOARD
    inputs[0].ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=0, dwFlags=0, time=0, dwExtraInfo=0x56454C56)
    # C down
    inputs[1].type = INPUT_KEYBOARD
    inputs[1].ki = KEYBDINPUT(wVk=VK_C, wScan=0, dwFlags=0, time=0, dwExtraInfo=0x56454C56)
    # C up
    inputs[2].type = INPUT_KEYBOARD
    inputs[2].ki = KEYBDINPUT(wVk=VK_C, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0x56454C56)
    # Ctrl up
    inputs[3].type = INPUT_KEYBOARD
    inputs[3].ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0x56454C56)
    user32.SendInput(4, inputs, ctypes.sizeof(INPUT))


def _capture_via_clipboard() -> str:
    """Safely send Ctrl+C, poll clipboard sequence number, read Unicode text, and restore clipboard."""
    # Avoid Ctrl+Shift+C (DevTools) or Ctrl+Alt+C collisions
    deadline = time.monotonic() + 0.08
    while time.monotonic() < deadline and (_key_pressed(VK_SHIFT) or _key_pressed(VK_MENU) or _key_pressed(VK_CONTROL)):
        time.sleep(0.01)

    if _key_pressed(VK_SHIFT) or _key_pressed(VK_MENU):
        log.debug("Modifier still held; aborting clipboard fallback.")
        return ""

    saved_text = _get_clipboard_text()
    seq_before = user32.GetClipboardSequenceNumber()
    _send_ctrl_c()

    changed = False
    poll_end = time.monotonic() + 0.25
    while time.monotonic() < poll_end:
        time.sleep(0.015)
        if user32.GetClipboardSequenceNumber() != seq_before:
            changed = True
            break

    if not changed:
        return ""

    captured = _get_clipboard_text() or ""
    # Restore previous clipboard text cleanly
    try:
        _set_clipboard_text(saved_text)
    except Exception as exc:
        log.debug("Could not restore clipboard: %s", exc)
    return captured.strip()


def capture_selected_text() -> str:
    """Capture currently selected text from any Windows app. Never returns stale clipboard data."""
    text = _capture_via_uia()
    if text:
        log.info("Captured %d chars via UIA.", len(text))
        return text
    text = _capture_via_clipboard()
    if text:
        log.info("Captured %d chars via clipboard fallback.", len(text))
    else:
        log.info("No selected text captured.")
    return text
