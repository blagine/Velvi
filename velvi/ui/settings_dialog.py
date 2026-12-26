"""Dark Qt Settings dialog with voice picker, custom .wav browser, preferences, and locked engine specs card."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
)

from ..config import ReaderSettings


class SettingsDialog(QDialog):
    """Settings window exposing reader preferences, voice cloning selection, and locked engine specs."""

    settings_saved = Signal(object)

    def __init__(self, settings: ReaderSettings, presets: list[str], normalizer_mode: str = "GPU", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Velvi Settings")
        self.setMinimumWidth(460)
        self._original = replace(settings)
        self._presets = list(presets)

        self.setStyleSheet(
            """
            QDialog {
                background-color: #131820;
                color: #DCE7F5;
                font-family: "Segoe UI";
                font-size: 13px;
            }
            QLabel { color: #C9D8EB; }
            QLineEdit, QComboBox, QDoubleSpinBox {
                background-color: #1C2430;
                color: #EAF2FD;
                border: 1px solid #304156;
                border-radius: 7px;
                padding: 5px 8px;
            }
            QCheckBox { color: #DCE7F5; spacing: 8px; }
            QPushButton {
                background-color: #213044;
                color: #E4F0FF;
                border: 1px solid #385170;
                border-radius: 7px;
                padding: 6px 14px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #2B405A; }
            QPushButton#SaveBtn {
                background-color: #0D8AE8;
                border-color: #2E9FF5;
                color: #FFFFFF;
            }
            QPushButton#SaveBtn:hover { background-color: #1C98F5; }
            QFrame#SpecsCard {
                background-color: #18202B;
                border: 1px solid #2A3A4E;
                border-radius: 10px;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        title = QLabel("Velvi Preferences")
        title.setStyleSheet("font-size: 17px; font-weight: 700; color: #FFFFFF;")
        root.addWidget(title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)

        # Voice picker (preset dropdown + custom .wav clone)
        voice_row = QHBoxLayout()
        voice_row.setSpacing(6)
        self._voice_combo = QComboBox()
        self._voice_combo.addItems(self._presets)
        self._voice_combo.addItem("Custom .wav file…", "__custom__")
        voice_row.addWidget(self._voice_combo, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_wav)
        voice_row.addWidget(browse_btn)
        form.addRow("Voice:", voice_row)

        self._custom_path_edit = QLineEdit()
        self._custom_path_edit.setPlaceholderText("Path to a 3s+ .wav voice reference for cloning")
        form.addRow("Custom WAV:", self._custom_path_edit)

        self._set_voice_widgets(settings.voice)
        self._voice_combo.currentIndexChanged.connect(self._on_voice_combo_changed)

        # Default Speed
        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.5, 2.5)
        self._speed_spin.setSingleStep(0.05)
        self._speed_spin.setSuffix("×")
        self._speed_spin.setValue(settings.speed)
        form.addRow("Default Speed:", self._speed_spin)

        # Default Volume
        vol_row = QHBoxLayout()
        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(int(round(settings.volume * 100)))
        self._vol_lbl = QLabel(f"{self._vol_slider.value()}%")
        self._vol_lbl.setMinimumWidth(36)
        self._vol_slider.valueChanged.connect(lambda v: self._vol_lbl.setText(f"{v}%"))
        vol_row.addWidget(self._vol_slider, 1)
        vol_row.addWidget(self._vol_lbl)
        form.addRow("Default Volume:", vol_row)

        # Highlight Mode
        self._hl_combo = QComboBox()
        self._hl_combo.addItem("Word", "word")
        self._hl_combo.addItem("Sentence", "sentence")
        self._hl_combo.addItem("Off (blob only)", "off")
        idx = self._hl_combo.findData(settings.highlight_mode)
        self._hl_combo.setCurrentIndex(max(0, idx))
        form.addRow("Highlight Mode:", self._hl_combo)

        # Mouse trigger
        self._mouse_combo = QComboBox()
        self._mouse_combo.addItem("None (F6 key only)", "none")
        self._mouse_combo.addItem("Mouse Button 4 (Back / XButton1)", "xbutton1")
        self._mouse_combo.addItem("Mouse Button 5 (Forward / XButton2)", "xbutton2")
        midx = self._mouse_combo.findData(settings.mouse_trigger)
        self._mouse_combo.setCurrentIndex(max(0, midx))
        form.addRow("Extra Mouse Trigger:", self._mouse_combo)

        root.addLayout(form)

        # Checkboxes
        self._chk_autoscroll = QCheckBox("Auto-scroll reader overlay with active word")
        self._chk_autoscroll.setChecked(settings.auto_scroll)
        root.addWidget(self._chk_autoscroll)

        self._chk_earcons = QCheckBox("Play subtle start / stop earcon chimes")
        self._chk_earcons.setChecked(settings.earcons_enabled)
        root.addWidget(self._chk_earcons)

        self._chk_swallow = QCheckBox("Swallow F6 while speaking (prevents accidental Wispr Flow Send)")
        self._chk_swallow.setChecked(settings.swallow_f6_when_active)
        root.addWidget(self._chk_swallow)

        self._chk_dismiss = QCheckBox("Auto-dismiss overlay when reading finishes")
        self._chk_dismiss.setChecked(settings.dismiss_on_finish)
        root.addWidget(self._chk_dismiss)

        self._chk_startup = QCheckBox("Start automatically on Windows sign-in")
        self._chk_startup.setChecked(settings.start_with_windows)
        root.addWidget(self._chk_startup)

        # Locked engine specs card (read-only)
        specs = QFrame()
        specs.setObjectName("SpecsCard")
        s_lay = QVBoxLayout(specs)
        s_lay.setContentsMargins(12, 10, 12, 10)
        s_lay.setSpacing(4)
        s_hdr = QLabel("Locked Engine Specs")
        s_hdr.setStyleSheet("font-weight: 700; color: #7CC2FF; font-size: 12px;")
        s_lay.addWidget(s_hdr)
        s_body = QLabel(
            f"Bundle: Small (18M)   ·   Codec: 48 kHz + LavaSR (CPU, 3 threads)\n"
            f"Flow gain: 0.9   ·   Normalizer: Always ON ({normalizer_mode})\n"
            f"Streaming: Sentence-chunked with priority click-to-seek"
        )
        s_body.setStyleSheet("color: #9FB5CE; font-size: 11.5px; line-height: 1.4;")
        s_lay.addWidget(s_body)
        root.addWidget(specs)

        # Buttons
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save")
        save_btn.setObjectName("SaveBtn")
        save_btn.clicked.connect(self._on_save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        root.addLayout(btns)

    def _set_voice_widgets(self, voice: str) -> None:
        if voice in self._presets:
            self._voice_combo.setCurrentText(voice)
            self._custom_path_edit.setText("")
            self._custom_path_edit.setEnabled(False)
        else:
            custom_idx = self._voice_combo.findData("__custom__")
            self._voice_combo.setCurrentIndex(custom_idx)
            self._custom_path_edit.setText(voice)
            self._custom_path_edit.setEnabled(True)

    def _on_voice_combo_changed(self) -> None:
        is_custom = self._voice_combo.currentData() == "__custom__"
        self._custom_path_edit.setEnabled(is_custom)

    def _browse_wav(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Reference Voice (.wav, 3+ seconds)",
            str(Path(self._custom_path_edit.text()).parent if self._custom_path_edit.text() else Path.home()),
            "WAV Audio (*.wav *.wave)",
        )
        if path:
            custom_idx = self._voice_combo.findData("__custom__")
            self._voice_combo.setCurrentIndex(custom_idx)
            self._custom_path_edit.setText(path)
            self._custom_path_edit.setEnabled(True)

    def _on_save(self) -> None:
        updated = replace(self._original)
        if self._voice_combo.currentData() == "__custom__":
            custom = self._custom_path_edit.text().strip()
            updated.voice = custom if custom else "anna"
        else:
            updated.voice = self._voice_combo.currentText()
        updated.speed = round(self._speed_spin.value(), 2)
        updated.volume = round(self._vol_slider.value() / 100.0, 2)
        updated.highlight_mode = str(self._hl_combo.currentData())
        updated.mouse_trigger = str(self._mouse_combo.currentData())
        updated.auto_scroll = self._chk_autoscroll.isChecked()
        updated.earcons_enabled = self._chk_earcons.isChecked()
        updated.swallow_f6_when_active = self._chk_swallow.isChecked()
        updated.dismiss_on_finish = self._chk_dismiss.isChecked()
        updated.start_with_windows = self._chk_startup.isChecked()
        updated.sanitize()
        self.settings_saved.emit(updated)
        self.accept()
