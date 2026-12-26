"""Native highlight controls. Previews use the same painter as both readers."""

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QConicalGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QDialog, QHBoxLayout, QLineEdit,
    QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

from ..config import DEFAULT_TINT, HIGHLIGHT_STYLES
from .settings_widgets import STYLE, button, label
from .word_tint import paint_word_tint

PRESETS = (
    ("Blue", DEFAULT_TINT), ("Sky", "#40ceff"), ("Mint", "#21d6a2"),
    ("Lime", "#a4dc48"), ("Honey", "#ffca37"), ("Tangerine", "#ff8d47"),
    ("Coral", "#ff6070"), ("Pink", "#f073c2"), ("Lilac", "#aa83ff"),
    ("Iris", "#748bff"),
)


def _wheel(p, center, radius, value=1.0):
    rainbow = QConicalGradient(center, 0)
    for i in range(13):
        rainbow.setColorAt(i / 12, QColor.fromHsv(i * 30 % 360, 255, 255))
    white = QRadialGradient(center, radius)
    white.setColorAt(0, Qt.white)
    white.setColorAt(1, QColor(255, 255, 255, 0))
    p.setPen(Qt.NoPen)
    for brush in (rainbow, white, QColor(0, 0, 0, round(255 * (1 - value)))):
        p.setBrush(brush)
        p.drawEllipse(center, radius, radius)


class ColorWheel(QWidget):
    changed = Signal()

    def __init__(self, color):
        super().__init__()
        self.setFixedSize(208, 208)
        self.setCursor(Qt.CrossCursor)
        self.color = QColor(color)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h, s, v, _ = self.color.getHsvF()
        center = QRectF(self.rect()).center()
        _wheel(p, center, 96, v)
        pos = center + QPointF(math.cos(h * math.tau), -math.sin(h * math.tau)) * (s * 96)
        p.setBrush(self.color)
        p.setPen(QPen(QColor("#16203a"), 4))
        p.drawEllipse(pos, 6, 6)
        p.setPen(QPen(Qt.white, 2))
        p.drawEllipse(pos, 6, 6)
        p.end()

    def mousePressEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            d = event.position() - QRectF(self.rect()).center()
            angle = math.atan2(-d.y(), d.x()) / math.tau % 1
            saturation = min(1., math.hypot(d.x(), d.y()) / 96)
            self.color.setHsvF(angle, saturation, self.color.valueF())
            self.changed.emit()
            self.update()

    mouseMoveEvent = mousePressEvent


class ColorPicker(QDialog):
    def __init__(self, parent, color):
        super().__init__(parent)
        self.setWindowTitle("Custom color")
        self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 18)
        layout.setSpacing(12)
        self.wheel = ColorWheel(color)
        layout.addWidget(self.wheel, 0, Qt.AlignCenter)
        self.value = QSlider(Qt.Horizontal)
        self.value.setAccessibleName("Brightness")
        self.value.setRange(0, 255)
        self.value.setValue(self.wheel.color.value())
        layout.addWidget(label("Brightness", "Title"))
        layout.addWidget(self.value)
        row = QHBoxLayout()
        self.chip = label()
        self.chip.setFixedSize(30, 30)
        row.addWidget(self.chip)
        self.hex = QLineEdit()
        self.hex.setAccessibleName("Hex color")
        self.hex.setMaxLength(7)
        row.addWidget(self.hex)
        layout.addLayout(row)
        actions = QHBoxLayout()
        actions.addWidget(button("Cancel", self.reject, "Ghost"))
        self.apply = button("Use color", self.accept, "Primary")
        self.apply.setDefault(True)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        self.wheel.changed.connect(self._refresh)
        self.value.valueChanged.connect(self._brightness)
        self.hex.textEdited.connect(self._typed)
        self._refresh()

    def _brightness(self, value):
        c = self.wheel.color
        c.setHsv(c.hsvHue(), c.hsvSaturation(), value)
        self._refresh()

    def _typed(self, text):
        digits = text.removeprefix("#")
        valid = len(digits) == 6 and all(c in "0123456789abcdefABCDEF" for c in digits)
        self.apply.setEnabled(valid)
        if valid:
            self.wheel.color = QColor("#" + digits)
            self.value.blockSignals(True)
            self.value.setValue(self.wheel.color.value())
            self.value.blockSignals(False)
            self._refresh(typed=True)

    def _refresh(self, *, typed=False):
        color = self.wheel.color.name()
        self.wheel.update()
        self.chip.setStyleSheet(f"background: {color}; border-radius: 15px;")
        if not typed:
            self.hex.setText(color.upper())
            self.apply.setEnabled(True)


class Swatch(QAbstractButton):
    def __init__(self, name, color=None):
        super().__init__()
        self.color = color
        self.setFixedSize(30, 32)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(name)
        self.setAccessibleName(name)
        self.setCheckable(color is not None)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        center = QRectF(self.rect()).center()
        if self.isChecked() or self.hasFocus() or self.underMouse():
            p.setPen(QPen(QColor("#e3eaff" if self.isChecked() else "#859bc9"), 1.6))
            p.drawEllipse(center, 13.5, 13.5)
        p.setPen(Qt.NoPen)
        if self.color:
            p.setBrush(QColor(self.color))
            p.drawEllipse(center, 10.5, 10.5)
        else:
            _wheel(p, center, 11)
            p.setBrush(QColor("#232d41"))
            p.setPen(QPen(QColor("#bac9e3"), 1))
            p.drawEllipse(QPointF(23, 8), 5.7, 5.7)
            p.drawLine(20, 8, 26, 8)
            p.drawLine(23, 5, 23, 11)
        p.end()


