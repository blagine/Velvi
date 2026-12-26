"""System tray icon with dynamic status dot and full context menu."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

_STATUS_COLORS = {
    "loading": QColor(240, 185, 70),
    "idle": QColor(0, 152, 247),
    "preparing": QColor(90, 185, 255),
    "playing": QColor(62, 208, 128),
    "paused": QColor(240, 190, 75),
    "buffering": QColor(115, 190, 255),
    "finished": QColor(102, 205, 145),
    "error": QColor(232, 78, 86),
}


def make_tray_icon(status: str = "idle") -> QIcon:
    size = 64
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # Main blue blob
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 152, 247))
    p.drawEllipse(QPointF(30, 32), 25, 25)
    # Inner dark eye circle
    p.setBrush(QColor(0, 78, 124))
    p.drawEllipse(QPointF(33, 30), 10, 10)
    # Status badge dot in bottom-right
    dot = _STATUS_COLORS.get(status, _STATUS_COLORS["idle"])
    p.setBrush(QColor(15, 20, 28))
    p.drawEllipse(QPointF(49, 49), 11, 11)
    p.setBrush(dot)
    p.drawEllipse(QPointF(49, 49), 8, 8)
    p.end()
    return QIcon(pm)


class ReaderTray(QSystemTrayIcon):
    """Background system tray control for Velvi."""

    open_settings_requested = Signal()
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
        self.setToolTip("Velvi — Loading engine…")

        menu = QMenu()
        self._status_action = QAction("Status: Loading…", menu)
        self._status_action.setEnabled(False)
        menu.addAction(self._status_action)
        menu.addSeparator()

        settings_action = QAction("Open Settings…", menu)
        settings_action.triggered.connect(self.open_settings_requested.emit)
        menu.addAction(settings_action)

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

    def set_status(self, status_key: str, text: str) -> None:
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
