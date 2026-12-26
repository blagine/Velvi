"""Additional Windows mouse buttons that have no standard XBUTTON message."""

import ctypes as c
from ctypes import wintypes as w
import logging
import re
import struct

log = logging.getLogger("velvi.hooks")
user32 = c.windll.user32
hid = c.windll.hid
WM_INPUT = 0x00FF
WM_INPUT_DEVICE_CHANGE = 0x00FE
RIDEV_INPUTSINK, RIDEV_DEVNOTIFY, RIDEV_REMOVE = 0x100, 0x2000, 1
RIM_TYPEMOUSE, RIM_TYPEHID = 0, 2
RID_INPUT, RIDI_DEVICENAME, RIDI_PREPARSEDDATA = 0x10000003, 0x20000007, 0x20000005


class Registration(c.Structure):
    _fields_ = [("page", w.USHORT), ("usage", w.USHORT), ("flags", w.DWORD), ("target", w.HWND)]


class Device(c.Structure):
    _fields_ = [("handle", w.HANDLE), ("kind", w.DWORD)]


class Header(c.Structure):
    _fields_ = [("kind", w.DWORD), ("size", w.DWORD), ("device", w.HANDLE), ("param", w.WPARAM)]


user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
                                  c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p]
user32.CreateWindowExW.restype = w.HWND
user32.DestroyWindow.argtypes = [w.HWND]
user32.RegisterRawInputDevices.argtypes = [c.POINTER(Registration), w.UINT, w.UINT]
user32.GetRawInputDeviceList.argtypes = [c.POINTER(Device), c.POINTER(w.UINT), w.UINT]
user32.GetRawInputDeviceInfoW.argtypes = [w.HANDLE, w.UINT, c.c_void_p, c.POINTER(w.UINT)]
user32.GetRawInputData.argtypes = [w.HANDLE, w.UINT, c.c_void_p, c.POINTER(w.UINT), w.UINT]
hid.HidP_MaxUsageListLength.argtypes = [c.c_int, w.USHORT, c.c_void_p]
hid.HidP_GetUsages.argtypes = [c.c_int, w.USHORT, w.USHORT, c.POINTER(w.USHORT),
                              c.POINTER(w.ULONG), c.c_void_p, c.c_void_p, w.ULONG]


def _button_collections():
    """Find companion HID collections that actually expose Button Page controls."""
    count = w.UINT()
    size = c.sizeof(Device)
    if user32.GetRawInputDeviceList(None, c.byref(count), size) < 0:
        return
    devices = (Device * count.value)()
    if user32.GetRawInputDeviceList(devices, c.byref(count), size) < 0:
        return
    mice, companions = set(), []
    for device in devices[:count.value]:
        if device.kind not in (RIM_TYPEMOUSE, RIM_TYPEHID):
            continue
        name = c.create_unicode_buffer(1024)
        if user32.GetRawInputDeviceInfoW(device.handle, RIDI_DEVICENAME, name, c.byref(w.UINT(len(name)))) < 0:
            continue
        ident = re.search(r"VID_[0-9A-F]{4}&PID_[0-9A-F]{4}", name.value.upper())
        if ident:
            if device.kind == RIM_TYPEMOUSE:
                mice.add(ident[0])
            else:
                companions.append((ident[0], device.handle))
    for ident, handle in companions:
        if ident not in mice:
            continue
        length = w.UINT()
        user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, None, c.byref(length))
        if not 0 < length.value <= 1048576:
            continue
        data = c.create_string_buffer(length.value)
        if user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, data, c.byref(length)) < 0:
            continue
        maximum = hid.HidP_MaxUsageListLength(0, 9, data)
        if not 0 < maximum <= 1024:
            continue
        info = (w.DWORD * 8)(32)
        if user32.GetRawInputDeviceInfoW(handle, 0x2000000B, info, c.byref(w.UINT(32))) < 0:
            continue
        page, usage = info[5] & 0xffff, info[5] >> 16
        # Never register keyboards, gamepads or arbitrary vendor data streams.
        if page in (9, 12) or page >= 0xff00:
            yield handle, (page, usage), data, maximum