class StyleTile(QAbstractButton):
    def __init__(self, style, editor):
        super().__init__(editor)
        self.style_name = style
        self.setText(style.title())
        self.setAccessibleName(self.text())
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(76, 57)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        p.setBrush(QColor("#213455" if self.isChecked() else "#262f41" if self.underMouse() else "#1e2533"))
        p.setPen(QPen(QColor("#80bcff"), 1.4) if self.isChecked() or self.hasFocus() else Qt.NoPen)
        p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 9, 9)
        font = self.font()
        font.setPixelSize(14)
        font.setWeight(font.Weight.DemiBold)
        p.setFont(font)
        w = p.fontMetrics().horizontalAdvance(self.text())
        paint_word_tint(p, QRectF((rect.width()-w)/2, rect.center().y()-9, w, 18),
                        style=self.style_name, color=self.parentWidget().color, hover=self.parentWidget().hover)
        p.setPen(QColor("#f3f6ff"))
        p.drawText(rect, Qt.AlignCenter, self.text())
        p.end()


class ArtEditor(QWidget):
    changed = Signal()

    def __init__(self, title, style, color, *, hover=False):
        super().__init__()
        self.hover = hover
        self.color = color
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        header = QHBoxLayout()
        header.addWidget(label(title, "Title"))
        header.addStretch()
        self.chip = label()
        self.chip.setFixedSize(12, 12)
        header.addWidget(self.chip)
        self.code = label("", "Hint")
        header.addWidget(self.code)
        layout.addLayout(header)
        tiles = QHBoxLayout()
        tiles.setSpacing(6)
        self.styles = QButtonGroup(self)
        for index, name in enumerate(HIGHLIGHT_STYLES):
            tile = StyleTile(name, self)
            self.styles.addButton(tile, index)
            tiles.addWidget(tile)
        self.styles.idClicked.connect(self._style_changed)
        layout.addLayout(tiles)
        colors = QHBoxLayout()
        colors.setSpacing(6)
        self.swatches = []
        self.palette_buttons = QButtonGroup(self)
        self.palette_buttons.setExclusive(False)
        self.palette_buttons.buttonClicked.connect(self._preset_changed)
        for name, shade in PRESETS:
            swatch = Swatch(name, shade)
            self.palette_buttons.addButton(swatch)
            self.swatches.append(swatch)
            colors.addWidget(swatch)
        self.custom = Swatch("Custom color")
        self.custom.clicked.connect(self._pick)
        colors.addWidget(self.custom)
        colors.addStretch()
        layout.addLayout(colors)
        self.styles.button(HIGHLIGHT_STYLES.index(style)).setChecked(True)
        self.set_color(color)

    @property
    def selected_style(self):
        return HIGHLIGHT_STYLES[self.styles.checkedId()]

    def _style_changed(self, index):
        self.changed.emit()

    def _preset_changed(self, swatch):
        self.set_color(swatch.color)

    def set_color(self, color):
        self.color = color
        self.code.setText(color.upper())
        self.chip.setStyleSheet(f"background: {color}; border-radius: 6px;")
        for swatch in self.swatches:
            swatch.setChecked(swatch.color == color)
        for tile in self.styles.buttons():
            tile.update()
        self.changed.emit()

    def reset(self):
        self.styles.button(0).setChecked(True)
        self.set_color(DEFAULT_TINT)

    def _pick(self):
        picker = ColorPicker(self, self.color)
        if picker.exec():
            self.set_color(picker.wheel.color.name())
        picker.deleteLater()


class HighlightPreview(QWidget):
    def __init__(self, spoken, hover):
        super().__init__()
        self.spoken, self.hover = spoken, hover
        self.setFixedHeight(74)
        self.setMouseTracking(True)
        self._cursor = None
        spoken.changed.connect(self.update)
        hover.changed.connect(self.update)

    def mouseMoveEvent(self, event):
        self._cursor = event.position()
        self.update()

    def leaveEvent(self, event):
        self._cursor = None
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#10141e"))
        p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        font = self.font()
        font.setPixelSize(19)
        p.setFont(font)
        words = "Every voice tells a story.".split()
        widths = [p.fontMetrics().horizontalAdvance(word) for word in words]
        x = (self.width() - sum(widths) - 10*(len(words)-1)) / 2
        for i, (word, width) in enumerate(zip(words, widths)):
            rect = QRectF(x, 25, width, 24)
            if i == 1:
                paint_word_tint(p, rect, style=self.spoken.selected_style, color=self.spoken.color)
            elif (rect.adjusted(-5,-6,5,6).contains(self._cursor) if self._cursor else i == 4):
                paint_word_tint(p, rect, hover=True, style=self.hover.selected_style, color=self.hover.color)
            p.setPen(QColor("#edf2ff"))
            p.drawText(rect, Qt.AlignCenter, word)
            x += width + 10
        p.end()
