"""Single-instance mutex and universal low-level Win32 keyboard/mouse hooks with live trigger recorder."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import threading
import time
from typing import Callable

from .config import chord, key_binding, normalize_trigger
from .raw_mouse import RawMouse, WM_INPUT, WM_INPUT_DEVICE_CHANGE

log = logging.getLogger("velvi.hooks")

# Win32 constants
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_MOUSEHWHEEL = 0x020E
WM_QUIT = 0x0012
WM_REFRESH_RAW = 0x8001
_BUTTON_MESSAGES = {
    WM_LBUTTONDOWN: ("mouse:left", True), WM_LBUTTONUP: ("mouse:left", False),
    WM_RBUTTONDOWN: ("mouse:right", True), WM_RBUTTONUP: ("mouse:right", False),
    WM_MBUTTONDOWN: ("mouse:middle", True), WM_MBUTTONUP: ("mouse:middle", False),
    WM_XBUTTONDOWN: ("", True), WM_XBUTTONUP: ("", False),
}

VK_ESCAPE = 0x1B
VK_PRIOR = 0x21
VK_NEXT = 0x22
VK_END = 0x23
VK_HOME = 0x24
VK_UP = 0x26
VK_DOWN = 0x28
_SCROLL_VKS = {VK_PRIOR, VK_NEXT, VK_END, VK_HOME, VK_UP, VK_DOWN}
ERROR_ALREADY_EXISTS = 183
VELVI_INJECTED_TAG = 0x56454C56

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


def _xbutton_to_binding(mouse_data: int) -> str:
    xb = (int(mouse_data) >> 16) & 0xFFFF
    if xb == 1:
        return "mouse:xbutton1"
    if xb == 2:
        return "mouse:xbutton2"
    return f"mouse:xbutton:{xb}"


class SingleInstanceGuard:
    """Prevent duplicate Velvi processes fighting over hooks and GPU memory."""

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
    """Global low-level Windows hooks supporting any mouse side/middle button or keyboard key."""

    def __init__(
        self,
        on_pause_toggle: Callable[[], None],
        on_read_trigger: Callable[[], None],
        is_active_fn: Callable[[], bool],
        read_trigger: str = "mouse:xbutton2",
        pause_trigger: str = "mouse:xbutton1",
        read_swallow_mode: str = "when_active",
        debounce_s: float = 0.25,
        on_scroll_activity: Callable[[int], None] | None = None,
        check_word_click_fn: Callable[[int, int], tuple[int, int] | None] | None = None,
        on_word_click_seek: Callable[[int, int], None] | None = None,
    ):
        self._on_pause = on_pause_toggle
        self._on_read = on_read_trigger
        self._is_active_fn = is_active_fn
        self._on_scroll = on_scroll_activity
        self._check_word_click = check_word_click_fn
        self._on_word_click_seek = on_word_click_seek
        self._read_trigger = normalize_trigger(read_trigger) or "none"
        self._pause_trigger = normalize_trigger(pause_trigger) or "none"
        self._read_swallow_mode = read_swallow_mode
        self._debounce_s = debounce_s

        self._held_keys: set[int] = set()
        self._held_mouse: set[str] = set()
        self._pending = None
        self._swallowed_keys: set[int] = set()
        self._swallowed_mouse: set[str] = set()
        self._last_read_ts = 0.0
        self._last_pause_ts = 0.0

        # Live trigger binding capture state
        self._capture_cb: Callable[[str | None], None] | None = None
        self._capture_members: set[str] = set()
        self.capture_preview = ""
        self._raw = RawMouse(self._raw_button)

        self._kb_hook = None
        self._mouse_hook = None
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready = threading.Event()

        # Strong references so ctypes callbacks are never garbage-collected.
        self._kb_proc = HOOKPROC(self._keyboard_callback)
        self._mouse_proc = HOOKPROC(self._mouse_callback)

    def update_triggers(self, read_trigger: str, pause_trigger: str, read_swallow_mode: str) -> None:
        self._read_trigger = normalize_trigger(read_trigger) or "none"
        self._pause_trigger = normalize_trigger(pause_trigger) or "none"
        self._pending = None
        self._read_swallow_mode = read_swallow_mode if read_swallow_mode in ("when_active", "always", "never") else "when_active"
        self._request_raw()

    def start_capture(self, on_captured: Callable[[str | None], None]) -> None:
        self._pending = None
        self._capture_members.clear()
        self.capture_preview = ""
        self._capture_cb = on_captured
        self._request_raw()

    def cancel_capture(self) -> None:
        self._capture_cb = None
        self._capture_members.clear()
        self.capture_preview = ""
        self._request_raw()

    def _request_raw(self):
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_REFRESH_RAW, 0, 0)

    def _refresh_raw(self):
        # Keep the high-rate raw mouse stream off unless we actually need it.
        enabled = self._capture_cb is not None or any(
            "mouse:xbutton:" in binding for binding in (self._read_trigger, self._pause_trigger)
        )
        try:
            self._raw.refresh(enabled)
        except Exception:
            log.exception("Extended mouse input unavailable")
        if not enabled:
            self._held_mouse = {b for b in self._held_mouse if not b.startswith("mouse:xbutton:")}
            self._swallowed_mouse = {b for b in self._swallowed_mouse if not b.startswith("mouse:xbutton:")}

    def _raw_button(self, number: int, pressed: bool):
        binding = f"mouse:xbutton:{number - 3}"
        if pressed:
            self._handle_binding_down(binding, True)
        else:
            self._handle_binding_up(binding, True)

    def _finish_capture(self, value):
        cb = self._capture_cb
        self.cancel_capture()
        if cb:
            cb(value)

    def _should_swallow_read(self) -> bool:
        if self._read_swallow_mode == "always":
            return True
        if self._read_swallow_mode == "when_active":
            return bool(self._is_active_fn())
        return False

    def _handle_binding_down(self, binding: str, is_mouse: bool, vk: int = 0) -> bool:
        held = self._held_mouse if is_mouse else self._held_keys
        swallowed = self._swallowed_mouse if is_mouse else self._swallowed_keys
        code = binding if is_mouse else vk
        if code in held:
            return code in swallowed
        held.add(code)
        self._pending = None
        if self._capture_cb is not None:
            # Leave an ordinary click available to Cancel, change tabs or
            # close Settings. A modified left click is a real shortcut.
            if binding == "mouse:left" and not self._capture_members:
                return False
            swallowed.add(code)
            if vk == VK_ESCAPE:
                self._finish_capture(None)
            else:
                self._capture_members.add(binding)
                self.capture_preview = chord(self._capture_members)
            return True

        parts = self._held_mouse | {key_binding(key) for key in self._held_keys}
        combination = chord(parts)
        if combination not in (self._read_trigger, self._pause_trigger):
            return False
        # A shorter shortcut may also be the start of the other shortcut.
        # Delay that action until release so the longer one can win.
        if (any(parts < set(other.split("+")) for other in (self._read_trigger, self._pause_trigger))
                or parts <= {"key:0x10", "key:0x11", "key:0x12", "key:0x5b"}):
            self._pending = combination
            reserve = combination == self._read_trigger and self._should_swallow_read()
        else:
            reserve = self._fire(combination)
        if reserve:
            swallowed.add(code)
        return reserve

    def _handle_binding_up(self, binding: str, is_mouse: bool, vk: int = 0) -> bool:
        held = self._held_mouse if is_mouse else self._held_keys
        swallowed = self._swallowed_mouse if is_mouse else self._swallowed_keys
        code = binding if is_mouse else vk
        held.discard(code)
        reserve = code in swallowed
        swallowed.discard(code)
        if self._capture_cb is not None and binding in self._capture_members:
            self._finish_capture(self.capture_preview)
        elif self._pending and binding in self._pending.split("+"):
            pending, self._pending = self._pending, None
            self._fire(pending)
        return reserve

    def _fire(self, binding: str) -> bool:
        now = time.monotonic()
        # Pause/resume passes through to the active app.
        if binding == self._pause_trigger and self._pause_trigger != "none":
            if now - self._last_pause_ts >= 0.14:
                self._last_pause_ts = now
                self._on_pause()
            return False

        if binding == self._read_trigger and self._read_trigger != "none":
            swallow = self._should_swallow_read()
            if now - self._last_read_ts >= self._debounce_s:
                self._last_read_ts = now
                self._on_read()
            return swallow
        return False

    def _keyboard_callback(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0:
            try:
                info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(info.vkCode)
                if info.dwExtraInfo != VELVI_INJECTED_TAG:
                    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        if self._handle_binding_down(key_binding(vk), False, vk):
                            return 1
                        if vk in _SCROLL_VKS and self._is_active_fn() and self._on_scroll is not None:
                            # Signed wheel equivalent, used only when the passage leaves the screen.
                            amount = 120
                            if vk in (VK_PRIOR, VK_NEXT):
                                amount = 1200
                            elif vk in (VK_HOME, VK_END):
                                amount = 4800
                            self._on_scroll(amount if vk in (VK_UP, VK_PRIOR, VK_HOME) else -amount)
                    elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                        if self._handle_binding_up(key_binding(vk), False, vk):
                            return 1
            except Exception as exc:
                log.exception("Keyboard hook error: %s", exc)
        return user32.CallNextHookEx(self._kb_hook, n_code, w_param, l_param)

    def _mouse_callback(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0:
            try:
                if w_param in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                    info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if info.dwExtraInfo != VELVI_INJECTED_TAG:
                        delta = ctypes.c_short(info.mouseData >> 16).value
                        if w_param == WM_MOUSEHWHEEL:
                            binding = "mouse:wheelright" if delta > 0 else "mouse:wheelleft"
                            delta = 0
                        else:
                            binding = "mouse:wheelup" if delta > 0 else "mouse:wheeldown"
                        reserve = self._handle_binding_down(binding, True)
                        self._handle_binding_up(binding, True)
                        if reserve:
                            return 1
                        if self._is_active_fn() and self._on_scroll is not None:
                            if any(user32.GetAsyncKeyState(key) & 0x8000 for key in (16, 17, 18)):
                                delta = 0
                            self._on_scroll(delta)
                elif w_param in _BUTTON_MESSAGES:
                    info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if info.dwExtraInfo != VELVI_INJECTED_TAG:
                        binding, down = _BUTTON_MESSAGES[w_param]
                        if not binding:
                            binding = _xbutton_to_binding(info.mouseData)
                        if down:
                            if self._handle_binding_down(binding, True):
                                return 1
                            if (binding == "mouse:left" and not self._held_keys and self._capture_cb is None
                                    and self._is_active_fn() and self._check_word_click is not None):
                                hit = self._check_word_click(int(info.pt.x), int(info.pt.y))
                                if hit is not None:
                                    if self._on_word_click_seek is not None:
                                        self._on_word_click_seek(hit[0], hit[1])
                                    self._swallowed_mouse.add(binding)
                                    return 1
                        elif self._handle_binding_up(binding, True):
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
        self._refresh_raw()
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_REFRESH_RAW:
                self._refresh_raw()
                continue
            if msg.message in (WM_INPUT, WM_INPUT_DEVICE_CHANGE):
                try:
                    self._raw.process(msg)
                except Exception:
                    log.exception("Extra mouse button processing failed")
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        self._raw.close()
        if self._kb_hook:
            user32.UnhookWindowsHookEx(self._kb_hook)
            self._kb_hook = None
        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="VelviInputHook", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        self.cancel_capture()
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=1.5)
            self._thread = None
        self._thread_id = 0
