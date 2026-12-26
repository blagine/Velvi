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
VK_RIGHT = 0x27
KEYEVENTF_EXTENDEDKEY = 0x0001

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


user32.GetForegroundWindow.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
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


def _selected_range(control, source: int, pattern_id: int):
    """Walk through nested Electron layout groups to the actual document."""
    # The Codex transcript can be more than 16 parents above the composer.
    for _ in range(48):
        if control is None or user32.GetForegroundWindow() != source:
            return None
        try:
            pattern = control.GetPattern(pattern_id)
            if pattern:
                ranges = pattern.GetSelection()
                text = "\n".join(r.GetText(-1) or "" for r in ranges).strip()
                if text:
                    return pattern, ranges[0], text
        except Exception:
            pass
        if control.NativeWindowHandle == source:
            break
        control = control.GetParentControl()
    return None


def _clear_range(source: int, pattern, selected) -> bool:
    """Collapse the live range to its end. Chromium applies Select asynchronously."""
    if user32.GetForegroundWindow() != source:
        return False
    selected.MoveEndpointByRange(0, selected, 1, waitTime=0)
    if selected.GetText(1) or user32.GetForegroundWindow() != source:
        return False
    selected.Select(waitTime=0)
    deadline = time.monotonic() + 0.32
    while user32.GetForegroundWindow() == source:
        if not any(r.GetText(1) for r in pattern.GetSelection()):
            return True
        if time.monotonic() >= deadline:
            break
        time.sleep(0.015)
    return False


def _capture_via_uia(source: int, expected: str | None = None) -> tuple[str, bool]:
    """Read and clear the source document's selection before using the clipboard."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            match = _selected_range(auto.GetFocusedControl(), source, auto.PatternId.TextPattern)
            if not match and user32.GetForegroundWindow() == source:
                # Some hosts keep focus on a sibling editor or a toolbar.
                # Only consider a pointer target within the source window.
                point = wintypes.POINT()
                if user32.GetCursorPos(ctypes.byref(point)):
                    hwnd = user32.WindowFromPoint(point)
                    if hwnd and user32.GetAncestor(hwnd, 2) == source:
                        control = auto.ControlFromPoint(point.x, point.y)
                        match = _selected_range(control, source, auto.PatternId.TextPattern)
            if match:
                pattern, selected, text = match
                if expected is not None and text.split() != expected.split():
                    return text, False
                try:
                    return text, _clear_range(source, pattern, selected)
                except Exception as exc:
                    log.debug("UIA selection collapse unavailable: %s", exc)
                    return text, False
    except Exception as exc:
        log.debug("UIA capture skipped/failed: %s", exc)
    return "", False


def _collapse_selection(source: int) -> bool:
    """Collapse a selection without clicking a link or editing the document."""
    if not source or user32.GetForegroundWindow() != source:
        return False
    if any(_key_pressed(key) for key in (VK_CONTROL, VK_MENU, VK_SHIFT, 0x5B, 0x5C, 0x01)):
        return False
    inputs = (INPUT * 2)()
    for event, flags in zip(inputs, (0, KEYEVENTF_KEYUP)):
        event.type = INPUT_KEYBOARD
        event.ki = KEYBDINPUT(wVk=VK_RIGHT, dwFlags=KEYEVENTF_EXTENDEDKEY | flags, dwExtraInfo=0x56454C56)
    return user32.SendInput(2, inputs, ctypes.sizeof(INPUT)) == 2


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


def _capture_via_clipboard(source: int) -> str:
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
    if user32.GetForegroundWindow() != source:
        return ""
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


def capture_selected_text(source: int | None = None) -> str:
    """Capture the read trigger's selection and clear it only on success."""
    if source is None:
        source = user32.GetForegroundWindow()
    if not source or user32.GetForegroundWindow() != source:
        return ""
    text, collapsed = _capture_via_uia(source)
    method = "UIA"
    if not text and user32.GetForegroundWindow() == source:
        text = _capture_via_clipboard(source)
        method = "clipboard fallback"
        if text and user32.GetForegroundWindow() == source:
            # A Chromium renderer may only expose its selection after the
            # initial accessibility query has activated the document provider.
            current, collapsed = _capture_via_uia(source, expected=text)
            if current and not collapsed and current.split() != text.split():
                log.info("Selection changed since copy, leaving the new range intact.")
                return text
    if not text:
        log.info("No selected text captured.")
        return ""
    status = "verified" if collapsed else "unconfirmed"
    if not collapsed:
        try:
            if _collapse_selection(source):
                status = "key sent, unverified"
        except Exception as exc:
            log.debug("Could not dismiss source selection: %s", exc)
    log.info("Captured %d chars via %s (deselection: %s).", len(text), method, status)
    return text
