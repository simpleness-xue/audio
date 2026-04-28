from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from src.services.audio_service import AudioService
from src.ui.waveform_widget import WaveformWidget


class WaveformPreviewDialog(QDialog):
    def __init__(self, audio_service: AudioService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.audio_service = audio_service
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.audio_output = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)
        self.player.positionChanged.connect(self._on_player_position_changed)
        self.player.durationChanged.connect(self._on_player_duration_changed)

        self._build_ui()
        self._apply_styles()

    def _build_ui(self) -> None:
        self.setModal(False)
        self.resize(1180, 680)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        self.badge_label = QLabel('波形窗口')
        self.badge_label.setObjectName('BadgeLabel')
        self.note_label = QLabel('当前窗口用于展示波形。')
        self.note_label.setWordWrap(True)

        info_grid = QGridLayout()
        info_grid.setHorizontalSpacing(10)
        info_grid.setVerticalSpacing(8)
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.preview_edit = QLineEdit()
        self.preview_edit.setReadOnly(True)
        info_grid.addWidget(QLabel('展示文件'), 0, 0)
        info_grid.addWidget(self.path_edit, 0, 1)
        info_grid.addWidget(QLabel('预览来源'), 1, 0)
        info_grid.addWidget(self.preview_edit, 1, 1)
        info_grid.setColumnStretch(1, 1)

        self.waveform_widget = WaveformWidget(self.audio_service)
        self.waveform_widget.setMinimumHeight(420)

        player_row = QHBoxLayout()
        player_row.setSpacing(8)
        self.play_button = QPushButton('播放')
        self.pause_button = QPushButton('暂停')
        self.stop_button = QPushButton('停止')
        self.position_slider = QSlider(Qt.Orientation.Horizontal)
        self.position_slider.setRange(0, 0)
        self.position_label = QLabel('00:00 / 00:00')
        player_row.addWidget(self.play_button)
        player_row.addWidget(self.pause_button)
        player_row.addWidget(self.stop_button)
        player_row.addWidget(self.position_slider, 1)
        player_row.addWidget(self.position_label)

        root.addWidget(self.badge_label)
        root.addWidget(self.note_label)
        root.addLayout(info_grid)
        root.addWidget(self.waveform_widget, 1)
        root.addLayout(player_row)

        self.play_button.clicked.connect(self.player.play)
        self.pause_button.clicked.connect(self.player.pause)
        self.stop_button.clicked.connect(self.player.stop)
        self.position_slider.sliderMoved.connect(self.player.setPosition)

    def _apply_styles(self) -> None:
        self.setStyleSheet("""
            QWidget { background: #f2ede6; color: #22313f; font-family: 'Microsoft YaHei UI'; font-size: 13px; }
            #BadgeLabel { font-size: 24px; font-weight: 700; color: #163b45; }
            QPushButton { background: #1f6f64; color: white; border: none; border-radius: 8px; padding: 8px 14px; min-height: 34px; }
            QPushButton:hover { background: #235f5a; }
            QPushButton:disabled { background: #93a7a2; }
            QLineEdit, QSlider { background: #fffdfa; }
            QLineEdit { border: 1px solid #d5cbc0; border-radius: 8px; padding: 6px; }
        """)

    def load_waveform(
        self,
        *,
        window_title: str,
        badge_text: str,
        display_path: Path,
        preview_path: Path,
        duration_seconds: float,
        note_text: str,
        trim_region: tuple[int, int] | None = None,
    ) -> None:
        self.setWindowTitle(window_title)
        self.badge_label.setText(badge_text)
        self.note_label.setText(note_text)
        self.path_edit.setText(str(display_path))
        if preview_path == display_path:
            self.preview_edit.setText('直接使用该文件生成波形')
        else:
            self.preview_edit.setText(str(preview_path))

        self.player.stop()
        self.position_slider.setRange(0, 0)
        self.position_slider.setValue(0)
        self.position_label.setText('00:00 / 00:00')
        self.waveform_widget.load_file(preview_path, duration_seconds, trim_region)
        self.player.setSource(QUrl.fromLocalFile(str(preview_path)))
        self._set_controls_enabled(True)

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (self.play_button, self.pause_button, self.stop_button, self.position_slider):
            widget.setEnabled(enabled)

    def _on_player_position_changed(self, position: int) -> None:
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(position)
        self.waveform_widget.set_progress(position)
        self._update_position_label(position, self.player.duration())

    def _on_player_duration_changed(self, duration: int) -> None:
        self.position_slider.setRange(0, max(duration, 0))
        self._update_position_label(self.player.position(), duration)

    def _update_position_label(self, position_ms: int, duration_ms: int) -> None:
        left = self.audio_service.format_duration(position_ms / 1000)
        right = self.audio_service.format_duration(duration_ms / 1000)
        self.position_label.setText(f'{left} / {right}')

    def closeEvent(self, event) -> None:
        self.player.stop()
        super().closeEvent(event)
