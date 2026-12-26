"""Velvi settings and voice library."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
import re
import os
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QTimer, Signal, QSize, QUrl, QEvent
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QDialog, QDoubleSpinBox, QFileDialog,
    QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QSlider, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)
from .pulse import pulse_icon
from .highlight_controls import ArtEditor, HighlightPreview
from .settings_widgets import (
    AudioDrop, Choice, ElidedLabel, Stepper, STYLE, Switch, VelviEye, VoiceMark, WaveArt, button,
    VelviWordmark, icon, label, row, scroll_page, section,
)
import sounddevice as sd
from ..speech_audio import prepare_speech

from ..config import (
    CPU_THREADS,
    DEFAULT_PAUSE_TRIGGER,
    DEFAULT_READ_TRIGGER,
    FLOW_GAIN,
    LOG_PATH,
    ReaderSettings,
    format_trigger_label,
    normalize_trigger,
    resolve_models_dir,
    resolve_voices_dir,
)
from ..voices import (
    MicRecorder,
    VoiceEntry,
    delete_managed_voice,
    import_voice_file,
    list_custom_voices,
    save_recorded_voice,
)

_FAVORITE_COLOR = "#e85b67"

_TRIGGER_PRESETS = [
    ("MB5 · Forward", "mouse:xbutton2"),
    ("MB4 · Back", "mouse:xbutton1"),
    ("MB6", "mouse:xbutton:3"),
    ("MB7", "mouse:xbutton:4"),
    ("MB8", "mouse:xbutton:5"),
    ("Middle click", "mouse:middle"),
    ("F6", "key:0x75"),
    ("F5", "key:0x74"),
    ("F7", "key:0x76"),
    ("F8", "key:0x77"),
    ("F9", "key:0x78"),
    ("F13", "key:0x7c"),
    ("F14", "key:0x7d"),
    ("Unbound", "none"),
]


class SettingsDialog(QDialog):
    """Stage preferences until Save and manage local voices."""

    settings_saved = Signal(object, bool)  # (ReaderSettings, engine_reload_needed)
    voice_deleted = Signal(str)
    reload_engine_requested = Signal()

    _sig_trigger_captured = Signal(str, object)  # (which, binding_or_none)
    _sig_prompt_voice_done = Signal(str, str)  # (path_or_empty, error_msg)
    _sig_preview_ready = Signal(int, object, int, str)
    _sig_prompt_status = Signal(str)
    _sig_prompt_progress = Signal(int)

    def __init__(
        self,
        settings: ReaderSettings,
        presets: list[str],
        *,
        engine=None,
        hooks=None,
        on_reset_positions=None,
        normalizer_mode: str = "GPU",
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Velvi Settings")
        self.setWindowIcon(pulse_icon())
        self.setMinimumSize(704, 480)
        screen = self.screen().availableGeometry()
        self.resize(min(846, screen.width() - 50), min(654, screen.height() - 72))
        self._original = replace(settings)
        self._presets = list(presets)
        self._engine = engine
        self._hooks = hooks
        self._on_reset_positions = on_reset_positions
        self._reset_pending = False
        self._normalizer_mode = normalizer_mode
        self._selected_voice = settings.voice
        self._favorites = {os.path.normcase(s): s for s in settings.favorite_voices}
        self._capturing_which = None
        self._capture_timer = QTimer(self)
        self._capture_timer.setInterval(75)
        self._capture_timer.timeout.connect(self._preview_shortcut)
        self._mic = MicRecorder()
        self._prompt_busy = False
        self._preview_id = 0
        self._preview_source = None
        self._playing = False

        self._sig_trigger_captured.connect(self._on_trigger_captured)
        self._sig_prompt_voice_done.connect(self._on_prompt_voice_done)
        self._sig_preview_ready.connect(self._play_preview)
        self._mic_timer = QTimer(self)
        self._mic_timer.setInterval(33)
        self._mic_timer.timeout.connect(self._update_mic_meter)

        self.setStyleSheet(STYLE)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("Rail")
        rail.setFixedWidth(180)
        nav = QVBoxLayout(rail)
        nav.setContentsMargins(0, 22, 0, 12)
        nav.setSpacing(5)
        brand = QHBoxLayout()
        brand.setContentsMargins(20, 0, 0, 0)
        brand.setSpacing(9)
        self._eye = VelviEye()
        self._engine_loading = False
        brand.addWidget(self._eye)
        brand.addWidget(VelviWordmark())
        brand.addStretch()
        nav.addLayout(brand)
        nav.addSpacing(24)
        self._tabs = QStackedWidget()
        self._nav = QButtonGroup(self)
        for idx, (name, glyph, page) in enumerate((
            ("Voices", "voices", self._build_voices_tab()),
            ("Shortcuts", "keys", self._build_triggers_tab()),
            ("Playback", "playback", self._build_playback_tab()),
            ("Highlights", "spark", self._build_highlights_tab()),
            ("Engine", "engine", self._build_engine_tab()),
        )):
            self._tabs.addWidget(page)
            btn = button("  " + name, None, "Nav", glyph)
            btn.setFixedWidth(154)
            btn.setCheckable(True)
            self._nav.addButton(btn, idx)
            nav.addWidget(btn, alignment=Qt.AlignHCenter)
        self._nav.button(0).setChecked(True)
        self._nav.idClicked.connect(self._select_page)
        self._tabs.currentChanged.connect(self._page_changed)
        nav.addStretch()
        art = WaveArt()
        art.setFixedHeight(102)
        nav.addWidget(art)
        root.addWidget(rail)
        main = QVBoxLayout()
        main.setContentsMargins(28, 24, 20, 0)
        main.setSpacing(12)
        main.addWidget(self._tabs, 1)
        footer = QFrame()
        footer.setObjectName("Footer")
        bar = QHBoxLayout(footer)
        bar.setContentsMargins(0, 15, 7, 16)
        bar.setSpacing(10)
        self._notice = label("", "Notice")
        self._notice.setWordWrap(True)
        bar.addWidget(self._notice, 1)
        bar.addWidget(button("Cancel", self.reject, "Ghost"))
        self._save = button("Save changes", self._on_save, "Primary")
        bar.addWidget(self._save)
        main.addWidget(footer)
        root.addLayout(main, 1)
        self._refresh_voice_list()
        self._spoken_art.changed.connect(self._update_actions)
        self._hover_art.changed.connect(self._update_actions)
        for widget in self.findChildren(QWidget):
            if isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
                widget.valueChanged.connect(self._update_actions)
            elif isinstance(widget, Switch):
                widget.toggled.connect(self._update_actions)
            elif isinstance(widget, Choice):
                widget.currentIndexChanged.connect(self._update_actions)
        self._update_actions()

    def show_shortcuts(self):
        self._select_page(1)

    def _select_page(self, index):
        if index == 0 and self._tabs.currentIndex() == 0:
            if not self._mic.recording and not self._prompt_busy:
                self._show_create(False)
        else:
            self._tabs.setCurrentIndex(index)

    def _page_changed(self, index):
        self._nav.button(index).setChecked(True)
        if index == 0 and not self._mic.recording and not self._prompt_busy:
            self._show_create(False)
        if index != 1:
            self._cancel_capture()
        if index != 0:
            self._stop_preview()

    @staticmethod
    def _header(title, description, *actions):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 8, 0)
        words = QVBoxLayout()
        words.setSpacing(4)
        words.addWidget(label(title, "Heading"))
        hint = label(description, "Hint") if isinstance(description, str) else description
        hint.setWordWrap(True)
        words.addWidget(hint)
        header.addLayout(words, 1)
        for action in actions:
            header.addWidget(action)
        layout.addLayout(header)
        return page, layout

    @staticmethod
    def _choice(options, selected, width=None):
        combo = Choice()
        for title, key in options:
            combo.addItem(title, key)
        combo.setCurrentIndex(max(0, combo.findData(selected)))
        if width:
            combo.setFixedWidth(width)
        return combo

    @staticmethod
    def _number(low, high, step, value, suffix=""):
        return Stepper(low, high, step, value, suffix)

    def _build_voices_tab(self):
        self._voice_pages = QStackedWidget()
        self._add_voice = button("Clone voice", lambda: self._show_create(True), "Primary", "add")
        page, layout = self._header("Voices", "Preview a reader or clone a voice from a short recording.", self._add_voice)
        tools = QHBoxLayout()
        tools.setContentsMargins(0, 0, 8, 0)
        tools.setSpacing(8)
        self._voice_filter = QLineEdit()
        self._voice_filter.addAction(icon("search"), QLineEdit.LeadingPosition)
        self._voice_filter.setClearButtonEnabled(True)
        self._voice_filter.setPlaceholderText("Search voices")
        self._voice_filter.setAccessibleName("Search voices")
        self._voice_filter.textChanged.connect(self._filter_voices)
        self._voice_kind = self._choice([("All voices", "all"), ("Built-in", "preset"), ("Custom", "custom")], "all", 133)
        self._voice_kind.currentIndexChanged.connect(self._filter_voices)
        self._favorites_only = button("Favorites", self._filter_voices, "Favorites", "heart", hint="Show only favorite voices")
        self._favorites_only.setCheckable(True)
        tools.addWidget(self._voice_filter, 1)
        tools.addWidget(self._favorites_only)
        tools.addWidget(self._voice_kind)
        tools.addWidget(button("", lambda: self._open_path(resolve_voices_dir()), "Icon", "folder", "Open voices folder"))
        layout.addLayout(tools)
        self._recent_strip = QWidget()
        self._recent_layout = QHBoxLayout(self._recent_strip)
        self._recent_layout.setContentsMargins(2, 0, 8, 0)
        self._recent_layout.setSpacing(8)
        self._recent_layout.addWidget(label("Recently used", "Hint"))
        self._recent_buttons = {}
        layout.addWidget(self._recent_strip)
        self._voice_status = label("", "Notice")
        self._voice_status.setWordWrap(True)
        self._voice_status.hide()
        layout.addWidget(self._voice_status)
        self._voice_list = QListWidget()
        self._voice_list.setAccessibleName("Reading voice")
        self._voice_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._voice_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._voice_list.setSpacing(2)
        self._voice_list.setFrameShape(QFrame.NoFrame)
        self._voice_list.itemSelectionChanged.connect(self._on_voice_list_selection)
        layout.addWidget(self._voice_list, 1)
        self._empty = label("No matching voices. Try another name or filter.", "Hint")
        self._empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._empty, 1)
        self._voice_pages.addWidget(page)
        self._voice_pages.addWidget(self._build_create())
        return self._voice_pages

    def _build_create(self):
        self._back_btn = button("Voices", lambda: self._show_create(False), "Ghost", "back")
        self._method_text = label("", "Hint")
        page, layout = self._header("Clone voice", self._method_text, self._back_btn)
        scroller, form = scroll_page()
        layout.addWidget(scroller)
        self._methods = QButtonGroup(self)
        tabs = QHBoxLayout()
        tabs.setSpacing(8)
        for i, (name, glyph) in enumerate((("Audio clip", "voices"), ("Microphone", "mic"), ("Generate", "spark"))):
            btn = button(name, None, "", glyph)
            btn.setCheckable(True)
            self._methods.addButton(btn, i)
            tabs.addWidget(btn)
        self._methods.button(0).setChecked(True)
        form.addLayout(tabs)
        name_row = QHBoxLayout()
        name_row.setSpacing(12)
        name_row.addWidget(label("Voice name", "Section"))
        self._clone_name = QLineEdit()
        self._clone_name.setAccessibleName("Voice name")
        self._clone_name.setPlaceholderText("Optional name for your library")
        name_row.addWidget(self._clone_name, 1)
        form.addSpacing(14)
        form.addLayout(name_row)
        self._forms = []
        for index in range(3):
            panel = QWidget()
            body = QVBoxLayout(panel)
            body.setContentsMargins(0, 14, 0, 0)
            body.setSpacing(12)
            if index == 0:
                body.addWidget(AudioDrop(self._import_audio_clone, self._import_path))
                note = label("Use a voice you have permission to clone. The clip stays on your PC.", "Hint")
                note.setWordWrap(True)
                body.addWidget(note)
            elif index == 1:
                recorder = QFrame()
                recorder.setObjectName("Recorder")
                card = QVBoxLayout(recorder)
                card.setContentsMargins(18, 16, 18, 16)
                card.setSpacing(12)
                card.addWidget(label("Try reading this aloud", "Section"))
                sample = label("“I like to take the long way home when the sky turns pink just before sunset.”", "Sample")
                sample.setWordWrap(True)
                card.addWidget(sample)
                recording = QHBoxLayout()
                self._mic_btn = button("Record my voice", self._toggle_mic_recording, "Primary", "mic")
                self._mic_timer_lbl = label("00:00")
                self._mic_meter = QProgressBar()
                self._mic_meter.setRange(0, 100)
                self._mic_meter.setValue(0)
                self._mic_meter.setTextVisible(False)
                recording.addWidget(self._mic_btn)
                recording.addWidget(self._mic_timer_lbl)
                recording.addWidget(self._mic_meter, 1)
                card.addLayout(recording)
                body.addWidget(recorder)
                self._discard = button("Discard recording", self._discard_recording, "Ghost")
                self._discard.hide()
                body.addWidget(self._discard, alignment=Qt.AlignLeft)
                body.addWidget(label("Record in a quiet room. Your recording stays on your PC.", "Hint"))
            else:
                body.addWidget(label("Voice description", "Title"))
                self._gen_desc = QLineEdit()
                self._gen_desc.setPlaceholderText("A warm, calm narrator with crisp diction")
                body.addWidget(self._gen_desc)
                self._gen_emotion = self._choice([(s.title(), s) for s in ("auto", "calm", "happy", "sad", "angry", "fearful", "surprise", "disgust")], "auto")
                self._gen_gender = self._choice([(s.title(), s) for s in ("auto", "female", "male")], "auto")
                self._gen_speed = self._number(0.5, 1.5, 0.05, 1, "×")
                self._gen_pitch = self._number(-4, 4, 0.5, 0)
                for pair in ((("Emotion", self._gen_emotion), ("Gender", self._gen_gender)),
                             (("Speed", self._gen_speed), ("Pitch", self._gen_pitch))):
                    line = QHBoxLayout()
                    for title, field in pair:
                        field.setAccessibleName(title)
                        line.addWidget(label(title))
                        line.addWidget(field, 1)
                    body.addLayout(line)
                self._gen_btn = button("Generate voice", self._generate_prompt_voice, "Primary", "spark")
                body.addWidget(self._gen_btn, alignment=Qt.AlignLeft)
                self._prompt_status = label("First use downloads about 640 MB of voice models.", "Hint")
                self._prompt_status.setWordWrap(True)
                self._sig_prompt_status.connect(self._prompt_status.setText)
                self._prompt_progress = QProgressBar()
                self._prompt_progress.setTextVisible(False)
                self._prompt_progress.setFixedHeight(8)
                self._prompt_progress.hide()
                self._sig_prompt_progress.connect(self._show_prompt_progress)
                body.addWidget(self._prompt_progress)
                body.addWidget(self._prompt_status)
            self._forms.append(panel)
            panel.setVisible(index == 0)
            form.addWidget(panel)
        self._methods.idClicked.connect(self._show_method)
        form.addStretch()
        self._show_method(0)
        return page

    def _show_method(self, index):
        detail = (
            "Choose a short recording. Velvi will read new text in the speaker’s voice.",
            "Record 4–10 seconds of natural speech. Hear Velvi read new text in your voice.",
            "Describe a new voice and Velvi will generate it on your PC without a recording.",
        )[index]
        self._method_text.setText(detail)
        for i, panel in enumerate(self._forms):
            panel.setVisible(i == index)

    def _show_create(self, create):
        if self._mic.recording:
            self._discard_recording()
        self._stop_preview()
        self._voice_pages.setCurrentIndex(int(create))
        self._update_actions()

    @staticmethod
    def _open_path(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _build_triggers_tab(self):
        page, layout = self._header("Shortcuts", "Record keys, mouse buttons or a combination of both.",
                                    button("Reset", self._reset_default_triggers, "Ghost", "reset"))
        scroll, form = scroll_page()
        layout.addWidget(scroll)
        section(form, "Global shortcuts")
        self._read_combo = self._make_trigger_combo(self._original.read_trigger)
        self._pause_combo = self._make_trigger_combo(self._original.pause_trigger)
        self._read_rec_btn = button("Record", lambda: self._begin_trigger_capture("read"))
        self._pause_rec_btn = button("Record", lambda: self._begin_trigger_capture("pause"))
        row(form, "Read or stop", self._read_combo, "Read selected text or dismiss Velvi.", self._read_rec_btn)
        row(form, "Pause or resume", self._pause_combo, "Other apps also receive this shortcut.", self._pause_rec_btn)
        self._capture_hint = label("", "Notice")
        self._capture_hint.setWordWrap(True)
        self._read_combo.currentIndexChanged.connect(self._capture_hint.clear)
        self._pause_combo.currentIndexChanged.connect(self._capture_hint.clear)
        form.addWidget(self._capture_hint)
        help_text = label("Extra button missing? Assign it to F13 or F14 in your mouse software, then record it here.", "Hint")
        help_text.setWordWrap(True)
        form.addWidget(help_text)
        section(form, "Behavior")
        self._swallow_combo = self._choice([("When reading", "when_active"), ("Always", "always"), ("Never", "never")],
                                           self._original.read_swallow_mode, 172)
        row(form, "Reserve the read shortcut", self._swallow_combo,
            "Block the final key or button in other apps. Raw mouse signals still pass through.")
        self._chk_earcons = Switch(self._original.earcons_enabled)
        row(form, "Start and stop sounds", self._chk_earcons)
        self._chk_dismiss = Switch(self._original.dismiss_on_finish)
        row(form, "Hide the player when reading ends", self._chk_dismiss)
        form.addStretch()
        return page

    def _build_highlights_tab(self):
        s = self._original
        self._spoken_art = ArtEditor("Spoken text", s.highlight_style, s.highlight_color)
        self._hover_art = ArtEditor("Cursor hover", s.hover_style, s.hover_color, hover=True)
        reset = button("Reset", self._spoken_art.reset, "Ghost", "reset")
        reset.clicked.connect(self._hover_art.reset)
        page, layout = self._header("Highlights", "Move your cursor over the sample to try both styles.", reset)
        layout.addWidget(HighlightPreview(self._spoken_art, self._hover_art))
        scroll, form = scroll_page()
        layout.addWidget(scroll)
        form.addWidget(self._spoken_art)
        form.addSpacing(24)
        form.addWidget(self._hover_art)
        form.addStretch()
        return page

    def _build_playback_tab(self):
        page, layout = self._header("Playback", "Adjust how Velvi sounds and follows text.")
        scroll, form = scroll_page()
        layout.addWidget(scroll)
        section(form, "Audio")
        self._speed_spin = self._number(0.5, 2.5, 0.05, self._original.speed, "×")
        row(form, "Reading speed", self._speed_spin)
        self._vol_slider = QSlider(Qt.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setFixedWidth(180)
        self._vol_slider.setValue(round(self._original.volume * 100))
        self._vol_lbl = label(f"{self._vol_slider.value()}%", "Title")
        self._vol_lbl.setFixedWidth(42)
        self._vol_slider.valueChanged.connect(lambda v: self._vol_lbl.setText(f"{v}%"))
        row(form, "Volume", self._vol_slider, extra=self._vol_lbl)
        self._soften = Switch(self._original.soften_sibilance)
        row(form, "Smooth speech", self._soften,
            "Read related sentences together, vary emphasis and soften hiss.")
        section(form, "Follow along")
        self._hl_combo = self._choice([("Word", "word"), ("Sentence", "sentence"), ("Off", "off")], self._original.highlight_mode, 170)
        row(form, "Highlight", self._hl_combo)
        self._style_combo = self._choice([("On the page", "on_screen"), ("Popup reader", "popup")], self._original.follow_style, 170)
        self._style_row = row(form, "Show highlights", self._style_combo)
        self._font_spin = self._number(10, 20, 1, self._original.reader_font_size, " pt")
        self._font_row = row(form, "Reader text size", self._font_spin)
        self._chk_autoscroll = Switch(self._original.auto_scroll)
        self._scroll_row = row(form, "Auto-scroll with speech", self._chk_autoscroll)
        self._scroll_delay = self._number(0.5, 30.0, 0.5, self._original.scroll_return_delay, " s")
        self._scroll_delay.field.setDecimals(1)
        self._delay_row = row(form, "Return after scrolling", self._scroll_delay,
                              "Wait this long after you stop scrolling, then center the spoken word.")
        self._chk_autoscroll.toggled.connect(self._sync_playback)
        self._style_combo.currentIndexChanged.connect(self._sync_playback)
        self._hl_combo.currentIndexChanged.connect(self._sync_playback)
        self._sync_playback()
        section(form, "Windows")
        self._chk_startup = Switch(self._original.start_with_windows)
        row(form, "Start Velvi when I sign in", self._chk_startup)
        self._position_btn = button("Reset positions", self._reset_positions)
        row(form, "Player and reader windows", self._position_btn)
        form.addStretch()
        return page

    def _sync_playback(self):
        active = self._hl_combo.currentData() != "off"
        self._style_row.setVisible(active)
        self._font_row.setVisible(active and self._style_combo.currentData() == "popup")
        self._scroll_row.setVisible(active)
        self._delay_row.setVisible(active and self._chk_autoscroll.isChecked())

    def _build_engine_tab(self):
        page, layout = self._header("Engine", "VelvetVoice Small   ·   Local speech   ·   " + self._normalizer_mode + " normalization",
                                    button("Reload engine", lambda: self.reload_engine_requested.emit(), "", "reset"))
        scroll, form = scroll_page()
        layout.addWidget(scroll)
        section(form, "Speech synthesis")
        self._codec_combo = self._choice([("48 kHz + LavaSR", "48k"), ("24 kHz", "24k")], self._original.codec, 170)
        row(form, "Audio quality", self._codec_combo, "Choose 24 kHz to reduce CPU usage.")
        self._threads_spin = self._number(1, 8, 1, self._original.cpu_threads)
        row(form, "CPU threads", self._threads_spin, "Threads available for speech synthesis.")
        self._flow_gain_spin = self._number(0.5, 1.5, 0.05, self._original.flow_gain)
        row(form, "Flow gain", self._flow_gain_spin, "The recommended value is 0.90.")
        form.addSpacing(12)
        actions = QHBoxLayout()
        info = label("Saving these settings reloads the engine.", "Hint")
        info.setWordWrap(True)
        actions.addWidget(info, 1)
        actions.addWidget(button("Restore defaults", self._reset_engine_specs, "Ghost"))
        form.addLayout(actions)
        section(form, "Local files")
        files = QHBoxLayout()
        files.setSpacing(8)
        files.addWidget(button("Models", lambda: self._open_path(resolve_models_dir()), "", "folder"))
        files.addWidget(button("Voices", lambda: self._open_path(resolve_voices_dir()), "", "folder"))
        files.addWidget(button("Open log", lambda: self._open_path(LOG_PATH)))
        files.addStretch()
        form.addLayout(files)
        form.addStretch()
        return page

    def _set_voice_status(self, message):
        self._voice_status.setText(message[:230])
        self._voice_status.setToolTip(message)
        self._voice_status.setVisible(bool(message))

    def _filter_voices(self):
        query = self._voice_filter.text().strip().casefold().replace("_", " ")
        kind = self._voice_kind.currentData()
        favorites = self._favorites_only.isChecked()
        self._favorites_only.setIcon(icon("heart", _FAVORITE_COLOR if favorites else "#b8c5dc", 16, favorites))
        self._recent_strip.setVisible(bool(self._recent_buttons) and not query and not favorites and kind == "all")
        matches = 0
        for i in range(self._voice_list.count()):
            item = self._voice_list.item(i)
            entry = item.data(Qt.UserRole)
            visible = (kind == "all" or kind == entry.kind) and query in entry.label.replace("_", " ").casefold()
            if favorites:
                visible = visible and os.path.normcase(entry.source) in self._favorites
            item.setHidden(not visible)
            matches += int(visible)
        self._empty.setText("Click the heart next to a voice to add it to Favorites." if favorites and not self._favorites
                            else "No matching voices. Try another name or filter.")
        self._empty.setVisible(not matches)
        self._voice_list.setVisible(bool(matches))

    def _refresh_voice_list(self):
        view = self._voice_list
        view.blockSignals(True)
        view.clear()
        self._voice_rows = {}
        self._voice_items = {}
        self._hearts = {}
        entries = list_custom_voices()
        entries.extend(VoiceEntry(s, s.capitalize(), s, "preset") for s in self._presets)
        entries.sort(key=lambda e: (os.path.normcase(e.source) != os.path.normcase(self._selected_voice),
                                    os.path.normcase(e.source) not in self._favorites))
        def display_name(entry):
            name = re.sub(r"_[0-9a-f]{6,8}$", "", entry.label).replace("_", " ")
            return name[:1].upper() + name[1:]

        counts = Counter(map(display_name, entries))
        for entry in entries:
            name = display_name(entry)
            meta = "Built-in" if entry.kind == "preset" else ("Custom" if entry.managed else "Library")
            if entry.duration_s is not None:
                meta += f"  ·  {entry.duration_s:.1f} s"
            if counts[name] > 1 and "_" in entry.label:
                meta += "  ·  " + entry.label.rsplit("_", 1)[-1]
            item = QListWidgetItem()
            item.setData(Qt.UserRole, entry)
            item.setData(Qt.AccessibleTextRole, name)
            item.setSizeHint(QSize(1, 60))
            view.addItem(item)
            self._voice_items[os.path.normcase(entry.source)] = item
            frame = QFrame()
            frame.setObjectName("Voice")
            frame.setCursor(Qt.PointingHandCursor)
            line = QHBoxLayout(frame)
            line.setContentsMargins(13, 5, 13, 5)
            line.setSpacing(12)
            line.addWidget(VoiceMark(entry.label))
            names = QVBoxLayout()
            names.setSpacing(0)
            title = ElidedLabel(name)
            title.setObjectName("Title")
            title.setToolTip(entry.source)
            names.addWidget(title)
            names.addWidget(label(meta, "Hint"))
            line.addLayout(names, 1)
            if entry.managed:
                delete = button("", lambda checked=False, e=entry: self._delete_voice(e), "Delete", "trash", "Delete " + name)
                line.addWidget(delete)
            check = label()
            check.setPixmap(icon("check", "#82beff").pixmap(QSize(20, 20)))
            line.addWidget(check)
            heart = button("", lambda checked=False, src=entry.source: self._toggle_favorite(src), "Favorite")
            heart.setFixedSize(32, 32)
            heart.setCheckable(True)
            self._hearts[entry.source] = heart
            self._sync_heart(entry.source)
            line.addWidget(heart)
            play = button("", lambda checked=False, src=entry.source: self._preview_voice(src),
                          "Play", "play", "Preview " + name)
            line.addWidget(play)
            view.setItemWidget(item, frame)
            self._voice_rows[entry.source] = (frame, check, play)
            if os.path.normcase(entry.source) == os.path.normcase(self._selected_voice):
                view.setCurrentItem(item)
        view.blockSignals(False)
        self.set_recent_voices(self._original.recent_voices)
        self._sync_rows()

    def _sync_heart(self, source):
        key = os.path.normcase(source)
        favorite = key in self._favorites
        heart = self._hearts[source]
        heart.setChecked(favorite)
        heart.setIcon(icon("heart", _FAVORITE_COLOR if favorite else "#909fba", 19, favorite))
        heart.setIconSize(QSize(19, 19))
        name = self._voice_items[key].data(Qt.AccessibleTextRole)
        action = f"Remove {name} from favorites" if favorite else f"Add {name} to favorites"
        heart.setAccessibleName(action)
        heart.setToolTip(action)

    def _toggle_favorite(self, source):
        key = os.path.normcase(source)
        if key in self._favorites:
            del self._favorites[key]
        else:
            self._favorites[key] = source
        self._sync_heart(source)
        self._filter_voices()
        self._update_actions()

    def set_recent_voices(self, sources):
        # Playback can start while the dialog is open. Keep automatic history
        # separate from unsaved edits to the voice selection or favorites.
        self._original.recent_voices = list(sources)
        while self._recent_layout.count() > 1:
            old = self._recent_layout.takeAt(1).widget()
            if old:
                old.hide()
                old.deleteLater()
        self._recent_buttons.clear()
        for source in sources[:3]:
            key = os.path.normcase(source)
            item = self._voice_items.get(key)
            if item is None or key in self._recent_buttons:
                continue
            name = item.data(Qt.AccessibleTextRole)
            pick = button("", lambda checked=False, i=item: self._choose_recent(i), "Recent", hint=name)
            pick.setCheckable(True)
            pick.setChecked(key == os.path.normcase(self._selected_voice))
            pick.setAccessibleName(f"Use {name}")
            line = QHBoxLayout(pick)
            line.setContentsMargins(8, 0, 8, 0)
            line.setSpacing(7)
            for child in (VoiceMark(item.data(Qt.UserRole).label, 24), ElidedLabel(name)):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
                line.addWidget(child)
            self._recent_layout.addWidget(pick, 1)
            self._recent_buttons[key] = pick
        if len(self._recent_buttons) < 3:
            self._recent_layout.addStretch(3 - len(self._recent_buttons))
        self._filter_voices()

    def _choose_recent(self, item):
        self._voice_list.setCurrentItem(item)
        self._voice_list.scrollToItem(item)
        self._sync_rows()

    def set_engine_loading(self, loading):
        self._engine_loading = loading
        self._sync_eye()

    def _sync_eye(self):
        loading = self._engine_loading or self._prompt_busy or (self._preview_source is not None and not self._playing)
        self._eye.set_loading(loading)

    def _sync_rows(self):
        self._sync_eye()
        for key, pick in self._recent_buttons.items():
            pick.setChecked(key == os.path.normcase(self._selected_voice))
        for source, (frame, check, play) in self._voice_rows.items():
            chosen = os.path.normcase(source) == os.path.normcase(self._selected_voice)
            if frame.property("chosen") != chosen:
                frame.setProperty("chosen", chosen)
                frame.style().unpolish(frame)
                frame.style().polish(frame)
                check.setVisible(chosen)
            playing = source == self._preview_source
            frame.findChild(VoiceMark).set_playing(playing)
            play.setIcon(icon("stop" if playing else "play", "#eaf2ff", 16))
            action = "Stop preview" if playing else f"Preview {Path(source).stem}"
            play.setToolTip(action)
            play.setAccessibleName(action)

    def _on_voice_list_selection(self):
        items = self._voice_list.selectedItems()
        if items:
            self._selected_voice = items[0].data(Qt.UserRole).source
            self._set_voice_status("")
            self._sync_rows()
            self._update_actions()

    def _stop_preview(self):
        self._preview_id += 1
        self._preview_source = None
        if self._playing:
            sd.stop()
            self._playing = False
        self._sync_rows()

    def _preview_voice(self, source):
        stopping = source == self._preview_source
        self._stop_preview()
        self._set_voice_status("")
        if stopping:
            return
        if not self._engine:
            self._set_voice_status("Voice previews are unavailable.")
            return
        self._preview_source = source
        self._sync_rows()
        token = self._preview_id
        smooth_speech = self._soften.isChecked()

        def worker():
            try:
                pcm, rate = self._engine.preview_voice(source)
                if smooth_speech:
                    pcm = prepare_speech(pcm, rate)
                self._sig_preview_ready.emit(token, pcm, rate, "")
            except Exception as exc:
                self._sig_preview_ready.emit(token, None, 0, str(exc))

        threading.Thread(target=worker, name="VelviPreview", daemon=True).start()

    def _play_preview(self, token, pcm, rate, error):
        if token != self._preview_id:
            return
        try:
            if error:
                raise RuntimeError(error)
            sd.play(pcm, rate)
            self._playing = True
            self._sync_rows()
            QTimer.singleShot(int(1000 * len(pcm) / rate) + 250,
                              lambda: self._stop_preview() if token == self._preview_id else None)
        except Exception as exc:
            self._stop_preview()
            self._set_voice_status(f"Preview failed — {exc}")

    def _added(self, source):
        self._selected_voice = source
        self._favorites_only.setChecked(False)
        self._voice_filter.clear()
        self._voice_kind.setCurrentIndex(0)
        self._refresh_voice_list()
        self._set_voice_status("Voice added. Press play to hear a sample, then save changes to use this voice.")
        self._show_create(False)

    def _import_audio_clone(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Clone a voice from a speech recording",
            str(Path.home()),
            "Audio Files (*.wav *.wave *.flac *.ogg)",
        )
        if not path:
            return
        self._import_path(path)

    def _import_path(self, path):
        try:
            entry = import_voice_file(path, self._clone_name.text().strip())
            self._clone_name.clear()
            self._added(entry.source)
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    def _toggle_mic_recording(self) -> None:
        if not self._mic.recording:
            try:
                self._mic.start()
                self._mic_btn.setText("Stop and save clone")
                self._mic_btn.setIcon(icon("stop"))
                self._discard.show()
                self._mic_timer.start()
                self._update_actions()
            except Exception as exc:
                QMessageBox.warning(self, "Microphone Error", f"Could not start recording:\n{exc}")
        else:
            pcm = self._discard_recording()
            try:
                entry = save_recorded_voice(pcm, self._mic.sample_rate, self._clone_name.text().strip())
                self._clone_name.clear()
                self._added(entry.source)
            except Exception as exc:
                QMessageBox.warning(self, "Could not save voice", str(exc))

    def _discard_recording(self):
        self._mic_timer.stop()
        pcm = self._mic.stop()
        self._mic_btn.setText("Record my voice")
        self._mic_btn.setIcon(icon("mic"))
        self._mic_meter.setValue(0)
        self._mic_timer_lbl.setText("00:00")
        self._discard.hide()
        self._update_actions()
        return pcm

    def _update_mic_meter(self) -> None:
        if not self._mic.recording:
            return
        s = int(self._mic.elapsed_s)
        self._mic_timer_lbl.setText(f"{s // 60:02d}:{s % 60:02d}")
        lvl = int(min(100.0, self._mic.rms * 380.0))
        self._mic_meter.setValue(lvl)

    def _delete_voice(self, entry):
        if not entry.managed:
            return
        reply = QMessageBox.question(
            self,
            "Delete custom voice",
            f"Permanently delete '{entry.label}' from your voices folder? This takes effect immediately.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self._stop_preview()
            delete_managed_voice(entry.source)
            self._favorites.pop(os.path.normcase(entry.source), None)
            self._original.forget_voice(entry.source)
            self.voice_deleted.emit(entry.source)
            if os.path.normcase(self._selected_voice) == os.path.normcase(entry.source):
                self._selected_voice = "anna"
            self._refresh_voice_list()
            self._update_actions()
            self._set_voice_status(f"Deleted '{entry.label}'.")
        except Exception as exc:
            QMessageBox.warning(self, "Delete Failed", str(exc))

    def _show_prompt_progress(self, percent: int) -> None:
        self._prompt_progress.setRange(0, 0 if percent < 0 else 100)
        if percent >= 0:
            self._prompt_progress.setValue(percent)
        self._prompt_progress.show()

    def _generate_prompt_voice(self) -> None:
        if self._prompt_busy:
            return
        if self._engine is None:
            self._prompt_status.setText("Voice generation is unavailable.")
            return
        desc = self._gen_desc.text().strip()
        if len(desc) < 3:
            self._prompt_status.setText("Enter a short voice description first.")
            return
        self._prompt_busy = True
        self._sync_eye()
        self._gen_btn.setEnabled(False)
        self._gen_btn.setText("Generating…")
        self._prompt_status.setText("Preparing voice generator…")
        self._show_prompt_progress(-1)
        self._update_actions()
        emotion = self._gen_emotion.currentData()
        gender = self._gen_gender.currentData()
        emotion = None if emotion == "auto" else emotion
        gender = None if gender == "auto" else gender
        name = self._clone_name.text().strip()
        speed = self._gen_speed.value()
        pitch = self._gen_pitch.value()

        def worker() -> None:
            try:
                out_path = self._engine.generate_prompt_voice(
                    description=desc,
                    name=name,
                    emotion=emotion,
                    gender=gender,
                    speed=speed,
                    pitch=pitch,
                    on_status=lambda m: self._sig_prompt_status.emit(m),
                    on_progress=self._sig_prompt_progress.emit,
                )
                self._sig_prompt_voice_done.emit(str(out_path), "")
            except Exception as exc:
                self._sig_prompt_voice_done.emit("", str(exc))

        threading.Thread(target=worker, name="VelviGenVoice", daemon=True).start()

    def _on_prompt_voice_done(self, path: str, err: str) -> None:
        self._prompt_progress.hide()
        self._prompt_busy = False
        self._sync_eye()
        self._gen_btn.setEnabled(True)
        self._gen_btn.setText("Generate voice")
        self._update_actions()
        if err:
            self._prompt_status.setText(f"Generation failed: {err}")
            return
        self._clone_name.clear()
        self._gen_desc.clear()
        self._prompt_status.clear()
        self._added(path)

    # ---------------- Trigger helpers ----------------

    def _make_trigger_combo(self, current: str) -> Choice:
        combo = Choice()
        combo.setFixedWidth(196)
        for label, binding in _TRIGGER_PRESETS:
            combo.addItem(label, binding)
        idx = combo.findData(current.lower())
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.addItem(format_trigger_label(current, short=True), current)
            combo.setCurrentIndex(combo.count() - 1)
        combo.setToolTip(combo.currentText())
        combo.currentTextChanged.connect(combo.setToolTip)
        return combo

    def event(self, event):
        if event.type() == QEvent.WindowDeactivate and getattr(self, "_capturing_which", None):
            self._cancel_capture()
        return super().event(event)

    def _preview_shortcut(self):
        preview = getattr(self._hooks, "capture_preview", "")
        if preview:
            self._capture_hint.setText(f"{format_trigger_label(preview, short=True)}   ·   Release to finish. Esc cancels.")

    def _cancel_capture(self):
        if self._capturing_which:
            self._hooks.cancel_capture()
            self._on_trigger_captured(self._capturing_which, None)

    def _begin_trigger_capture(self, which):
        if self._hooks is None:
            self._capture_hint.setText("Shortcut recording is unavailable.")
            return
        if self._capturing_which == which:
            self._cancel_capture()
            return
        self._cancel_capture()
        self._capturing_which = which
        self._read_rec_btn.setText("Cancel" if which == "read" else "Record")
        self._pause_rec_btn.setText("Cancel" if which == "pause" else "Record")
        self._capture_hint.setText("Hold the keys or buttons together, then release. Esc cancels.")
        self._hooks.start_capture(lambda binding: self._sig_trigger_captured.emit(which, binding))
        self._capture_timer.start()
        self._update_actions()

    def _on_trigger_captured(self, which, binding):
        if self._capturing_which != which:
            return
        self._capture_timer.stop()
        self._capturing_which = None
        self._read_rec_btn.setText("Record")
        self._pause_rec_btn.setText("Record")
        self._capture_hint.clear()
        if binding:
            combo = self._read_combo if which == "read" else self._pause_combo
            value = normalize_trigger(binding)
            if value:
                self._sync_combo_binding(combo, value)
                self._capture_hint.setText(f"Recorded   ·   {format_trigger_label(value, short=True)}")
            else:
                self._capture_hint.setText("Try a key, a side button or a key with a click.")
        self._update_actions()

    def _sync_combo_binding(self, combo: Choice, binding: str) -> None:
        combo.blockSignals(True)
        idx = combo.findData(binding)
        if idx < 0:
            combo.addItem(format_trigger_label(binding, short=True), binding)
            idx = combo.count() - 1
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        combo.setToolTip(combo.currentText())

    def _reset_default_triggers(self) -> None:
        self._cancel_capture()
        self._capture_hint.clear()
        self._sync_combo_binding(self._read_combo, DEFAULT_READ_TRIGGER)
        self._sync_combo_binding(self._pause_combo, DEFAULT_PAUSE_TRIGGER)
        self._swallow_combo.setCurrentIndex(0)
        self._update_actions()

    def _reset_positions(self):
        self._reset_pending = not self._reset_pending
        self._position_btn.setText("Undo reset" if self._reset_pending else "Reset positions")
        self._update_actions()

    def _reset_engine_specs(self) -> None:
        self._flow_gain_spin.setValue(FLOW_GAIN)
        self._threads_spin.setValue(CPU_THREADS)
        self._codec_combo.setCurrentIndex(0)

    # ---------------- Save / Close ----------------

    def _pending_settings(self) -> ReaderSettings:
        updated = replace(self._original)
        updated.voice = self._selected_voice
        updated.favorite_voices = list(self._favorites.values())
        updated.read_trigger = self._read_combo.currentData()
        updated.pause_trigger = self._pause_combo.currentData()
        updated.read_swallow_mode = str(self._swallow_combo.currentData())
        updated.earcons_enabled = self._chk_earcons.isChecked()
        updated.dismiss_on_finish = self._chk_dismiss.isChecked()
        updated.speed = round(self._speed_spin.value(), 2)
        updated.volume = round(self._vol_slider.value() / 100.0, 2)
        updated.soften_sibilance = self._soften.isChecked()
        updated.highlight_mode = str(self._hl_combo.currentData())
        updated.highlight_style = self._spoken_art.selected_style
        updated.hover_style = self._hover_art.selected_style
        updated.highlight_color = self._spoken_art.color
        updated.hover_color = self._hover_art.color
        updated.follow_style = str(self._style_combo.currentData())
        updated.reader_font_size = int(self._font_spin.value())
        updated.auto_scroll = self._chk_autoscroll.isChecked()
        updated.scroll_return_delay = self._scroll_delay.value()
        updated.start_with_windows = self._chk_startup.isChecked()
        updated.flow_gain = round(self._flow_gain_spin.value(), 2)
        updated.cpu_threads = int(self._threads_spin.value())
        updated.codec = str(self._codec_combo.currentData())
        if self._reset_pending:
            updated.blob_pos = updated.reader_rect = None
        return updated.sanitize()

    def _update_actions(self):
        state = self._pending_settings()
        conflict = state.read_trigger != "none" and state.read_trigger == state.pause_trigger
        dirty = state != self._original or self._reset_pending
        busy = self._mic.recording or self._prompt_busy
        for i in range(3):
            self._methods.button(i).setEnabled(not busy)
        for i in range(1, self._tabs.count()):
            self._nav.button(i).setEnabled(not busy)
        for field in (self._gen_desc, self._gen_gender, self._gen_emotion, self._gen_speed, self._gen_pitch):
            field.setEnabled(not busy)
        self._back_btn.setEnabled(not busy)
        self._clone_name.setEnabled(not busy)
        self._save.setEnabled(dirty and not conflict and not busy and not self._capturing_which)
        self._notice.setText("Choose different keys in Shortcuts." if conflict else "Unsaved changes" if dirty else "")

    def _on_save(self):
        if not self._save.isEnabled():
            return
        updated = self._pending_settings()
        if self._reset_pending and self._on_reset_positions:
            self._on_reset_positions()

        engine_reload_needed = (
            abs(updated.flow_gain - self._original.flow_gain) > 1e-4
            or updated.cpu_threads != self._original.cpu_threads
            or updated.codec != self._original.codec
        )
        self.settings_saved.emit(updated, engine_reload_needed)
        self.accept()

    def done(self, result):
        self._cancel_capture()
        self._stop_preview()
        if self._mic.recording:
            self._discard_recording()
        super().done(result)
