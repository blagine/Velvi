"""Shared native controls for the Velvi preferences window."""

import math
from functools import lru_cache

from PySide6.QtCore import QTimer, QPointF, QRectF, Qt, QSize
from PySide6.QtGui import QCursor, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractSpinBox, QSpinBox, QDoubleSpinBox, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

_PATHS = {
    "voices": "M3 10v4 M7.5 6v12 M12 3v18 M16.5 7v10 M21 10v4",
    "keys": "M4 5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2Z M6 9h.1 M10 9h.1 M14 9h.1 M18 9h.1 M6 12h.1 M10 12h.1 M14 12h.1 M18 12h.1 M8 15.5h8",
    "playback": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M10 8.5l5.5 3.5-5.5 3.5Z",
    "engine": "M5 5h14v14H5Z M9 9h6v6H9Z M9 2v3 M15 2v3 M9 19v3 M15 19v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3",
    "add": "M12 5v14 M5 12h14",
    "back": "M20 12H4 M11 5l-7 7 7 7",
    "search": "M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M16 16l5 5",
    "folder": "M3 6q0-2 2-2h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2Z M3 10h18",
    "trash": "M3 6h18 M9 6V3h6v3 M5.5 6l1 15h11l1-15 M10 10v7 M14 10v7",
    "play": "M7.5 5 Q7.5 3 9 4 L20 11 Q21.5 12 20 13 L9 20 Q7.5 21 7.5 19Z",
    "stop": "M6 6h12v12H6Z",
    "check": "M4 12l5 5L20 6",
    "mic": "M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0Z M5 10v1a7 7 0 0 0 14 0v-1 M12 18v4",
    "spark": "M10 4q1 8 8 9-7 1-8 9-1-8-8-9 7-1 8-9Z M19 2v6 M16 5h6",
    "reset": "M4 10a8 8 0 1 1 1 7 M4 4v6h6",
}


@lru_cache(maxsize=96)
def icon(name: str, color: str = "#b8c5dc", size: int = 18) -> QIcon:
    fill = color if name in ("play", "stop") else "none"
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
           f'<path d="{_PATHS[name]}" fill="{fill}" stroke="{color}" stroke-width="2" '
           f'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    pix = QPixmap(size * 3, size * 3)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pix.setDevicePixelRatio(3)
    return QIcon(pix)


def label(text="", role=""):
    item = QLabel(text)
    item.setTextFormat(Qt.PlainText)
    item.setObjectName(role)
    return item


def button(text, callback, role="", glyph="", hint=""):
    btn = QPushButton((" " if glyph and text and role != "Nav" else "") + text)
    btn.setAutoDefault(False)
    btn.setObjectName(role)
    btn.setCursor(Qt.PointingHandCursor)
    if glyph:
        btn.setIcon(icon(glyph, "#ffffff" if role == "Primary" else "#b9c9df"))
        btn.setIconSize(QSize(17, 17))
    if hint:
        btn.setToolTip(hint)
        btn.setAccessibleName(hint)
    if callback:
        btn.clicked.connect(callback)
    return btn


class Stepper(QFrame):
    """Keep direct numeric entry and provide large, explicit step targets."""

    def __init__(self, low, high, step, value, suffix):
        super().__init__()
        self.setObjectName("Stepper")
        self.setFixedWidth(144)
        bar = QHBoxLayout(self)
        bar.setSpacing(0)
        bar.setContentsMargins(2, 0, 2, 0)
        field = QSpinBox() if isinstance(step, int) else QDoubleSpinBox()
        field.setRange(low, high)
        field.setSingleStep(step)
        field.setSuffix(suffix)
        field.setValue(value)
        field.setButtonSymbols(QAbstractSpinBox.NoButtons)
        field.setAlignment(Qt.AlignCenter)
        field.setMinimumWidth(0)
        field.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.field = field
        self.setFocusProxy(field)
        dec = button("−", field.stepDown, "Step", hint="Decrease")
        inc = button("+", field.stepUp, "Step", hint="Increase")
        for action in (dec, inc):
            action.setAutoRepeat(True)
            action.setFixedWidth(32)
        bar.addWidget(dec)
        bar.addWidget(field, 1)
        bar.addWidget(inc)

    def value(self):
        return self.field.value()

    def setValue(self, value):
        self.field.setValue(value)


class AudioDrop(QFrame):
    def __init__(self, choose, load):
        super().__init__()
        self.setObjectName("Drop")
        self.setAcceptDrops(True)
        self.load = load
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 25, 18, 25)
        layout.setSpacing(10)
        mark = label()
        mark.setPixmap(icon("voices", "#77cfff", 34).pixmap(QSize(34, 34)))
        layout.addWidget(mark, alignment=Qt.AlignCenter)
        layout.addWidget(label("Drop an audio file here", "Title"), alignment=Qt.AlignCenter)
        layout.addWidget(label("WAV, FLAC or OGG", "Hint"), alignment=Qt.AlignCenter)
        layout.addWidget(button("Choose file", choose, "Accent", "folder"), alignment=Qt.AlignCenter)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith((".wav", ".wave", ".flac", ".ogg")):
            event.acceptProposedAction()

    def dropEvent(self, event):
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self.load(event.mimeData().urls()[0].toLocalFile())


