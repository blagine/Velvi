"""Settings interactions without sound devices, real files, or global hooks."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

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


def test_create_and_pages_fit_small_window(dialog):
    d = dialog
    d.resize(704, 480)
    d._add_voice.click()
    for i in range(3):
        d._methods.button(i).click()
        QApplication.processEvents()
        assert d._forms[i].isVisible()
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
