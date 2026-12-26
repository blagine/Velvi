"""Non-activating hover labels for the floating reader."""

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLayout, QVBoxLayout, QWidget


class ControlHint(QWidget):
    def __init__(self, player):
        # The player never takes focus. Native tooltip events can be suppressed
        # while the document underneath it belongs to the active application.
        super().__init__(player, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("""
            QLabel { color: #f4f7ff; font: 600 13px "Segoe UI"; }
            #detail { color: #bdcbe2; font: 12px "Segoe UI"; }
            #shortcut { background: #2b3756; color: #c3ceff; border-radius: 5px;
                        padding: 2px 6px; font: bold 11px "Segoe UI"; }
        """)
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SetFixedSize)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.title = QLabel()
        self.shortcut = QLabel(objectName="shortcut")
        self.detail = QLabel(objectName="detail")
        row.addWidget(self.title)
        row.addWidget(self.shortcut)
        layout.addLayout(row)
        layout.addWidget(self.detail)
        self._last = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor("#485774"))
        p.setBrush(QColor("#151c2c"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)
        p.end()

    def present(self, anchor: QPoint, alternate_x: int, title: str, detail="", shortcut=""):
        """Right-align to the anchor, flipping across the player near the left edge."""
        key = (anchor, alternate_x, title, detail, shortcut)
        if self.isVisible() and self._last == key:
            return
        self._last = key
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.shortcut.setText(shortcut)
        self.shortcut.setVisible(bool(shortcut) and shortcut != "Unbound")
        self.ensurePolished()
        self.layout().activate()
        player = self.parentWidget()
        screen = QGuiApplication.screenAt(player.geometry().center()) or player.screen()
        bounds = screen.availableGeometry().adjusted(6, 6, -6, -6)
        x = anchor.x() - self.width()
        if x < bounds.left():
            x = alternate_x
        y = anchor.y() - self.height() // 2
        self.move(max(bounds.left(), min(x, bounds.right() - self.width() + 1)),
                  max(bounds.top(), min(y, bounds.bottom() - self.height() + 1)))
        if not self.isVisible():
            self.show()
