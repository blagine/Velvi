"""Full 4-tab Velvi Settings Studio: Voices & Cloning, Controls & Triggers, Playback & Appearance, Engine."""

from __future__ import annotations

from dataclasses import replace
import logging
import os
from pathlib import Path
import threading

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
import sounddevice as sd

from ..config import (
    CODEC,
    CPU_THREADS,
    DEFAULT_PAUSE_TRIGGER,
    DEFAULT_READ_TRIGGER,
    FLOW_GAIN,
    LOG_PATH,
    ReaderSettings,
    format_trigger_label,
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

log = logging.getLogger("velvi.settings")

_TRIGGER_PRESETS = [
    ("MB5 (Side Forward)", "mouse:xbutton2"),
    ("MB4 (Side Back)", "mouse:xbutton1"),
    ("Mouse Middle Button", "mouse:middle"),
    ("F6", "key:0x75"),
    ("F5", "key:0x74"),
    ("F7", "key:0x76"),
    ("F8", "key:0x77"),
    ("F9", "key:0x78"),
    ("Unbound", "none"),
]


class SettingsDialog(QDialog):
    """Comprehensive dark 4-tab Settings Studio for Velvi."""

    settings_saved = Signal(object, bool)  # (ReaderSettings, engine_reload_needed)
    reload_engine_requested = Signal()

    _sig_trigger_captured = Signal(str, object)  # (which, binding_or_none)
    _sig_prompt_voice_done = Signal(str, str)  # (path_or_empty, error_msg)
    _sig_preview_status = Signal(str)
    _sig_prompt_status = Signal(str)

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
        self.setWindowTitle("Velvi Settings Studio")
        self.setMinimumSize(620, 610)
        self._original = replace(settings)
        self._presets = list(presets)
        self._engine = engine
        self._hooks = hooks
        self._on_reset_positions = on_reset_positions
        self._normalizer_mode = normalizer_mode
        self._selected_voice = settings.voice
        self._read_trigger = settings.read_trigger
        self._pause_trigger = settings.pause_trigger
        self._capturing_which: str | None = None
        self._mic = MicRecorder()
        self._prompt_busy = False

        self._sig_trigger_captured.connect(self._on_trigger_captured)
        self._sig_prompt_voice_done.connect(self._on_prompt_voice_done)
        self._sig_preview_status.connect(self._set_voice_status)
        self._sig_prompt_status.connect(lambda m: self._prompt_status.setText(m))

        self._mic_timer = QTimer(self)
        self._mic_timer.setInterval(33)
        self._mic_timer.timeout.connect(self._update_mic_meter)

        self._apply_stylesheet()

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        hdr = QLabel("Velvi Settings Studio")
        hdr.setStyleSheet("font-size: 18px; font-weight: 700; color: #FFFFFF;")
        root.addWidget(hdr)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_voices_tab(), "Voices & Cloning")
        self._tabs.addTab(self._build_triggers_tab(), "Controls & Triggers")
        self._tabs.addTab(self._build_playback_tab(), "Playback & UI")
        self._tabs.addTab(self._build_engine_tab(), "Engine")
        root.addWidget(self._tabs, 1)

        # Footer action bar
        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save & Apply")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._on_save)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        root.addLayout(footer)

        self._refresh_voice_list()

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background-color: #12171F;
                color: #DCE7F5;
                font-family: "Segoe UI";
                font-size: 12.5px;
            }
            QLabel { color: #C9D8EB; }
            QTabWidget::pane {
                border: 1px solid #28364A;
                border-radius: 10px;
                background-color: #161D28;
                padding: 10px;
            }
            QTabBar::tab {
                background: #1A2331;
                color: #9FB6D1;
                border: 1px solid #28364A;
                border-bottom: none;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                padding: 7px 14px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background: #161D28;
                color: #FFFFFF;
                border-color: #388CE8;
            }
            QGroupBox {
                border: 1px solid #2A384D;
                border-radius: 9px;
                margin-top: 10px;
                padding: 10px 10px 8px 10px;
                font-weight: 700;
                color: #82C4FF;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px;
            }
            QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QListWidget {
                background-color: #1B2432;
                color: #EAF2FD;
                border: 1px solid #304156;
                border-radius: 7px;
                padding: 5px 8px;
            }
            QListWidget::item {
                padding: 5px 8px;
                border-radius: 5px;
            }
            QListWidget::item:selected {
                background-color: #196EC4;
                color: #FFFFFF;
            }
            QCheckBox { color: #DCE7F5; spacing: 8px; }
            QPushButton {
                background-color: #213044;
                color: #E4F0FF;
                border: 1px solid #385170;
                border-radius: 7px;
                padding: 5px 12px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #2B405A; }
            QPushButton:disabled { color: #6E8299; background-color: #1A2330; border-color: #263344; }
            QPushButton#PrimaryBtn {
                background-color: #0D8AE8;
                border-color: #2E9FF5;
                color: #FFFFFF;
                padding: 6px 16px;
            }
            QPushButton#PrimaryBtn:hover { background-color: #1C98F5; }
            QPushButton#DangerBtn {
                background-color: #4D2228;
                border-color: #7D333D;
                color: #FFD7DC;
            }
            QPushButton#DangerBtn:hover { background-color: #6B2D35; }
            QPushButton#RecordBtn {
                background-color: #6E242D;
                border-color: #B03A48;
                color: #FFFFFF;
            }
            QProgressBar {
                background-color: #1A222E;
                border: 1px solid #2D3D52;
                border-radius: 5px;
                height: 12px;
                text-align: center;
            }
            QProgressBar::chunk {
                background-color: #2E9FF5;
                border-radius: 4px;
            }
            QFrame#InfoCard {
                background-color: #1B2432;
                border: 1px solid #2D3E54;
                border-radius: 9px;
            }
            """
        )

    # ---------------- Tab 1: Voices & Cloning ----------------

    def _build_voices_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setSpacing(10)

        # Active voice row
        active_row = QHBoxLayout()
        self._active_voice_lbl = QLabel()
        self._active_voice_lbl.setStyleSheet("font-weight: 700; color: #7CC2FF;")
        active_row.addWidget(self._active_voice_lbl, 1)
        prev_active_btn = QPushButton("▶ Preview Active")
        prev_active_btn.clicked.connect(lambda: self._preview_voice(self._selected_voice))
        active_row.addWidget(prev_active_btn)
        lay.addLayout(active_row)

        # Search + Voice list
        self._voice_filter = QLineEdit()
        self._voice_filter.setPlaceholderText("Filter custom clones and preset voices…")
        self._voice_filter.textChanged.connect(self._refresh_voice_list)
        lay.addWidget(self._voice_filter)

        self._voice_list = QListWidget()
        self._voice_list.setMinimumHeight(140)
        self._voice_list.itemDoubleClicked.connect(lambda _it: self._use_selected_voice())
        self._voice_list.currentItemChanged.connect(self._on_voice_list_selection)
        lay.addWidget(self._voice_list, 1)

        # List action row
        act_row = QHBoxLayout()
        self._use_voice_btn = QPushButton("Use Selected")
        self._use_voice_btn.setObjectName("PrimaryBtn")
        self._use_voice_btn.clicked.connect(self._use_selected_voice)
        self._preview_btn = QPushButton("▶ Preview")
        self._preview_btn.clicked.connect(self._preview_selected_voice)
        open_dir_btn = QPushButton("Open Voices Folder")
        open_dir_btn.clicked.connect(lambda: QDesktopServices.openUrl(f"file:///{resolve_voices_dir().as_posix()}"))
        self._delete_voice_btn = QPushButton("Delete")
        self._delete_voice_btn.setObjectName("DangerBtn")
        self._delete_voice_btn.clicked.connect(self._delete_selected_voice)
        act_row.addWidget(self._use_voice_btn)
        act_row.addWidget(self._preview_btn)
        act_row.addWidget(open_dir_btn)
        act_row.addStretch(1)
        act_row.addWidget(self._delete_voice_btn)
        lay.addLayout(act_row)

        self._voice_status = QLabel("")
        self._voice_status.setStyleSheet("color: #93B5D9; font-size: 11.5px;")
        lay.addWidget(self._voice_status)

        # Clone New Voice (Import + Mic Recorder)
        clone_box = QGroupBox("Clone a New Voice (3+ seconds recommended)")
        c_lay = QVBoxLayout(clone_box)
        c_row1 = QHBoxLayout()
        self._clone_name = QLineEdit()
        self._clone_name.setPlaceholderText("New voice name (e.g., my_voice)")
        import_btn = QPushButton("Import Audio File…")
        import_btn.clicked.connect(self._import_audio_clone)
        c_row1.addWidget(self._clone_name, 1)
        c_row1.addWidget(import_btn)
        c_lay.addLayout(c_row1)

        mic_row = QHBoxLayout()
        self._mic_btn = QPushButton("● Record Mic")
        self._mic_btn.setObjectName("RecordBtn")
        self._mic_btn.clicked.connect(self._toggle_mic_recording)
        self._mic_timer_lbl = QLabel("00:00")
        self._mic_timer_lbl.setMinimumWidth(42)
        self._mic_meter = QProgressBar()
        self._mic_meter.setRange(0, 100)
        self._mic_meter.setValue(0)
        self._mic_meter.setTextVisible(False)
        mic_row.addWidget(self._mic_btn)
        mic_row.addWidget(self._mic_timer_lbl)
        mic_row.addWidget(self._mic_meter, 1)
        c_lay.addLayout(mic_row)
        lay.addWidget(clone_box)

        # AI Prompt Voice Generator
        gen_box = QGroupBox("Generate New AI Voice from Text Prompt")
        g_lay = QVBoxLayout(gen_box)
        g_row1 = QHBoxLayout()
        self._gen_name = QLineEdit()
        self._gen_name.setPlaceholderText("Voice name")
        self._gen_name.setMaximumWidth(130)
        self._gen_desc = QLineEdit()
        self._gen_desc.setPlaceholderText("e.g., warm calm narrator with crisp diction")
        g_row1.addWidget(self._gen_name)
        g_row1.addWidget(self._gen_desc, 1)
        g_lay.addLayout(g_row1)

        g_row2 = QHBoxLayout()
        self._gen_emotion = QComboBox()
        self._gen_emotion.addItems(["(auto emotion)", "calm", "happy", "sad", "angry", "fearful", "surprise", "disgust"])
        self._gen_gender = QComboBox()
        self._gen_gender.addItems(["(auto gender)", "female", "male"])
        self._gen_speed = QDoubleSpinBox()
        self._gen_speed.setRange(0.5, 1.5)
        self._gen_speed.setSingleStep(0.05)
        self._gen_speed.setValue(1.0)
        self._gen_speed.setPrefix("Spd ")
        self._gen_pitch = QDoubleSpinBox()
        self._gen_pitch.setRange(-4.0, 4.0)
        self._gen_pitch.setSingleStep(0.5)
        self._gen_pitch.setValue(0.0)
        self._gen_pitch.setPrefix("Pitch ")
        self._gen_btn = QPushButton("Generate Voice")
        self._gen_btn.clicked.connect(self._generate_prompt_voice)
        g_row2.addWidget(self._gen_emotion)
        g_row2.addWidget(self._gen_gender)
        g_row2.addWidget(self._gen_speed)
        g_row2.addWidget(self._gen_pitch)
        g_row2.addWidget(self._gen_btn)
        g_lay.addLayout(g_row2)

        self._prompt_status = QLabel("")
        self._prompt_status.setStyleSheet("color: #93B5D9; font-size: 11px;")
        g_lay.addWidget(self._prompt_status)
        lay.addWidget(gen_box)
        return tab

    # ---------------- Tab 2: Controls & Triggers ----------------

    def _build_triggers_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setSpacing(12)

        note = QLabel(
            "Default triggers are MB5 (Side Forward) for Read/Stop and "
            "MB4 (Side Back) for Pause/Resume. Click 'Record…' to bind "
            "any mouse side button or keyboard key live."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #9FB5CE; font-size: 12px;")
        lay.addWidget(note)

        # Read / Stop group
        read_box = QGroupBox("Read Selected Text / Stop & Dismiss")
        rl = QHBoxLayout(read_box)
        self._read_badge = QLabel(format_trigger_label(self._read_trigger))
        self._read_badge.setStyleSheet("font-weight: 700; color: #FFFFFF; background: #1E324A; border-radius: 6px; padding: 5px 10px;")
        self._read_combo = self._make_trigger_combo(self._read_trigger)
        self._read_combo.currentIndexChanged.connect(lambda: self._on_trigger_combo("read"))
        self._read_rec_btn = QPushButton("Record…")
        self._read_rec_btn.clicked.connect(lambda: self._begin_trigger_capture("read"))
        rl.addWidget(self._read_badge, 1)
        rl.addWidget(self._read_combo)
        rl.addWidget(self._read_rec_btn)
        lay.addWidget(read_box)

        # Pause / Resume group
        pause_box = QGroupBox("Pause / Resume Toggle (Always passes through to Wispr Flow)")
        pl = QHBoxLayout(pause_box)
        self._pause_badge = QLabel(format_trigger_label(self._pause_trigger))
        self._pause_badge.setStyleSheet("font-weight: 700; color: #FFFFFF; background: #1E324A; border-radius: 6px; padding: 5px 10px;")
        self._pause_combo = self._make_trigger_combo(self._pause_trigger)
        self._pause_combo.currentIndexChanged.connect(lambda: self._on_trigger_combo("pause"))
        self._pause_rec_btn = QPushButton("Record…")
        self._pause_rec_btn.clicked.connect(lambda: self._begin_trigger_capture("pause"))
        pl.addWidget(self._pause_badge, 1)
        pl.addWidget(self._pause_combo)
        pl.addWidget(self._pause_rec_btn)
        lay.addWidget(pause_box)

        # Passthrough & feedback
        opts_box = QGroupBox("Behavior")
        ol = QFormLayout(opts_box)
        self._swallow_combo = QComboBox()
        self._swallow_combo.addItem("Swallow Read/Stop button while speaking (Recommended)", "when_active")
        self._swallow_combo.addItem("Always swallow Read/Stop button", "always")
        self._swallow_combo.addItem("Never swallow (always pass through)", "never")
        sidx = self._swallow_combo.findData(self._original.read_swallow_mode)
        self._swallow_combo.setCurrentIndex(max(0, sidx))
        ol.addRow("Passthrough:", self._swallow_combo)

        self._chk_earcons = QCheckBox("Play subtle start / stop earcon chimes")
        self._chk_earcons.setChecked(self._original.earcons_enabled)
        ol.addRow("", self._chk_earcons)

        self._chk_dismiss = QCheckBox("Auto-dismiss overlay when reading finishes")
        self._chk_dismiss.setChecked(self._original.dismiss_on_finish)
        ol.addRow("", self._chk_dismiss)
        lay.addWidget(opts_box)

        self._capture_hint = QLabel("")
        self._capture_hint.setStyleSheet("color: #7CC2FF; font-weight: 600;")
        lay.addWidget(self._capture_hint)

        reset_trig_btn = QPushButton("Reset Triggers to MB4 / MB5")
        reset_trig_btn.clicked.connect(self._reset_default_triggers)
        lay.addWidget(reset_trig_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        return tab

    # ---------------- Tab 3: Playback & UI ----------------

    def _build_playback_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        form.setVerticalSpacing(12)
        form.setHorizontalSpacing(14)

        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.5, 2.5)
        self._speed_spin.setSingleStep(0.05)
        self._speed_spin.setSuffix("×")
        self._speed_spin.setValue(self._original.speed)
        form.addRow("Default Speed:", self._speed_spin)

        vol_row = QHBoxLayout()
        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(int(round(self._original.volume * 100)))
        self._vol_lbl = QLabel(f"{self._vol_slider.value()}%")
        self._vol_lbl.setMinimumWidth(38)
        self._vol_slider.valueChanged.connect(lambda v: self._vol_lbl.setText(f"{v}%"))
        vol_row.addWidget(self._vol_slider, 1)
        vol_row.addWidget(self._vol_lbl)
        form.addRow("Default Volume:", vol_row)

        self._hl_combo = QComboBox()
        self._hl_combo.addItem("Word Highlight", "word")
        self._hl_combo.addItem("Sentence Highlight", "sentence")
        self._hl_combo.addItem("Off (Blob Only)", "off")
        hidx = self._hl_combo.findData(self._original.highlight_mode)
        self._hl_combo.setCurrentIndex(max(0, hidx))
        form.addRow("Highlight Mode:", self._hl_combo)

        self._style_combo = QComboBox()
        self._style_combo.addItem("On-Screen Flow (Highlight directly on page)", "on_screen")
        self._style_combo.addItem("Popup Reader Window (Floating text card)", "popup")
        st_idx = self._style_combo.findData(self._original.follow_style)
        self._style_combo.setCurrentIndex(max(0, st_idx))
        form.addRow("Follow-Along Style:", self._style_combo)

        self._font_spin = QSpinBox()
        self._font_spin.setRange(10, 20)
        self._font_spin.setSuffix(" pt")
        self._font_spin.setValue(self._original.reader_font_size)
        self._font_spin.setEnabled(self._original.follow_style == "popup")
        self._style_combo.currentIndexChanged.connect(
            lambda: self._font_spin.setEnabled(self._style_combo.currentData() == "popup")
        )
        form.addRow("Popup Font Size:", self._font_spin)

        self._chk_autoscroll = QCheckBox("Auto-scroll reader overlay with active word")
        self._chk_autoscroll.setChecked(self._original.auto_scroll)
        form.addRow("", self._chk_autoscroll)

        self._chk_startup = QCheckBox("Start automatically on Windows sign-in")
        self._chk_startup.setChecked(self._original.start_with_windows)
        form.addRow("", self._chk_startup)

        reset_pos_btn = QPushButton("Reset Saved Blob & Reader Positions")
        reset_pos_btn.clicked.connect(self._reset_positions)
        form.addRow("", reset_pos_btn)
        return tab

    # ---------------- Tab 4: Engine & Diagnostics ----------------

    def _build_engine_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setSpacing(12)

        card = QFrame()
        card.setObjectName("InfoCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        hdr = QLabel("Runtime Status")
        hdr.setStyleSheet("font-weight: 700; color: #7CC2FF;")
        cl.addWidget(hdr)
        info = QLabel(
            f"Bundle: VelvetVoice Small (18M)  ·  Enhancement: LavaSR (CPU)\n"
            f"Normalizer: Always ON ({self._normalizer_mode} accelerated)\n"
            f"Models folder: {resolve_models_dir()}\n"
            f"Voices folder: {resolve_voices_dir()}"
        )
        info.setStyleSheet("color: #A9BFD8; font-size: 11.5px; line-height: 1.45;")
        info.setWordWrap(True)
        cl.addWidget(info)
        lay.addWidget(card)

        tune_box = QGroupBox("Advanced Engine Parameters (changes trigger engine reload)")
        fl = QFormLayout(tune_box)
        self._flow_gain_spin = QDoubleSpinBox()
        self._flow_gain_spin.setRange(0.5, 1.5)
        self._flow_gain_spin.setSingleStep(0.05)
        self._flow_gain_spin.setValue(self._original.flow_gain)
        fl.addRow("Flow Gain:", self._flow_gain_spin)

        self._threads_spin = QSpinBox()
        self._threads_spin.setRange(1, 8)
        self._threads_spin.setValue(self._original.cpu_threads)
        fl.addRow("CPU Threads:", self._threads_spin)

        self._codec_combo = QComboBox()
        self._codec_combo.addItem("48 kHz + LavaSR (Recommended)", "48k")
        self._codec_combo.addItem("24 kHz (Slightly lighter)", "24k")
        cidx = self._codec_combo.findData(self._original.codec)
        self._codec_combo.setCurrentIndex(max(0, cidx))
        fl.addRow("Codec:", self._codec_combo)
        lay.addWidget(tune_box)

        btn_row = QHBoxLayout()
        reset_spec_btn = QPushButton("Reset Recommended Specs")
        reset_spec_btn.clicked.connect(self._reset_engine_specs)
        open_log_btn = QPushButton("Open Log File")
        open_log_btn.clicked.connect(lambda: QDesktopServices.openUrl(f"file:///{LOG_PATH.as_posix()}"))
        reload_btn = QPushButton("Reload Engine Now")
        reload_btn.clicked.connect(self.reload_engine_requested.emit)
        btn_row.addWidget(reset_spec_btn)
        btn_row.addWidget(open_log_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(reload_btn)
        lay.addLayout(btn_row)
        lay.addStretch(1)
        return tab

    # ---------------- Voice helpers ----------------

    def _set_voice_status(self, msg: str) -> None:
        self._voice_status.setText(msg)

    def _refresh_voice_list(self) -> None:
        q = (self._voice_filter.text() or "").strip().lower()
        self._voice_list.clear()

        active_name = Path(self._selected_voice).stem if Path(self._selected_voice).suffix else self._selected_voice
        self._active_voice_lbl.setText(f"Active voice: {active_name}")

        custom_entries = list_custom_voices()
        for entry in custom_entries:
            if q and q not in entry.label.lower():
                continue
            dur_txt = f"{entry.duration_s:.1f}s" if entry.duration_s is not None else "?"
            size_txt = f"{entry.size_kb:.0f} KB" if entry.size_kb is not None else ""
            tag = "Clone" if entry.managed else "Library Clone"
            item = QListWidgetItem(f"[{tag}]  {entry.label}   ({dur_txt} · {size_txt})")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self._voice_list.addItem(item)
            if os.path.normcase(entry.source) == os.path.normcase(self._selected_voice):
                self._voice_list.setCurrentItem(item)

        for preset in self._presets:
            if q and q not in preset.lower():
                continue
            entry = VoiceEntry(name=preset, label=preset, source=preset, kind="preset", managed=False)
            item = QListWidgetItem(f"[Preset]  {preset}")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self._voice_list.addItem(item)
            if preset == self._selected_voice:
                self._voice_list.setCurrentItem(item)

        self._on_voice_list_selection()

    def _on_voice_list_selection(self) -> None:
        item = self._voice_list.currentItem()
        entry: VoiceEntry | None = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self._use_voice_btn.setEnabled(entry is not None)
        self._preview_btn.setEnabled(entry is not None)
        self._delete_voice_btn.setEnabled(bool(entry and entry.managed))

    def _use_selected_voice(self) -> None:
        item = self._voice_list.currentItem()
        if item is None:
            return
        entry: VoiceEntry = item.data(Qt.ItemDataRole.UserRole)
        self._selected_voice = entry.source
        self._active_voice_lbl.setText(f"Active voice: {entry.label}")
        self._set_voice_status(f"Selected '{entry.label}'. Click Save & Apply to switch.")

    def _preview_selected_voice(self) -> None:
        item = self._voice_list.currentItem()
        if item is None:
            return
        entry: VoiceEntry = item.data(Qt.ItemDataRole.UserRole)
        self._preview_voice(entry.source)

    def _preview_voice(self, source: str) -> None:
        if self._engine is None:
            return
        self._set_voice_status("Playing preview…")

        def worker() -> None:
            try:
                pcm, sr = self._engine.preview_voice(source)
                sd.stop()
                sd.play(pcm, sr)
                self._sig_preview_status.emit("Preview playing.")
            except Exception as exc:
                self._sig_preview_status.emit(f"Preview failed: {exc}")

        threading.Thread(target=worker, name="VelviPreview", daemon=True).start()

    def _import_audio_clone(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Reference Voice Audio (3+ seconds)",
            str(Path.home()),
            "Audio Files (*.wav *.wave *.flac *.ogg)",
        )
        if not path:
            return
        try:
            entry = import_voice_file(path, self._clone_name.text().strip())
            self._clone_name.clear()
            self._selected_voice = entry.source
            self._refresh_voice_list()
            self._set_voice_status(f"Imported & selected '{entry.label}' ({entry.duration_s:.1f}s).")
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    def _toggle_mic_recording(self) -> None:
        if not self._mic.recording:
            try:
                self._mic.start()
                self._mic_btn.setText("■ Stop & Save")
                self._mic_timer.start()
                self._set_voice_status("Recording microphone… speak naturally for 4–10 seconds.")
            except Exception as exc:
                QMessageBox.warning(self, "Microphone Error", f"Could not start recording:\n{exc}")
        else:
            self._mic_timer.stop()
            pcm = self._mic.stop()
            self._mic_btn.setText("● Record Mic")
            self._mic_meter.setValue(0)
            self._mic_timer_lbl.setText("00:00")
            try:
                entry = save_recorded_voice(pcm, self._mic.sample_rate, self._clone_name.text().strip())
                self._clone_name.clear()
                self._selected_voice = entry.source
                self._refresh_voice_list()
                self._set_voice_status(f"Saved & selected recording '{entry.label}' ({entry.duration_s:.1f}s).")
            except Exception as exc:
                QMessageBox.warning(self, "Recording Too Short", str(exc))

    def _update_mic_meter(self) -> None:
        if not self._mic.recording:
            return
        s = int(self._mic.elapsed_s)
        self._mic_timer_lbl.setText(f"{s // 60:02d}:{s % 60:02d}")
        lvl = int(min(100.0, self._mic.rms * 380.0))
        self._mic_meter.setValue(lvl)

    def _delete_selected_voice(self) -> None:
        item = self._voice_list.currentItem()
        if item is None:
            return
        entry: VoiceEntry = item.data(Qt.ItemDataRole.UserRole)
        if not entry.managed:
            return
        reply = QMessageBox.question(
            self,
            "Delete Custom Voice",
            f"Delete '{entry.label}' from Velvi's managed voices folder?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_managed_voice(entry.source)
            if os.path.normcase(self._selected_voice) == os.path.normcase(entry.source):
                self._selected_voice = "anna"
            self._refresh_voice_list()
            self._set_voice_status(f"Deleted '{entry.label}'.")
        except Exception as exc:
            QMessageBox.warning(self, "Delete Failed", str(exc))

    def _generate_prompt_voice(self) -> None:
        if self._prompt_busy or self._engine is None:
            return
        desc = self._gen_desc.text().strip()
        if len(desc) < 3:
            self._prompt_status.setText("Enter a short voice description first.")
            return
        self._prompt_busy = True
        self._gen_btn.setEnabled(False)
        emotion = self._gen_emotion.currentText()
        emotion = None if emotion.startswith("(") else emotion
        gender = self._gen_gender.currentText()
        gender = None if gender.startswith("(") else gender
        name = self._gen_name.text().strip()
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
                )
                self._sig_prompt_voice_done.emit(str(out_path), "")
            except Exception as exc:
                self._sig_prompt_voice_done.emit("", str(exc))

        threading.Thread(target=worker, name="VelviGenVoice", daemon=True).start()

    def _on_prompt_voice_done(self, path: str, err: str) -> None:
        self._prompt_busy = False
        self._gen_btn.setEnabled(True)
        if err:
            self._prompt_status.setText(f"Generation failed: {err}")
            return
        self._selected_voice = path
        self._gen_name.clear()
        self._refresh_voice_list()
        self._prompt_status.setText(f"Created & selected '{Path(path).stem}'!")

    # ---------------- Trigger helpers ----------------

    def _make_trigger_combo(self, current: str) -> QComboBox:
        combo = QComboBox()
        for label, binding in _TRIGGER_PRESETS:
            combo.addItem(label, binding)
        idx = combo.findData(current.lower())
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.addItem(f"Custom: {format_trigger_label(current)}", current)
            combo.setCurrentIndex(combo.count() - 1)
        return combo

    def _on_trigger_combo(self, which: str) -> None:
        if which == "read":
            val = str(self._read_combo.currentData())
            self._read_trigger = val
            self._read_badge.setText(format_trigger_label(val))
        else:
            val = str(self._pause_combo.currentData())
            self._pause_trigger = val
            self._pause_badge.setText(format_trigger_label(val))

    def _begin_trigger_capture(self, which: str) -> None:
        if self._hooks is None:
            return
        self._capturing_which = which
        self._read_rec_btn.setText("Cancel" if which == "read" else "Record…")
        self._pause_rec_btn.setText("Cancel" if which == "pause" else "Record…")
        self._capture_hint.setText("Press any mouse side button or keyboard key (Esc to cancel)…")
        self._hooks.start_capture(lambda binding: self._sig_trigger_captured.emit(which, binding))

    def _on_trigger_captured(self, which: str, binding: object) -> None:
        self._capturing_which = None
        self._read_rec_btn.setText("Record…")
        self._pause_rec_btn.setText("Record…")
        if binding is None:
            self._capture_hint.setText("Capture cancelled.")
            return
        b = str(binding)
        if which == "read":
            self._read_trigger = b
            self._read_badge.setText(format_trigger_label(b))
            self._sync_combo_binding(self._read_combo, b)
        else:
            self._pause_trigger = b
            self._pause_badge.setText(format_trigger_label(b))
            self._sync_combo_binding(self._pause_combo, b)
        self._capture_hint.setText(f"Bound to {format_trigger_label(b)}. Click Save & Apply to activate.")

    def _sync_combo_binding(self, combo: QComboBox, binding: str) -> None:
        combo.blockSignals(True)
        idx = combo.findData(binding)
        if idx < 0:
            combo.addItem(f"Custom: {format_trigger_label(binding)}", binding)
            idx = combo.count() - 1
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _reset_default_triggers(self) -> None:
        self._read_trigger = DEFAULT_READ_TRIGGER
        self._pause_trigger = DEFAULT_PAUSE_TRIGGER
        self._read_badge.setText(format_trigger_label(self._read_trigger))
        self._pause_badge.setText(format_trigger_label(self._pause_trigger))
        self._sync_combo_binding(self._read_combo, self._read_trigger)
        self._sync_combo_binding(self._pause_combo, self._pause_trigger)
        self._swallow_combo.setCurrentIndex(0)
        self._capture_hint.setText("Reset to MB5 (Read/Stop) and MB4 (Pause/Resume).")

    def _reset_positions(self) -> None:
        self._original.blob_pos = None
        self._original.reader_rect = None
        if self._on_reset_positions:
            self._on_reset_positions()

    def _reset_engine_specs(self) -> None:
        self._flow_gain_spin.setValue(FLOW_GAIN)
        self._threads_spin.setValue(CPU_THREADS)
        self._codec_combo.setCurrentIndex(0)

    # ---------------- Save / Close ----------------

    def _on_save(self) -> None:
        updated = replace(self._original)
        updated.voice = self._selected_voice
        updated.read_trigger = self._read_trigger
        updated.pause_trigger = self._pause_trigger
        updated.read_swallow_mode = str(self._swallow_combo.currentData())
        updated.earcons_enabled = self._chk_earcons.isChecked()
        updated.dismiss_on_finish = self._chk_dismiss.isChecked()
        updated.speed = round(self._speed_spin.value(), 2)
        updated.volume = round(self._vol_slider.value() / 100.0, 2)
        updated.highlight_mode = str(self._hl_combo.currentData())
        updated.follow_style = str(self._style_combo.currentData())
        updated.reader_font_size = int(self._font_spin.value())
        updated.auto_scroll = self._chk_autoscroll.isChecked()
        updated.start_with_windows = self._chk_startup.isChecked()
        updated.flow_gain = round(self._flow_gain_spin.value(), 2)
        updated.cpu_threads = int(self._threads_spin.value())
        updated.codec = str(self._codec_combo.currentData())
        updated.sanitize()

        engine_reload_needed = (
            abs(updated.flow_gain - self._original.flow_gain) > 1e-4
            or updated.cpu_threads != self._original.cpu_threads
            or updated.codec != self._original.codec
        )
        self.settings_saved.emit(updated, engine_reload_needed)
        self.accept()

    def closeEvent(self, event) -> None:
        if self._hooks is not None:
            self._hooks.cancel_capture()
        if self._mic.recording:
            self._mic_timer.stop()
            self._mic.stop()
        super().closeEvent(event)
