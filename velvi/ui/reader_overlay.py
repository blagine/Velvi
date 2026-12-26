"""Follow-along frosted reader overlay with Word/Sentence/Off highlights, smart auto-scroll, and click-to-seek."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import math
import time

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QVBoxLayout,
    QWidget,
)

from ..config import ReaderSettings
from ..text_segments import TextSegment
from .word_tint import paint_word_tint


@dataclass
class _LaidWord:
    seg_idx: int
    word_idx: int
    text: str
    rect: QRectF


class WordFlowWidget(QWidget):
    """Custom word-layout canvas providing razor-sharp Word/Sentence highlights and click-to-seek."""

    word_clicked = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._segments: list[TextSegment] = []
        self._laid_words: list[_LaidWord] = []
        self._word_lookup: dict[tuple[int, int], _LaidWord] = {}
        self._seg_words: dict[int, list[_LaidWord]] = {}
        self._active_seg = -1
        self._active_word = -1
        self._hovered_key: tuple[int, int] | None = None
        self._highlight_mode = "word"
        self.appearance = ReaderSettings()
        self._layout_width = 0

        self._font = QFont("Segoe UI", 12)
        self._font.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
        self._font.setWeight(QFont.Weight.Normal)
        self._pad_x = 18.0
        self._pad_y = 14.0
        self._line_gap = 9.0
        self._para_gap = 14.0

    def set_segments(self, segments: list[TextSegment]) -> None:
        self._segments = segments
        self._active_seg = -1
        self._active_word = -1
        self._hovered_key = None
        self._relayout(max(240, self.width()))
        self.update()

    def set_font_size(self, pt: int) -> None:
        clamped = max(10, min(20, int(pt)))
        if self._font.pointSize() == clamped:
            return
        self._font.setPointSize(clamped)
        self._relayout(max(240, self.width()))
        self.update()

    def set_highlight_state(self, mode: str, seg_idx: int, word_idx: int) -> None:
        changed = (
            mode != self._highlight_mode
            or seg_idx != self._active_seg
            or word_idx != self._active_word
        )
        self._highlight_mode = mode
        self._active_seg = seg_idx
        self._active_word = word_idx
        if changed:
            self.update()

    def set_hovered_word(self, key: tuple[int, int] | None) -> None:
        if key != self._hovered_key:
            self._hovered_key = key
            self.update()

    def active_word_rect(self) -> QRectF | None:
        item = self._word_lookup.get((self._active_seg, self._active_word))
        return item.rect if item is not None else None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        w = event.size().width()
        if w != self._layout_width and w > 60:
            self._relayout(w)

    def _relayout(self, width: int) -> None:
        self._layout_width = width
        self._laid_words.clear()
        self._word_lookup.clear()
        self._seg_words.clear()

        if not self._segments:
            self.setMinimumHeight(80)
            return

        fm = QFontMetricsF(self._font)
        line_h = fm.height()
        space_w = fm.horizontalAdvance(" ")
        max_x = max(120.0, width - self._pad_x)
        x = self._pad_x
        y = self._pad_y

        for seg in self._segments:
            if seg.paragraph_break_before and self._laid_words:
                x = self._pad_x
                y += line_h + self._para_gap
            bucket: list[_LaidWord] = []
            for wi, wsp in enumerate(seg.words):
                ww = fm.horizontalAdvance(wsp.text)
                if x > self._pad_x and x + ww > max_x:
                    x = self._pad_x
                    y += line_h + self._line_gap
                rect = QRectF(x, y, ww, line_h)
                lw = _LaidWord(seg_idx=seg.index, word_idx=wi, text=wsp.text, rect=rect)
                self._laid_words.append(lw)
                self._word_lookup[(seg.index, wi)] = lw
                bucket.append(lw)
                x += ww + space_w
            self._seg_words[seg.index] = bucket

        total_h = int(math.ceil(y + line_h + self._pad_y + 10.0))
        self.setMinimumHeight(max(100, total_h))

    def _words_between(self, top: float, bottom: float):
        # Layout runs top to bottom and every line has the same height.
        # Include padding for anti-aliasing and the larger click target.
        words = self._laid_words
        first = bisect_left(words, top - 4, key=lambda w: w.rect.bottom())
        end = bisect_right(words, bottom + 4, lo=first, key=lambda w: w.rect.top())
        return words[first:end]

    def _hit_test(self, pos: QPointF) -> _LaidWord | None:
        for lw in self._words_between(pos.y(), pos.y()):
            if lw.rect.adjusted(-3.0, -3.0, 3.0, 3.0).contains(pos):
                return lw
        return None

    def mouseMoveEvent(self, event) -> None:
        hit = self._hit_test(event.position())
        new_key = (hit.seg_idx, hit.word_idx) if hit is not None else None
        if new_key != self._hovered_key:
            self._hovered_key = new_key
            if hit is not None:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                self.setToolTip("Click to speak from here")
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
                self.setToolTip("")
            self.update()

    def leaveEvent(self, _event) -> None:
        if self._hovered_key is not None:
            self._hovered_key = None
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(event.position())
            if hit is not None:
                self.word_clicked.emit(hit.seg_idx, hit.word_idx)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setFont(self._font)

        if not self._laid_words:
            p.setPen(QColor(150, 165, 185, 180))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Waiting for text…")
            p.end()
            return

        art = self.appearance
        if self._highlight_mode == "sentence" and self._active_seg in self._seg_words:
            lines = {}
            for lw in self._seg_words[self._active_seg]:
                y = lw.rect.top()
                lines[y] = lines[y].united(lw.rect) if y in lines else lw.rect
            for line in lines.values():
                paint_word_tint(p, line, style=art.highlight_style, color=art.highlight_color)

        active = (self._active_seg, self._active_word) if self._highlight_mode == "word" else None
        if self._highlight_mode != "off" and self._hovered_key != active and self._hovered_key in self._word_lookup:
            paint_word_tint(p, self._word_lookup[self._hovered_key].rect, hover=True,
                            style=art.hover_style, color=art.hover_color)
        if active in self._word_lookup:
            paint_word_tint(p, self._word_lookup[active].rect, style=art.highlight_style, color=art.highlight_color)

        # 4. Crisp text pass
        dirty = _event.rect()
        for lw in self._words_between(dirty.top(), dirty.bottom()):
            is_active_word = (
                self._highlight_mode == "word"
                and lw.seg_idx == self._active_seg
                and lw.word_idx == self._active_word
            )
            is_active_sent = self._highlight_mode == "sentence" and lw.seg_idx == self._active_seg
            if is_active_word:
                p.setPen(QColor(255, 255, 255))
            elif is_active_sent:
                p.setPen(QColor(235, 245, 255))
            elif self._hovered_key == (lw.seg_idx, lw.word_idx):
                p.setPen(QColor(230, 244, 255))
            else:
                p.setPen(QColor(200, 212, 228, 230))
            p.drawText(lw.rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, lw.text)

        p.end()


class _DragHeader(QWidget):
    """Draggable header strip for repositioning the reader overlay."""

    moved = Signal(QPoint)
    committed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_origin: QPointF | None = None
        self._win_origin: QPoint | None = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition()
            self._win_origin = self.window().pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_origin is not None and self._win_origin is not None:
            d = event.globalPosition() - self._drag_origin
            self.moved.emit(QPoint(int(round(self._win_origin.x() + d.x())), int(round(self._win_origin.y() + d.y()))))

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin is not None:
            self._drag_origin = None
            self._win_origin = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.committed.emit()


class ReaderOverlayWidget(QWidget):
    """Frosted follow-along reader panel with smart auto-scroll and word click-to-seek."""

    word_clicked = Signal(int, int)
    hide_requested = Signal()
    geometry_committed = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.resize(520, 260)
        self.setMinimumSize(320, 150)

        self._auto_scroll = True
        self._user_scrolled_away = False
        self._last_manual_scroll = 0.0
        self._programmatic_scroll = False
        self._last_status = None
        self._scroll_quiet = QTimer(self)
        self._scroll_quiet.setSingleShot(True)
        self._scroll_quiet.setInterval(180)
        self._last_auto_seg = -1
        self._last_auto_word = -1
        self._target_scroll_y: float | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self._card = QWidget(self)
        self._card.setObjectName("ReaderCard")
        self._card.setStyleSheet(
            """
            QWidget#ReaderCard {
                background-color: rgba(17, 21, 28, 232);
                border: 1px solid rgba(110, 155, 210, 72);
                border-radius: 14px;
            }
            QScrollArea {
                background: transparent;
                border: none;
            }
            QScrollBar:vertical {
                width: 7px;
                background: transparent;
                margin: 4px 2px 4px 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(120, 165, 220, 110);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(120, 175, 240, 175);
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QPushButton.HeaderPill {
                background: rgba(45, 115, 195, 95);
                color: #DCEBFF;
                border: 1px solid rgba(120, 180, 250, 90);
                border-radius: 9px;
                padding: 2px 9px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton.HeaderPill:hover {
                background: rgba(58, 138, 230, 145);
            }
            QPushButton#HideBtn {
                background: transparent;
                color: rgba(180, 200, 225, 190);
                border: none;
                border-radius: 8px;
                font-size: 14px;
                font-weight: 600;
                min-width: 24px;
                min-height: 22px;
            }
            QPushButton#HideBtn:hover {
                background: rgba(255, 255, 255, 24);
                color: #FFFFFF;
            }
            """
        )
        outer.addWidget(self._card)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(0, 0, 0, 4)
        card_layout.setSpacing(0)

        # Header
        self._header = _DragHeader(self._card)
        self._header.setFixedHeight(34)
        self._header.moved.connect(self.move)
        self._header.committed.connect(self._emit_geometry)
        h_lay = QHBoxLayout(self._header)
        h_lay.setContentsMargins(14, 4, 10, 2)
        h_lay.setSpacing(8)

        self._status_dot = QLabel("●", self._header)
        self._status_dot.setStyleSheet("color: #38A5F5; font-size: 11px;")
        self._status_label = QLabel("Preparing…", self._header)
        self._status_label.setStyleSheet("color: #C7D9EE; font-size: 11.5px; font-weight: 600;")
        h_lay.addWidget(self._status_dot)
        h_lay.addWidget(self._status_label)
        h_lay.addStretch(1)

        self._back_btn = QPushButton("Back to current", self._header)
        self._back_btn.setProperty("class", "HeaderPill")
        self._back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._back_btn.hide()
        self._back_btn.clicked.connect(self.snap_to_current)
        h_lay.addWidget(self._back_btn)

        hide_btn = QPushButton("—", self._header)
        hide_btn.setObjectName("HideBtn")
        hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hide_btn.setToolTip("Hide reader overlay (sets highlight mode to Off)")
        hide_btn.clicked.connect(self.hide_requested.emit)
        h_lay.addWidget(hide_btn)

        card_layout.addWidget(self._header)

        # Scroll area + WordFlowWidget
        self._scroll = QScrollArea(self._card)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.viewport().setStyleSheet("background: transparent;")
        self._flow = WordFlowWidget(self._scroll)
        self._flow.setStyleSheet("background: transparent;")
        self._flow.word_clicked.connect(self.word_clicked.emit)
        self._scroll.setWidget(self._flow)
        card_layout.addWidget(self._scroll, 1)

        sb = self._scroll.verticalScrollBar()
        sb.valueChanged.connect(self._on_scroll_changed)
        sb.sliderPressed.connect(self._manual_scroll)
        sb.sliderReleased.connect(self._manual_scroll)
        sb.actionTriggered.connect(self._manual_scroll)
        self._scroll.viewport().installEventFilter(self)

        # Bottom-right resize grip
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 4, 0)
        grip_row.addStretch(1)
        grip = QSizeGrip(self._card)
        grip.setFixedSize(QSize(14, 14))
        grip.setStyleSheet("background: transparent;")
        grip_row.addWidget(grip)
        card_layout.addLayout(grip_row)

    def _manual_scroll(self) -> None:
        if self._programmatic_scroll:
            return
        self._last_manual_scroll = time.monotonic()
        self._user_scrolled_away = True
        self._target_scroll_y = None
        self._back_btn.show()
        self._scroll_quiet.start()
        self._flow.set_highlight_state("off", self._last_auto_seg, self._last_auto_word)
        self._flow.set_hovered_word(None)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._scroll.viewport() and event.type() == event.Type.Wheel:
            self._manual_scroll()
        return super().eventFilter(obj, event)

    def _on_scroll_changed(self, _value: int) -> None:
        if not self._programmatic_scroll and self._scroll.verticalScrollBar().isSliderDown():
            self._manual_scroll()

    def set_segments(self, segments: list[TextSegment]) -> None:
        self._scroll_quiet.stop()
        self._user_scrolled_away = False
        self._target_scroll_y = None
        self._last_auto_seg = -1
        self._last_auto_word = -1
        self._back_btn.hide()
        self._flow.set_segments(segments)
        self._set_scroll_value(0)

    def set_font_size(self, pt: int) -> None:
        self._flow.set_font_size(pt)

    def set_appearance(self, settings: ReaderSettings):
        self._flow.appearance = settings
        self._flow.update()

    def set_status(self, state: str, error_text: str = "") -> None:
        if self._last_status == (state, error_text):
            return
        self._last_status = state, error_text
        labels = {
            "idle": ("Idle", "#7B8A9C"),
            "capturing": ("Capturing…", "#64B5F6"),
            "preparing": ("Preparing…", "#64B5F6"),
            "playing": ("Speaking", "#38A5F5"),
            "paused": ("Paused", "#E2B95F"),
            "buffering": ("Buffering…", "#64B5F6"),
            "finished": ("Finished", "#69C98E"),
            "error": (error_text or "Error", "#EC6B72"),
        }
        txt, color = labels.get(state, (state.title(), "#9BB6D6"))
        self._status_label.setText(txt)
        self._status_dot.setStyleSheet(f"color: {color}; font-size: 11px;")

    def update_highlight(self, mode: str, seg_idx: int, word_idx: int, auto_scroll: bool) -> None:
        changed = self._auto_scroll != auto_scroll
        self._auto_scroll = auto_scroll
        if not auto_scroll:
            self._target_scroll_y = None
        if self._scroll_quiet.isActive() or self._scroll.verticalScrollBar().isSliderDown():
            mode = "off"
        elif (auto_scroll and self._user_scrolled_away
              and time.monotonic() - self._last_manual_scroll >= self._flow.appearance.scroll_return_delay):
            self._user_scrolled_away = False
            changed = True
        if auto_scroll and not self._user_scrolled_away and changed:
            self._back_btn.hide()
        self._flow.set_highlight_state(mode, seg_idx, word_idx)

        if seg_idx < 0 or word_idx < 0:
            return
        if changed or (seg_idx, word_idx) != (self._last_auto_seg, self._last_auto_word):
            self._last_auto_seg = seg_idx
            self._last_auto_word = word_idx
            if auto_scroll and not self._user_scrolled_away:
                rect = self._flow.active_word_rect()
                if rect is not None:
                    vh = self._scroll.viewport().height()
                    target = rect.center().y() - vh * 0.5
                    sb = self._scroll.verticalScrollBar()
                    self._target_scroll_y = max(0.0, min(float(sb.maximum()), target))
            elif not auto_scroll:
                rect = self._flow.active_word_rect()
                if rect is not None:
                    top_v = self._scroll.verticalScrollBar().value()
                    vh = self._scroll.viewport().height()
                    off_screen = rect.bottom() < top_v + 8 or rect.top() > top_v + vh - 8
                    self._back_btn.setVisible(off_screen)

    def tick_scroll(self) -> None:
        if self._target_scroll_y is None or self._user_scrolled_away:
            return
        sb = self._scroll.verticalScrollBar()
        cur = float(sb.value())
        diff = self._target_scroll_y - cur
        if abs(diff) < 2.5:
            self._set_scroll_value(int(round(self._target_scroll_y)))
            self._target_scroll_y = None
        else:
            self._set_scroll_value(int(round(cur + diff * 0.22)))

    def snap_to_current(self) -> None:
        self._user_scrolled_away = False
        self._back_btn.hide()
        rect = self._flow.active_word_rect()
        if rect is not None:
            vh = self._scroll.viewport().height()
            sb = self._scroll.verticalScrollBar()
            self._target_scroll_y = max(0.0, min(float(sb.maximum()), rect.center().y() - vh * 0.5))
            self._set_scroll_value(int(round(self._target_scroll_y)))

    def _set_scroll_value(self, value: int) -> None:
        self._programmatic_scroll = True
        try:
            self._scroll.verticalScrollBar().setValue(value)
        finally:
            self._programmatic_scroll = False

    def place_near_blob(self, blob_widget: QWidget, saved_rect: list[int] | None = None) -> None:
        if saved_rect and len(saved_rect) == 4:
            x, y, w, h = saved_rect
            probe = QPoint(x + w // 2, y + h // 2)
            screen = QGuiApplication.screenAt(probe) or QGuiApplication.primaryScreen()
            geo = screen.availableGeometry()
            w = max(320, min(geo.width() - 40, w))
            h = max(150, min(geo.height() - 40, h))
            x = max(geo.left() + 8, min(geo.right() - w - 8, x))
            y = max(geo.top() + 8, min(geo.bottom() - h - 8, y))
            self.setGeometry(x, y, w, h)
            return

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        w = min(560, max(400, int(geo.width() * 0.34)))
        h = 260
        x = max(geo.left() + 20, min(geo.right() - w - 20, blob_widget.x() - w + 120))
        y = max(geo.top() + 20, min(geo.bottom() - h - 24, geo.bottom() - h - 42))
        self.setGeometry(x, y, w, h)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            self._emit_geometry()

    def _emit_geometry(self) -> None:
        g = self.geometry()
        self.geometry_committed.emit([g.x(), g.y(), g.width(), g.height()])
