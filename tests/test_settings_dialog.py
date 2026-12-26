"""Settings interactions without sound devices, real files, or global hooks."""

import pytest
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

from velvi.config import ReaderSettings
from velvi.ui import settings_dialog as ui


@pytest.fixture
def dialog(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(ui, "list_custom_voices", lambda: [])
    dlg = ui.SettingsDialog(ReaderSettings(), ["anna", "alba", "george"])
    dlg.setAttribute(Qt.WA_DontShowOnScreen)
    dlg.show()
    app.processEvents()
    yield dlg
    dlg.close()
    app.processEvents()


def test_generator_download_feedback(dialog):
    dialog._show_create(True)
    dialog._methods.button(2).click()
    bar = dialog._prompt_progress
    assert bar.isHidden()
    dialog._sig_prompt_progress.emit(-1)
    assert bar.isVisible() and bar.maximum() == 0
    dialog._sig_prompt_progress.emit(53)
    assert bar.maximum() == 100 and bar.value() == 53
    dialog._on_prompt_voice_done("", "No connection")
    assert bar.isHidden() and dialog._gen_btn.isEnabled()


def test_pulse_morph_hover_tap_and_hide(dialog):
    eye = dialog.findChild(ui.VelviEye)
    assert eye.timer.isActive()
    eye.timer.stop()
    eye._start = eye._last = 0
    assert eye.star == 1
    for frame in range(1, 101):
        eye._advance(frame / 50, QPointF(130, 0))
    assert eye.star == 0 and eye.offset.x() > 10
    for frame in range(101, 108):
        eye._advance(frame / 50, QPointF(130, 0))
    assert eye.blink > 0.95
    for frame in range(108, 149):
        eye._advance(frame / 50, QPointF(0, 0))
    assert eye.star == 1 and eye.blink == 0
    QTest.mouseClick(eye, Qt.LeftButton)
    assert eye._click > 0
    for frame in range(1, 9):
        eye._advance(eye._click + frame / 60, QPointF())
    assert eye.blink > 0.9 and eye.star < 0.1
    dialog.hide()
    dialog.show()
    assert eye.timer.isActive() and eye.star == 1
    dialog.hide()
    assert not eye.timer.isActive()


def test_wordmark_beside_the_eye(dialog):
    wordmark = dialog.findChild(ui.VelviWordmark)
    assert wordmark.isVisible() and wordmark.accessibleName() == "Velvi"
    assert wordmark.x() == dialog._eye.x() + dialog._eye.width() + 9
    assert wordmark.letters.isValid()
    assert wordmark.parentWidget().rect().contains(wordmark.geometry())


def test_settings_exposes_pulse_to_windows(dialog):
    if QApplication.platformName() != "windows":
        pytest.skip("Native taskbar icons require the Windows Qt platform")
    import ctypes
    from ctypes import wintypes
    from PySide6.QtGui import QImage

    send_message = ctypes.WinDLL("user32").SendMessageW
    send_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    send_message.restype = wintypes.LPARAM
    for size in (0, 1):  # ICON_SMALL and ICON_BIG
        icon = send_message(int(dialog.winId()), 0x007F, size, 0)  # WM_GETICON
        assert icon
        image = QImage.fromHICON(icon)
        n = image.width()
        assert image.pixelColor(n // 2, n // 2).name() == "#004d8b"
        assert image.pixelColor(n // 4, n // 2).name() == "#03a5f5"


def test_pulse_icon_sizes_and_status(dialog):
    from velvi.ui.tray import ReaderTray, make_tray_icon
    idle = make_tray_icon()
    assert {16, 20, 24, 32, 48, 64} <= {s.width() for s in idle.availableSizes()}
    images = []
    for state in ("idle", "playing", "paused", "loading", "error"):
        image = make_tray_icon(state).pixmap(QSize(64, 64), 1.0).toImage()
        assert image.pixelColor(14, 32).name() == "#03a5f5"
        # The opening is near two o'clock. The rightmost point is covered.
        assert image.pixelColor(57, 17).alpha() == 0
        assert image.pixelColor(60, 32).alpha() > 200
        assert image not in images
        images.append(image)
    tray = ReaderTray("word", True, False)
    tray.set_status("preparing", "Preparing")
    assert tray._spin.isActive()
    before = tray.icon().cacheKey()
    tray._animate_loading()
    assert tray.icon().cacheKey() != before
    tray.sync_playback("playing")
    assert not tray._spin.isActive() and tray._status == "playing"
    tray.sync_playback("buffering")
    assert tray._spin.isActive()
    tray.set_status("idle", "Ready")
    assert not tray._spin.isActive()


def test_eye_waits_for_all_loading_tasks(dialog):
    eye = dialog._eye
    eye.offset = QPointF(10, 0)
    eye.star = 1.0
    dialog.set_engine_loading(True)
    assert eye.loading and 0 < eye.offset.x() < 10
    start = eye.offset.x()
    eye._advance(eye._last + .02, QPointF(-200, 100))
    assert 0 < eye.offset.x() < start and eye.offset.y() == 0
    dialog._preview_source = "anna"
    dialog.set_engine_loading(False)
    for _ in range(10):
        eye._advance(eye._last + .06, QPointF(200, 100))
    assert eye.loading and eye.offset.isNull()
    dialog._stop_preview()
    assert not eye.loading and eye.star == 0
    eye._advance(eye._last + .02, QPointF(-200, 100))
    assert eye.offset.x() < 0


def test_voice_filter_selection_and_save(dialog):
    d = dialog
    saved = []
    d.settings_saved.connect(lambda state, reload: saved.append((state, reload)))
    assert not d._save.isEnabled()
    d._voice_filter.setText("alba")
    assert d._voice_list.item(0).isHidden()
    assert d._selected_voice == "anna"
    item = d._voice_list.item(1)
    QTest.mouseClick(d._voice_list.viewport(), Qt.LeftButton, pos=d._voice_list.visualItemRect(item).center())
    assert d._selected_voice == "alba"
    d._voice_filter.setText("zzz")
    assert d._empty.isVisible()
    assert not saved
    d._save.click()
    assert saved[0][0].voice == "alba" and not saved[0][1]


def test_shortcut_conflict_and_cancel(dialog):
    class Hooks:
        def start_capture(self, cb):
            self.capture = cb

        def cancel_capture(self):
            self.capture = None

    d = dialog
    d._hooks = Hooks()
    d._nav.button(1).click()
    d._read_rec_btn.click()
    d._read_rec_btn.click()
    assert d._hooks.capture is None
    d._read_rec_btn.click()
    d._hooks.capture("mouse:xbutton1")
    assert not d._save.isEnabled()
    d._read_rec_btn.click()
    d._hooks.capture("key:0x41")
    assert d._pending_settings().read_trigger == "key:0x41"
    assert d._save.isEnabled()
    d._pause_rec_btn.click()
    d._nav.button(2).click()
    assert d._hooks.capture is None


def test_reset_is_staged_and_contextual_controls(dialog):
    d = dialog
    resets = []
    d._on_reset_positions = lambda: resets.append(True)
    d._nav.button(2).click()
    assert not d._font_row.isVisible()
    d._style_combo.setCurrentIndex(1)
    assert d._font_row.isVisible()
    d._hl_combo.setCurrentIndex(2)
    assert not d._font_row.isVisible()
    d._position_btn.click()
    d.reject()
    assert not resets


def test_engine_and_playback_commit_together(dialog):
    d = dialog
    results = []
    d.settings_saved.connect(lambda state, reload: results.append((state, reload)))
    d._speed_spin.setValue(1.25)
    d._vol_slider.setValue(66)
    d._threads_spin.setValue(5)
    d._save.click()
    state, reload = results[0]
    assert reload and (state.speed, state.volume, state.cpu_threads) == (1.25, 0.66, 5)


def test_soften_sounds_can_be_disabled_without_engine_reload(dialog):
    results = []
    dialog.settings_saved.connect(lambda state, reload: results.append((state, reload)))
    dialog._nav.button(2).click()
    assert dialog._soften.isChecked()
    dialog._soften.click()
    dialog._save.click()
    state, reload = results[0]
    assert not state.soften_sibilance and not reload
    assert state.volume == ReaderSettings().volume


def test_create_and_pages_fit_small_window(dialog):
    d = dialog
    d.resize(704, 480)
    assert d._add_voice.text().strip() == "Clone voice"
    d._add_voice.click()
    assert any(label.text() == "Clone voice" and label.isVisible() for label in d.findChildren(QLabel))
    for i in range(3):
        d._methods.button(i).click()
        QApplication.processEvents()
        assert d._forms[i].isVisible()
        assert d._method_text.text()
        if i == 1:
            assert d._mic_btn.visibleRegion().boundingRect().height() == d._mic_btn.height()
    d._back_btn.click()
    for i in range(4):
        d._nav.button(i).click()
        QApplication.processEvents()
        assert d._tabs.currentIndex() == i
        assert d._save.isVisible()
        for scroll in d.findChildren(QScrollArea):
            if scroll.isVisible():
                assert scroll.horizontalScrollBar().maximum() == 0


def test_preview_does_not_change_voice_and_stale_results_are_ignored(dialog, monkeypatch):
    d = dialog
    calls = []
    monkeypatch.setattr(ui.sd, "play", lambda *args: calls.append("play"))
    monkeypatch.setattr(ui.sd, "stop", lambda: calls.append("stop"))
    d._preview_source = "alba"
    token = d._preview_id
    d._play_preview(token, [0.0] * 500, 100, "")
    assert d._selected_voice == "anna"
    d._nav.button(1).click()
    d._play_preview(token, [0.0], 100, "")
    assert calls == ["play", "stop"]
