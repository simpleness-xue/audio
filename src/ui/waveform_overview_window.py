from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QCloseEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from src.services.audio_service import AudioService
from src.ui.waveform_widget import WaveformWidget


class WaveformItemCard(QGroupBox):
    def __init__(
        self,
        audio_service: AudioService,
        item: dict,
        request_play_callback: Callable[["WaveformItemCard"], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(f"{item['index']}. {item['task_name']}", parent)
        self.audio_service = audio_service
        self.item = item
        self.request_play_callback = request_play_callback

        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.85)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)

        self.player.positionChanged.connect(self._on_player_position_changed)
        self.player.durationChanged.connect(self._on_player_duration_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)

        self._build_ui()
        self._load_item()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 18, 12, 12)
        layout.setSpacing(10)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(16)
        self.format_label = QLabel()
        self.duration_label = QLabel()
        meta_row.addWidget(self.format_label)
        meta_row.addWidget(self.duration_label)
        meta_row.addStretch(1)

        self.path_label = QLabel()
        self.path_label.setWordWrap(True)

        self.waveform_widget = WaveformWidget(self.audio_service)
        self.waveform_widget.setMinimumHeight(150)
        self.waveform_widget.setMaximumHeight(210)

        control_row = QHBoxLayout()
        control_row.setSpacing(8)
        self.play_button = QPushButton("播放")
        self.pause_button = QPushButton("暂停")
        self.replay_button = QPushButton("重听")
        self.pause_button.setEnabled(False)
        self.replay_button.setEnabled(False)

        self.position_slider = QSlider(Qt.Orientation.Horizontal)
        self.position_slider.setRange(0, 0)
        self.position_slider.setTracking(True)

        self.position_label = QLabel("00:00 / 00:00")
        self.position_label.setMinimumWidth(96)

        control_row.addWidget(self.play_button)
        control_row.addWidget(self.pause_button)
        control_row.addWidget(self.replay_button)
        control_row.addWidget(self.position_slider, 1)
        control_row.addWidget(self.position_label)

        layout.addLayout(meta_row)
        layout.addWidget(self.path_label)
        layout.addWidget(self.waveform_widget)
        layout.addLayout(control_row)

        self.play_button.clicked.connect(self.play)
        self.pause_button.clicked.connect(self.pause)
        self.replay_button.clicked.connect(self.replay)
        self.position_slider.sliderMoved.connect(self.player.setPosition)

    def _load_item(self) -> None:
        self.format_label.setText(f"格式：{self.item['format_text']}")
        self.duration_label.setText(
            f"时长：{self.audio_service.format_duration(self.item['duration_seconds'])}"
        )
        self.path_label.setText(f"文件：{self.item['display_path']}")

        self.waveform_widget.load_file(
            Path(self.item["preview_path"]),
            self.item["duration_seconds"],
            self.item.get("trim_region"),
        )
        self.player.setSource(QUrl.fromLocalFile(str(self.item["preview_path"])))
        self._on_playback_state_changed(self.player.playbackState())

    def play(self) -> None:
        self.request_play_callback(self)
        self.player.play()

    def pause(self) -> None:
        self.player.pause()

    def replay(self) -> None:
        self.request_play_callback(self)
        self.player.setPosition(0)
        self.player.play()

    def stop(self) -> None:
        self.player.stop()
        self.waveform_widget.set_progress(0)
        self.position_slider.setValue(0)
        self._update_position_label(0, max(0, self.player.duration()))
        self._on_playback_state_changed(self.player.playbackState())

    def _on_player_position_changed(self, position_ms: int) -> None:
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(position_ms)
        self.waveform_widget.set_progress(position_ms)
        self._update_position_label(position_ms, self.player.duration())

    def _on_player_duration_changed(self, duration_ms: int) -> None:
        self.position_slider.setRange(0, max(0, duration_ms))
        self._update_position_label(self.player.position(), duration_ms)

    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        is_playing = state == QMediaPlayer.PlaybackState.PlayingState
        has_media = self.player.source().isValid()
        self.play_button.setEnabled(has_media and not is_playing)
        self.pause_button.setEnabled(has_media and is_playing)
        self.replay_button.setEnabled(has_media)

    def _update_position_label(self, position_ms: int, duration_ms: int) -> None:
        left = self.audio_service.format_duration(position_ms / 1000)
        right = self.audio_service.format_duration(duration_ms / 1000)
        self.position_label.setText(f"{left} / {right}")


