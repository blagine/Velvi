"""First launch and the tray's Getting started window."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QFrame, QGridLayout, QHBoxLayout, QProgressBar, QVBoxLayout

from ..config import format_trigger_label
from .pulse import pulse_icon
from .settings_widgets import STYLE, VelviEye, VelviWordmark, button, label


class WelcomeDialog(QDialog):
    sample_requested = Signal()
    shortcuts_requested = Signal()
    retry_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, settings, *, compact=False):
        super().__init__()
        self.compact = compact
        self.setWindowTitle("Velvi" if compact else "Getting started with Velvi")
        self.setWindowIcon(pulse_icon())
        self.setStyleSheet(STYLE + """
            QFrame#Bindings { background: #1d2434; border-radius: 12px; }
            QLabel#Key { color: #ade3ff; background: #243e5e; border-radius: 6px;
                         padding: 5px 10px; font-weight: 700; }
            QLabel#State { color: #8fdbff; font-weight: 600; }
            QPushButton#Link { color: #a7bcff; border: none; padding: 0; background: transparent; }
            QPushButton#Link:hover { color: #d9e7ff; }
        """)
        self.setFixedWidth(476)
        self.setMinimumHeight(222 if compact else 448)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 22)
        layout.setSpacing(12)
        brand = QHBoxLayout()
        self.eye = VelviEye()
        brand.addWidget(self.eye)
        brand.addWidget(VelviWordmark())
        brand.addStretch()
        self.state = label("", "State")
        brand.addWidget(self.state)
        layout.addLayout(brand)
        layout.addSpacing(2)
        self.heading = label("Listen to selected text", "Heading")
        layout.addWidget(self.heading)
        read = format_trigger_label(settings.read_trigger, short=True)
        intro = (f"Select a passage in any app, then press {read}." if read != "Unbound"
                 else "Choose a read shortcut to listen to text in other apps.")
        self.intro = label(intro)
        layout.addWidget(self.intro)

        bindings = QFrame()
        bindings.setObjectName("Bindings")
        grid = QGridLayout(bindings)
        grid.setContentsMargins(15, 14, 16, 14)
        grid.setSpacing(10)
        side = {"mouse:xbutton2": "Forward side button", "mouse:xbutton1": "Back side button"}
        for i, (binding, action) in enumerate(((settings.read_trigger, "Read or stop"),
                                               (settings.pause_trigger, "Pause or resume"))):
            key = label(format_trigger_label(binding, short=True), "Key")
            key.setAlignment(Qt.AlignCenter)
            grid.addWidget(key, i, 0)
            grid.addWidget(label(action, "Title"), i, 1)
            grid.addWidget(label(side.get(binding, ""), "Hint"), i, 2, Qt.AlignRight)
        grid.setColumnStretch(1, 1)
        layout.addWidget(bindings)
        shortcuts = button("Change shortcuts", self.shortcuts_requested.emit, "Link", "keys")
        layout.addWidget(shortcuts, 0, Qt.AlignLeft)
        self.guide = (self.heading, self.intro, bindings, shortcuts)
        self.detail = label("", "Notice")
        self.detail.setWordWrap(True)
        self.detail.setMaximumHeight(60)
        layout.addWidget(self.detail)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Reader preparation")
        layout.addWidget(self.progress)
        layout.addStretch()
        footer = QFrame()
        footer.setObjectName("Footer")
        actions = QHBoxLayout(footer)
        actions.setContentsMargins(0, 16, 0, 0)
        self.dismiss = button("Close to tray", self.reject, "Ghost")
        actions.addWidget(self.dismiss)
        actions.addStretch()
        self.action = button("Hear a sample", self._act, "Primary")
        actions.addWidget(self.action)
        layout.addWidget(footer)
        self.set_status("loading", "Getting your voice ready…")

    def set_status(self, status, text, percent=-1, pending=False):
        self._pending = pending
        self._failed = status == "error"
        loading = status == "loading"
        for widget in self.guide:
            widget.setVisible(not self.compact or not pending)
        self.eye.set_loading(loading)
        self.progress.setVisible(loading)
        self.progress.setRange(0, 100 if percent >= 0 else 0)
        if percent >= 0:
            self.progress.setValue(percent)
        state = "Read queued" if pending else "Getting ready…" if loading else "Ready to read"
        self.state.setText("Needs attention" if self._failed else state)
        detail = text if loading or self._failed else (
            "Speech runs on your device. Double-click Velvi in the system tray to choose a voice.")
        self.detail.setText(detail if len(detail) < 135 else detail[:131] + "…")
        self.detail.setToolTip(detail)
        self.action.setText("Cancel read" if pending else "Try again" if self._failed else "Hear a sample")
        self.dismiss.setVisible(not pending)
        if not self.isVisible() or self.compact:
            self.adjustSize()

    def _act(self):
        if self._pending:
            self.cancel_requested.emit()
        elif self._failed:
            self.retry_requested.emit()
        else:
            self.sample_requested.emit()
