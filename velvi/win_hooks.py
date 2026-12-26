"""Single-instance mutex and low-level Win32 global keyboard/mouse hooks (F5 pass-through, F6/mouse trigger)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import threading
import time
from typing import Callable

log = logging.getLogger("velvi.hooks")

# Win32 constants
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_XBUTTONDOWN = 0x020B
WM_QUIT = 0x0012

VK_F5 = 0x74
VK_F6 = 0x75
ERROR_ALREADY_EXISTS = 183

LLKHF_INJECTED = 0x10

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.GetLastError.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


class SingleInstanceGuard:
    """Prevent duplicate Velvi processes fighting over F5/F6 and GPU memory."""

    def __init__(self, name: str = "Global\\Velvi_SingleInstance_v1"):
        self._name = name
        self._handle: int | None = None
        self.already_running = False

    def acquire(self) -> bool:
        handle = kernel32.CreateMutexW(None, True, self._name)
        if not handle:
            log.warning("CreateMutexW failed; continuing without single-instance lock.")
            return True
        last_err = kernel32.GetLastError()
        self._handle = handle
        if last_err == ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        return True

    def release(self) -> None:
        if self._handle:
            try:
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


class GlobalInputHook:
    """Global low-level Windows hooks for F5 (pause toggle, pass-through) and F6 / optional Mouse XButton."""

    def __init__(
        self,
        on_f5_pause_toggle: Callable[[], None],
        on_f6_trigger: Callable[[], None],
        is_active_fn: Callable[[], bool],
        swallow_f6_when_active: bool = True,
        mouse_trigger: str = "none",
        debounce_s: float = 0.25,
    ):
        self._on_f5 = on_f5_pause_toggle
        self._on_f6 = on_f6_trigger
        self._is_active_fn = is_active_fn
        self.swallow_f6_when_active = swallow_f6_when_active
        self.mouse_trigger = mouse_trigger
        self._debounce_s = debounce_s

        self._f5_down = False
        self._f6_down = False
        self._last_f6_ts = 0.0

        self._kb_hook = None
        self._mouse_hook = None
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self._running = False

        # MUST keep strong references on self so ctypes callbacks are never garbage-collected.
        self._kb_proc = HOOKPROC(self._keyboard_callback)
        self._mouse_proc = HOOKPROC(self._mouse_callback)

    def _keyboard_callback(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0:
            try:
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(info.vkCode)
                is_injected = bool(info.flags & LLKHF_INJECTED)
                if not is_injected:
                    if vk == VK_F5:
                        if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            if not self._f5_down:
                                self._f5_down = True
                                self._on_f5()
                        elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                            self._f5_down = False
                        # Always pass F5 straight through to Wispr Flow / active app.
                        return user32.CallNextHookEx(self._kb_hook, n_code, w_param, l_param)

                    if vk == VK_F6:
                        if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            if not self._f6_down:
                                self._f6_down = True
                                now = time.monotonic()
                                swallow = self.swallow_f6_when_active and self._is_active_fn()
                                if now - self._last_f6_ts >= self._debounce_s:
                                    self._last_f6_ts = now
                                    self._on_f6()
                                if swallow:
                                    return 1
                        elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                            self._f6_down = False
            except Exception as exc:
                log.exception("Keyboard hook error: %s", exc)
        return user32.CallNextHookEx(self._kb_hook, n_code, w_param, l_param)

    def _mouse_callback(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0 and w_param == WM_XBUTTONDOWN and self.mouse_trigger != "none":
            try:
                info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                xbutton = (int(info.mouseData) >> 16) & 0xFFFF
                target = 1 if self.mouse_trigger == "xbutton1" else 2
                if xbutton == target:
                    now = time.monotonic()
                    swallow = self.swallow_f6_when_active and self._is_active_fn()
                    if now - self._last_f6_ts >= self._debounce_s:
                        self._last_f6_ts = now
                        self._on_f6()
                    if swallow:
                        return 1
            except Exception as exc:
                log.exception("Mouse hook error: %s", exc)
        return user32.CallNextHookEx(self._mouse_hook, n_code, w_param, l_param)

    def _run_loop(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        self._kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, None, 0)
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)
        if not self._kb_hook:
            log.error("Failed to install WH_KEYBOARD_LL hook.")
        if not self._mouse_hook:
            log.warning("Failed to install WH_MOUSE_LL hook.")
        self._running = True
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if self._kb_hook:
            user32.UnhookWindowsHookEx(self._kb_hook)
            self._kb_hook = None
        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None
        self._running = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="VelviInputHook", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=1.5)
            self._thread = None
        self._thread_id = 0