class RawMouse:
    """Runs on the hook thread. A message-only window receives background input."""

    def __init__(self, emit):
        self.emit = emit
        self.hwnd = None
        self.registered = set()
        self.collections = {}
        self.states = {}
        self.buffer = c.create_string_buffer(512)

    def _register(self, usages, enable):
        for page, usage in usages:
            reg = Registration(page, usage, RIDEV_INPUTSINK | RIDEV_DEVNOTIFY if enable else RIDEV_REMOVE,
                               self.hwnd if enable else None)
            if user32.RegisterRawInputDevices(c.byref(reg), 1, c.sizeof(reg)):
                if enable:
                    self.registered.add((page, usage))
                else:
                    self.registered.discard((page, usage))
            else:
                log.warning("Could not register mouse input page %d usage %d", page, usage)

    def refresh(self, enabled):
        if not enabled:
            self._register(self.registered.copy(), False)
            self.states.clear()
            self.collections.clear()
            return
        if not self.hwnd:
            self.hwnd = user32.CreateWindowExW(0, "STATIC", "Velvi mouse", 0, 0, 0, 0, 0, -3, None, None, None)
            if not self.hwnd:
                raise OSError("Could not create the mouse input window")
        wanted = {(1, 2)}
        self.collections.clear()
        for handle, usage, data, maximum in _button_collections():
            wanted.add(usage)
            self.collections[handle] = (data, maximum)
        self._register(self.registered - wanted, False)
        self._register(wanted - self.registered, True)

    def close(self):
        self.refresh(False)
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None

    def _update(self, source, mask):
        previous = self.states.get(source, 0)
        changed = previous ^ mask
        if not changed:
            return
        self.states[source] = mask
        while changed:
            bit = changed & -changed
            changed ^= bit
            # A mouse may deliver the same button through two collections.
            if not any(value & bit for other, value in self.states.items() if other != source):
                self.emit(bit.bit_length(), bool(mask & bit))

    def process(self, msg):
        if msg.hWnd != self.hwnd or not self.registered:
            return
        if msg.message == WM_INPUT_DEVICE_CHANGE:
            if msg.wParam == 2:  # GIDC_REMOVAL
                for source in list(self.states):
                    if source[0] == msg.lParam:
                        self._update(source, 0)
                        del self.states[source]
            self.refresh(True)
            return
        if msg.message != WM_INPUT:
            return
        header_size = c.sizeof(Header)
        length = w.UINT(len(self.buffer))
        read = user32.GetRawInputData(msg.lParam, RID_INPUT, self.buffer, c.byref(length), header_size)
        if read < 0 and len(self.buffer) < length.value <= 65536:
            self.buffer = c.create_string_buffer(length.value)
            read = user32.GetRawInputData(msg.lParam, RID_INPUT, self.buffer, c.byref(length), header_size)
        if read < header_size + 8:
            return
        header = Header.from_buffer(self.buffer)
        if header.kind == RIM_TYPEMOUSE and read >= header_size + 24:
            # RAWMOUSE.ulRawButtons is a state mask on supporting drivers.
            mask = struct.unpack_from("<I", self.buffer, header_size + 8)[0]
            self._update((header.device, 0), mask & ~0x1f)
        elif header.kind == RIM_TYPEHID and header.device in self.collections:
            data, maximum = self.collections[header.device]
            size, count = struct.unpack_from("<II", self.buffer, header_size)
            start = header_size + 8
            if not size or start + size * count > read:
                return
            for pos in range(start, start + size * count, size):
                usages = (w.USHORT * maximum)()
                n = w.ULONG(maximum)
                status = hid.HidP_GetUsages(0, 9, 0, usages, c.byref(n), data, c.byref(self.buffer, pos), size)
                if status == 0x00110000:  # HIDP_STATUS_SUCCESS
                    mask = 0
                    for button in usages[:n.value]:
                        if 6 <= button <= 255:
                            mask |= 1 << (button - 1)
                    self._update((header.device, self.buffer[pos]), mask)