class WaveformOverviewDialog(QDialog):
    def __init__(self, audio_service: AudioService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.audio_service = audio_service
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.item_widgets: list[WaveformItemCard] = []
        self._build_ui()
        self._apply_styles()

    def _build_ui(self) -> None:
        self.setModal(False)
        self.resize(1260, 820)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        self.badge_label = QLabel("波形总览")
        self.badge_label.setObjectName("BadgeLabel")

        self.note_label = QLabel("当前窗口会滚动展示当前列表中的全部波形。")
        self.note_label.setWordWrap(True)

        self.summary_label = QLabel("共 0 条波形")
        self.summary_label.setObjectName("SummaryLabel")

        self.skipped_label = QLabel("")
        self.skipped_label.setWordWrap(True)
        self.skipped_label.setObjectName("SkippedLabel")

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)

        self.scroll_container = QWidget()
        self.scroll_layout = QVBoxLayout(self.scroll_container)
        self.scroll_layout.setContentsMargins(8, 8, 8, 8)
        self.scroll_layout.setSpacing(12)
        self.scroll_area.setWidget(self.scroll_container)

        root.addWidget(self.badge_label)
        root.addWidget(self.note_label)
        root.addWidget(self.summary_label)
        root.addWidget(self.skipped_label)
        root.addWidget(self.scroll_area, 1)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget { background: #f2ede6; color: #22313f; font-family: 'Microsoft YaHei UI'; font-size: 13px; }
            #BadgeLabel { font-size: 24px; font-weight: 700; color: #163b45; }
            #SummaryLabel { color: #1f6f64; font-weight: 600; }
            #SkippedLabel { color: #8b5c37; }
            QScrollArea { border: 1px solid #d4c8bb; border-radius: 10px; background: #fbf8f4; }
            QGroupBox { border: 1px solid #d4c8bb; border-radius: 10px; margin-top: 12px; padding-top: 12px; background: #fbf8f4; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; color: #1f6f64; }
            QPushButton { background: #1f6f64; color: white; border: none; border-radius: 8px; padding: 8px 12px; min-height: 34px; min-width: 72px; }
            QPushButton:hover { background: #235f5a; }
            QPushButton:disabled { background: #93a7a2; }
            QSlider::groove:horizontal { height: 6px; background: #d7d1c8; border-radius: 3px; }
            QSlider::handle:horizontal { width: 14px; margin: -5px 0; border-radius: 7px; background: #1f6f64; }
            """
        )

    def load_overview(
        self,
        *,
        window_title: str,
        badge_text: str,
        note_text: str,
        items: list[dict],
        skipped: list[str],
    ) -> None:
        self.stop_all()
        self.setWindowTitle(window_title)
        self.badge_label.setText(badge_text)
        self.note_label.setText(note_text)
        self.summary_label.setText(f"共 {len(items)} 条波形")

        if skipped:
            preview = "；".join(skipped[:4])
            if len(skipped) > 4:
                preview += f"；其余 {len(skipped) - 4} 条已省略"
            self.skipped_label.setText(f"以下任务未纳入总览：{preview}")
        else:
            self.skipped_label.setText("")

        self._clear_items()
        for item in items:
            card = WaveformItemCard(self.audio_service, item, self._request_play)
            self.item_widgets.append(card)
            self.scroll_layout.addWidget(card)
        self.scroll_layout.addStretch(1)

    def _clear_items(self) -> None:
        self.stop_all()
        while self.scroll_layout.count():
            entry = self.scroll_layout.takeAt(0)
            widget = entry.widget()
            if widget is not None:
                widget.deleteLater()
        self.item_widgets.clear()

    def _request_play(self, active_card: WaveformItemCard) -> None:
        for card in self.item_widgets:
            if card is not active_card:
                card.stop()

    def stop_all(self) -> None:
        for card in self.item_widgets:
            card.stop()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop_all()
        super().closeEvent(event)
