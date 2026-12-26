"""System tray icon with pupil status indicators and full context menu."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .pulse import BUSY, pulse_icon

_PLAYBACK_LABELS = {"playing": "Speaking", "paused": "Paused", "buffering": "Buffering…"}
_FRAMES = 20


@lru_cache(maxsize=32)
def make_tray_icon(status: str = "idle", frame: int = 0) -> QIcon:
    return pulse_icon(status, frame * 360 / _FRAMES)


class ReaderTray(QSystemTrayIcon):
    """Background system tray control for Velvi."""

    open_settings_requested = Signal()
    welcome_requested = Signal()
    highlight_mode_selected = Signal(str)
    follow_style_selected = Signal(str)
    auto_scroll_toggled = Signal(bool)
    startup_toggled = Signal(bool)
    test_read_requested = Signal()
    reload_engine_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        highlight_mode: str,
        auto_scroll: bool,
        start_with_windows: bool,
        follow_style: str = "on_screen",
        parent=None,
    ):
        super().__init__(make_tray_icon("loading"), parent)
        self._status = "loading"
        self._frame = 0
        self._spin = QTimer(self)
        self._spin.setInterval(50)
        self._spin.timeout.connect(self._animate_loading)
        self.setToolTip("Velvi — Loading engine…")

        menu = QMenu()
        self._status_action = QAction("Status: Loading…", menu)
        self._status_action.setEnabled(False)
        menu.addAction(self._status_action)
        menu.addSeparator()

        settings_action = QAction("Open Settings…", menu)
        settings_action.triggered.connect(self.open_settings_requested.emit)
        menu.addAction(settings_action)
        welcome = menu.addAction("Getting started…")
        welcome.triggered.connect(self.welcome_requested.emit)

        # Highlight mode submenu
        hl_menu = menu.addMenu("Highlight Mode")
        self._hl_group = QActionGroup(hl_menu)
        self._hl_group.setExclusive(True)
        self._hl_actions: dict[str, QAction] = {}
        for key, label in (("word", "Word"), ("sentence", "Sentence"), ("off", "Off (Blob Only)")):
            act = QAction(label, hl_menu, checkable=True)
            act.setChecked(key == highlight_mode)
            act.triggered.connect(lambda _checked=False, m=key: self.highlight_mode_selected.emit(m))
            self._hl_group.addAction(act)
            hl_menu.addAction(act)
            self._hl_actions[key] = act

        # Follow style submenu (On-Screen Flow vs Popup Reader)
        style_menu = menu.addMenu("Follow Style")
        self._style_group = QActionGroup(style_menu)
        self._style_group.setExclusive(True)
        self._style_actions: dict[str, QAction] = {}
        for key, label in (("on_screen", "On-Screen Flow"), ("popup", "Popup Reader Window")):
            act = QAction(label, style_menu, checkable=True)
            act.setChecked(key == follow_style)
            act.triggered.connect(lambda _checked=False, s=key: self.follow_style_selected.emit(s))
            self._style_group.addAction(act)
            style_menu.addAction(act)
            self._style_actions[key] = act

        self._auto_scroll_act = QAction("Auto-Scroll", menu, checkable=True)
        self._auto_scroll_act.setChecked(auto_scroll)
        self._auto_scroll_act.triggered.connect(self.auto_scroll_toggled.emit)
        menu.addAction(self._auto_scroll_act)

        self._startup_act = QAction("Start with Windows", menu, checkable=True)
        self._startup_act.setChecked(start_with_windows)
        self._startup_act.triggered.connect(self.startup_toggled.emit)
        menu.addAction(self._startup_act)

        menu.addSeparator()
        test_act = QAction("Test Read Sample", menu)
        test_act.triggered.connect(self.test_read_requested.emit)
        menu.addAction(test_act)

        reload_act = QAction("Reload Engine / Voice", menu)
        reload_act.triggered.connect(self.reload_engine_requested.emit)
        menu.addAction(reload_act)

        menu.addSeparator()
        quit_act = QAction("Quit", menu)
        quit_act.triggered.connect(self.quit_requested.emit)
        menu.addAction(quit_act)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_settings_requested.emit()

    def _animate_loading(self):
        self._frame = (self._frame + 1) % _FRAMES
        self.setIcon(make_tray_icon("loading", self._frame))

    def sync_playback(self, state: str) -> None:
        if state != self._status and state in _PLAYBACK_LABELS:
            self.set_status(state, _PLAYBACK_LABELS[state])

    def set_status(self, status_key: str, text: str) -> None:
        self._status = status_key
        if status_key in BUSY:
            if not self._spin.isActive():
                self._frame = 0
                self.setIcon(make_tray_icon("loading"))
                self._spin.start()
        else:
            self._spin.stop()
            self.setIcon(make_tray_icon(status_key))
        self._status_action.setText(f"Status: {text}")
        self.setToolTip(f"Velvi — {text}")

    def sync_preferences(
        self,
        highlight_mode: str,
        auto_scroll: bool,
        start_with_windows: bool,
        follow_style: str | None = None,
    ) -> None:
        act = self._hl_actions.get(highlight_mode)
        if act is not None:
            act.setChecked(True)
        if follow_style is not None:
            sact = self._style_actions.get(follow_style)
            if sact is not None:
                sact.setChecked(True)
        self._auto_scroll_act.setChecked(auto_scroll)
        self._startup_act.setChecked(start_with_windows)