class Switch(QCheckBox):
    def __init__(self, checked):
        super().__init__()
        self.setChecked(checked)
        self.setFixedSize(44, 28)
        self.setCursor(Qt.PointingHandCursor)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if not self.isEnabled():
            p.setOpacity(0.4)
        if self.hasFocus():
            p.setPen(QPen(QColor("#badbff"), 1.5))
            p.drawRoundedRect(QRectF(1, 1, 42, 26), 13, 13)
            p.setPen(Qt.NoPen)
        color = QColor("#657fe1" if self.isChecked() else "#475166")
        p.setBrush(color.lighter(115) if self.underMouse() else color)
        p.drawRoundedRect(QRectF(3, 3, 38, 22), 11, 11)
        p.setBrush(QColor("white"))
        p.drawEllipse(QPointF(30 if self.isChecked() else 14, 14), 8, 8)
        p.end()


class Choice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setPen(QPen(QColor("#aab9d2"), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.translate(self.width() - 17, self.height() / 2)
        p.drawPolyline([QPointF(-4, -2), QPointF(0, 2), QPointF(4, -2)])
        p.end()

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class VelviEye(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(42, 42)
        self.offset = QPointF()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._look)

    def showEvent(self, event):
        self.timer.start(33)

    def hideEvent(self, event):
        self.timer.stop()

    def _look(self):
        pos = self.mapFromGlobal(QCursor.pos()) - self.rect().center()
        distance = math.hypot(pos.x(), pos.y())
        delta = QPointF(pos) * (4.7 / max(90, distance)) - self.offset
        if delta.manhattanLength() > 0.03:
            self.offset += delta * 0.36
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#657fe1"), 2.5, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(QRectF(2, 2, 38, 38), 45 * 16, 294 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#03a0f0"))
        p.drawEllipse(QPointF(21, 21), 15, 15)
        p.setBrush(QColor("#005fa3"))
        p.drawEllipse(QPointF(21, 21) + self.offset, 5, 5)
        p.end()


class VoiceMark(QWidget):
    def __init__(self, name):
        super().__init__()
        self.setFixedSize(36, 36)
        self.phase = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._pulse)
        self.seed = sum((i + 1) * ord(c) for i, c in enumerate(name))

    def _pulse(self):
        self.phase += 0.25
        self.update()

    def set_playing(self, playing):
        if playing and not self.timer.isActive():
            self.timer.start(35)
        elif not playing and self.timer.isActive():
            self.timer.stop()
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        tones = ("#69c7ff", "#96a5ff", "#6fdecf", "#bdabff", "#68b7ff")
        color = QColor(tones[(self.seed // 11) % len(tones)])
        p.setBrush(color.darker(335))
        p.drawEllipse(QPointF(18, 18), 18, 18)
        p.setPen(QPen(color, 2.6, Qt.SolidLine, Qt.RoundCap))
        for i in range(5):
            x = 10 + 4 * i
            h = 2 + (self.seed >> (2 * i)) % 3 + (0, 3, 5, 3, 0)[i]
            if self.timer.isActive():
                h = 6 + 4 * math.sin(self.phase + i * 1.75)
            p.drawLine(QPointF(x, 18 - h), QPointF(x, 18 + h))
        p.end()


class WaveArt(QWidget):
    """The short waveform at the foot of the navigation rail."""
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i in range(16):
            color = QColor("#657fe1" if i < 8 else "#03a0f0")
            color.setAlpha(45 + 6 * abs(i - 8))
            p.setPen(QPen(color, 1.1))
            path = QPainterPath()
            for x in range(0, self.width() + 3, 2):
                y = 50 + (i - 8) * 2 + 18 * math.sin(x / 35 + i / 5) + 9 * math.sin(x / 21 - i / 12)
                if x:
                    path.lineTo(x, y)
                else:
                    path.moveTo(x, y)
            p.drawPath(path)
        p.end()


def scroll_page():
    outer = QScrollArea()
    outer.setWidgetResizable(True)
    outer.setFrameShape(QFrame.NoFrame)
    outer.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body = QWidget()
    lay = QVBoxLayout(body)
    lay.setContentsMargins(0, 0, 10, 8)
    lay.setSpacing(0)
    outer.setWidget(body)
    return outer, lay


def section(layout, title):
    if layout.count():
        layout.addSpacing(18)
    layout.addWidget(label(title, "Section"))
    layout.addSpacing(5)


def row(layout, title, control, detail="", extra=None):
    container = QFrame()
    container.setObjectName("Row")
    line = QHBoxLayout(container)
    line.setContentsMargins(0, 10, 1, 10)
    line.setSpacing(10)
    words = QVBoxLayout()
    words.setSpacing(3)
    words.addWidget(label(title, "Title"))
    if detail:
        note = label(detail, "Hint")
        note.setWordWrap(True)
        words.addWidget(note)
    line.addLayout(words, 1)
    control.setAccessibleName(title)
    line.addWidget(control)
    if extra:
        line.addWidget(extra)
    layout.addWidget(container)
    return container


class ElidedLabel(QLabel):
    def __init__(self, text):
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setToolTip(text)
        self.setTextFormat(Qt.PlainText)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(self.palette().windowText().color())
        p.drawText(self.rect(), Qt.AlignVCenter, self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width()))
        p.end()


STYLE = """
QDialog, QScrollArea, QScrollArea > QWidget > QWidget { background: #161923; }
QWidget { font-family: "Segoe UI"; font-size: 14px; color: #ebeff9; }
QLabel { background: transparent; border: none; }
QFrame#Rail { background: #10131c; border-right: 1px solid #262d3d; }
QLabel#Brand { font-weight: 700; font-size: 23px; }
QLabel#Heading { font-size: 25px; font-weight: 700; }
QLabel#Title { font-weight: 600; }
QLabel#Hint { color: #9aaac1; font-size: 13px; }
QLabel#Section { color: #96b4ff; font-weight: 600; font-size: 13px; }
QLabel#Notice { color: #96c6ff; font-size: 13px; }
QFrame#Footer { border-top: 1px solid #2a3040; }
QFrame#Row { border-bottom: 1px solid #252b3a; }
QPushButton, QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    border: 1px solid #363e50; border-radius: 8px; background: #212735;
    min-height: 34px; padding: 0 12px;
}
QPushButton { font-weight: 600; }
QPushButton:hover, QComboBox:hover { background: #2c3549; border-color: #516079; }
QPushButton:pressed { background: #303f59; }
QPushButton:disabled, QComboBox:disabled { color: #738198; background: #202432; border-color: #2a3040; }
QPushButton#Nav { text-align: left; padding: 0 13px; min-height: 41px; border: none;
                  background: transparent; color: #aebbd0; }
QPushButton#Nav:hover, QPushButton#Ghost:hover { background: #202634; }
QPushButton#Nav:checked { background: #21375d; color: #9cd8ff; }
QPushButton#Ghost { background: transparent; border-color: transparent; color: #b6c3d9; }
QPushButton#Primary { background: #516bda; border-color: #6483f9; color: white; padding: 0 17px; }
QPushButton#Primary:hover { background: #607bee; }
QPushButton#Primary:pressed { background: #435dc2; }
QPushButton#Primary:disabled { background: #313c60; border-color: #354263; color: #8996b3; }
QPushButton:checked { background: #26375b; border-color: #6387e8; color: #c4d9ff; }
QPushButton#Accent { background: #253f69; color: #cae7ff; border-color: #395b98; }
QPushButton#Accent:hover { background: #335089; }
QPushButton#Icon { padding: 0; min-width: 34px; }
QPushButton#Play, QPushButton#Delete { border: none; border-radius: 16px;
    min-width: 32px; max-width: 32px; min-height: 32px; max-height: 32px; padding: 0;
    background: #30394d; }
QPushButton#Delete { background: transparent; }
QPushButton#Play:hover { background: #4965bc; }
QPushButton#Delete:hover { background: #7c3348; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {
    border: 1px solid #89aaff;
}
QComboBox { padding-right: 16px; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox QAbstractItemView { background: #22293a; color: #ecf2ff; border: 1px solid #3c475d;
     outline: none; selection-background-color: #354d82; selection-color: white; }
QListWidget { outline: none; border: none; background: transparent; }
QListWidget::item, QListWidget::item:selected { background: transparent; }
QFrame#Voice { border-radius: 10px; background: #1d2330; border: 1px solid transparent; }
QFrame#Voice:hover { background: #252e3e; }
QFrame#Voice[chosen="true"] { background: #1b3555; border: 1px solid #339be6; }
QSlider::groove:horizontal { background: #3b4355; height: 5px; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #7898ff; border-radius: 2px; }
QSlider::handle:horizontal { background: #d3e3ff; width: 15px; margin: -5px 0; border-radius: 7px; }
QProgressBar { background: #353e51; border: none; border-radius: 4px; max-height: 8px; }
QProgressBar::chunk { background: #64c3ff; border-radius: 4px; }
QFrame#Stepper { background: #212735; border: 1px solid #363e50; border-radius: 9px; }
QFrame#Drop { background: #1b2539; border: 1px dashed #425f94; border-radius: 14px; }
QSpinBox, QDoubleSpinBox { background: transparent; border: none; padding: 0; min-height: 32px; }
QPushButton#Step { color: #9bc8ff; background: transparent; border: none; font-size: 18px; padding: 0; }
QPushButton#Step:hover { background: #334568; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #424e68; border-radius: 3px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #6784d0; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""
