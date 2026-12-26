"""Exercise recording and playback without sending input to the user's apps."""

import ctypes as c
from types import SimpleNamespace
import struct

import pytest

from velvi import raw_mouse, win_hooks as hooks
from velvi.config import ReaderSettings, format_trigger_label, normalize_trigger, save_settings, load_settings


@pytest.fixture
def inputs(monkeypatch):
    events = []
    hook = hooks.GlobalInputHook(lambda: events.append("pause"), lambda: events.append("read"),
                                 lambda: True, debounce_s=0)
    monkeypatch.setattr(hooks.user32, "CallNextHookEx", lambda *args: 0)

    def key(vk, down=True, tag=0):
        info = hooks.KBDLLHOOKSTRUCT(vkCode=vk, dwExtraInfo=tag)
        return hook._keyboard_callback(0, hooks.WM_KEYDOWN if down else hooks.WM_KEYUP, c.addressof(info))

    def mouse(msg, data=0, tag=0):
        info = hooks.MSLLHOOKSTRUCT(mouseData=data << 16, dwExtraInfo=tag)
        return hook._mouse_callback(0, msg, c.addressof(info))

    return hook, key, mouse, events


def test_record_save_and_use_chord(inputs, tmp_path):
    hook, key, _, events = inputs
    hook.start_capture(events.append)
    assert key(0xA0) and key(0xA2) and key(0x52)
    assert key(0x52) and not events
    assert format_trigger_label(hook.capture_preview) == "Ctrl + Shift + R"
    assert key(0xA2, False) and key(0x52, False) and key(0xA0, False)
    assert events == ["key:0x11+key:0x10+key:0x52"]
    path = tmp_path / "prefs.json"
    save_settings(ReaderSettings(read_trigger=events.pop()), path)
    hook.update_triggers(load_settings(path).read_trigger, "none", "always")
    key(0xA3)
    key(0xA1)
    assert key(0x52) and key(0x52) and key(0x52, False)
    assert events == ["read"]


def test_competing_prefix_and_cancellation(inputs):
    hook, key, mouse, events = inputs
    hook.update_triggers("key:0x41+key:0x42", "key:0x41", "always")
    key(0x41)
    assert not events
    assert key(0x42)
    key(0x41, False)
    key(0x42, False)
    assert events == ["read"]
    key(0x41)
    key(0x41, False)
    assert events == ["read", "pause"]
    hook.start_capture(events.append)
    assert not mouse(hooks.WM_LBUTTONDOWN)
    mouse(hooks.WM_LBUTTONUP)
    assert key(0xA4)
    assert key(hooks.VK_ESCAPE)
    assert key(hooks.VK_ESCAPE, False) and key(0xA4, False)
    assert events[-1] is None
    assert not hook._held_keys and not hook._swallowed_keys


def test_extra_button_raw_packet_and_modifiers(inputs, monkeypatch):
    hook, key, _, events = inputs
    device = hook._raw
    device.hwnd = 42
    device.registered.add((1, 2))
    message = SimpleNamespace(hWnd=42, message=raw_mouse.WM_INPUT, lParam=123)
    size = c.sizeof(raw_mouse.Header)
    monkeypatch.setattr(raw_mouse.user32, "GetRawInputData", lambda *args: size + 24)

    def packet(mask):
        struct.pack_into("<I", device.buffer, size + 8, mask)
        device.process(message)

    hook.start_capture(events.append)
    key(0xA2)
    packet(0b11111)
    assert hook.capture_preview == "key:0x11"
    packet(1 << 5)
    assert format_trigger_label(hook.capture_preview) == "Ctrl + MB6"
    packet(0)
    key(0xA2, False)
    assert events == ["key:0x11+mouse:xbutton:3"]
    hook.update_triggers(events.pop(), "mouse:xbutton:5", "always")
    packet(1 << 5)
    packet(0)
    assert not events
    key(0xA3)
    packet(1 << 5)
    packet(1 << 5)
    packet(0)
    key(0xA3, False)
    packet(1 << 7)
    packet(0)
    assert events == ["read", "pause"]


def test_mouse_combinations_wheel_and_injected_events(inputs):
    hook, key, mouse, events = inputs
    hook.start_capture(events.append)
    assert key(0x43, tag=hooks.VELVI_INJECTED_TAG) == 0
    assert mouse(hooks.WM_MOUSEWHEEL, -120, hooks.VELVI_INJECTED_TAG) == 0
    assert not events
    assert mouse(hooks.WM_XBUTTONDOWN, 2)
    assert mouse(hooks.WM_RBUTTONDOWN)
    assert mouse(hooks.WM_RBUTTONUP)
    assert mouse(hooks.WM_XBUTTONUP, 2)
    assert events == ["mouse:right+mouse:xbutton2"]
    hook.start_capture(events.append)
    assert mouse(hooks.WM_MOUSEHWHEEL, -120)
    assert events[-1] == "mouse:wheelleft"
    assert not hook._held_mouse and not hook._swallowed_mouse


def test_companion_hid_accepts_button_usages_only(inputs, monkeypatch):
    hook, _, _, events = inputs
    raw = hook._raw
    raw.hwnd = 91
    raw.registered.add((12, 1))
    raw.collections[27] = (b"fixture", 4)
    message = SimpleNamespace(hWnd=91, message=raw_mouse.WM_INPUT, lParam=1)
    header = raw_mouse.Header.from_buffer(raw.buffer)
    header.kind, header.device = raw_mouse.RIM_TYPEHID, 27
    size = c.sizeof(header)
    struct.pack_into("<II4B", raw.buffer, size, 2, 2, 1, 9, 1, 0)
    monkeypatch.setattr(raw_mouse.user32, "GetRawInputData", lambda *args: size + 12)

    def usages(kind, page, collection, output, n, data, report, length):
        assert (kind, page, collection, length) == (0, 9, 0, 2)
        output[0] = c.string_at(report, length)[1]
        n._obj.value = int(output[0] != 0)
        return 0x00110000

    monkeypatch.setattr(raw_mouse.hid, "HidP_GetUsages", usages)
    hook.start_capture(events.append)
    raw.process(message)
    assert events == ["mouse:xbutton:6"]
    assert format_trigger_label(events[0]) == "MB9"
    assert not hook._held_mouse


def test_combo_validation_and_aliases():
    assert normalize_trigger("key:0x52+key:0xA3") == "key:0x11+key:0x52"
    assert normalize_trigger("mouse:xbutton:1") == "mouse:xbutton1"
    for invalid in ("none+key:0x42", "mouse:left", "key:0x11+key:0xa3", "mouse:xbutton:0", "key:0x41+"):
        assert not normalize_trigger(invalid)
