from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QCloseEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from src.services.audio_service import AudioService
from src.ui.dual_selection_waveform_widget import DualSelectionWaveformWidget
from src.ui.editable_waveform_widget import EditableWaveformWidget
from src.ui.waveform_widget import WaveformWidget


class WaveformItemCard(QGroupBox):
    def __init__(
        self,
        audio_service: AudioService,
        item: dict,
        request_play_callback: Callable[["WaveformItemCard"], None],
        apply_trim_callback: Optional[Callable[[str, int, int], None]] = None,
        set_noise_profile_callback: Optional[Callable[[str, int, int], None]] = None,
        apply_noise_current_callback: Optional[Callable[[str, int, int], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(f"{item['index']}. {item['task_name']}", parent)
        self.setObjectName("WaveformItemCard")
        self.audio_service = audio_service
        self.item = item
        self.request_play_callback = request_play_callback
        self.apply_trim_callback = apply_trim_callback
        self.set_noise_profile_callback = set_noise_profile_callback
        self.apply_noise_current_callback = apply_noise_current_callback

        self.default_trim_region: tuple[int, int] | None = item.get("trim_region")
        self.default_noise_region: tuple[int, int] | None = item.get("noise_selection_region")
        self.default_trim_selection_region: tuple[int, int] | None = item.get("trim_selection_region")
        self.manual_trim_enabled = bool(item.get("allow_manual_trim"))
        self.trim_selection_enabled = bool(item.get("allow_trim_selection"))
        self.noise_profile_enabled = bool(item.get("allow_noise_profile"))
        self.is_noise_profile_source = bool(item.get("is_noise_profile_source"))

        self.display_path = Path(item["display_path"])
        self._prepared_media_path: Path | None = None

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
        self.format_label.setObjectName("MetaChip")
        self.duration_label = QLabel()
        self.duration_label.setObjectName("MetaChip")
        meta_row.addWidget(self.format_label)
        meta_row.addWidget(self.duration_label)
        meta_row.addStretch(1)

        self.path_label = QLabel()
        self.path_label.setObjectName("PathLabel")
        self.path_label.setWordWrap(True)

        if self.noise_profile_enabled:
            self.waveform_widget = DualSelectionWaveformWidget(self.audio_service)
            self.waveform_widget.set_selection_editable(True)
            self.waveform_widget.noiseSelectionChanged.connect(self._on_noise_selection_changed)
            self.waveform_widget.trimSelectionChanged.connect(self._on_trim_region_changed)
        elif self.manual_trim_enabled:
            self.waveform_widget = EditableWaveformWidget(self.audio_service)
            self.waveform_widget.set_trim_editable(True)
            self.waveform_widget.trimRegionChanged.connect(self._on_trim_region_changed)
        else:
            self.waveform_widget = WaveformWidget(self.audio_service)
        self.waveform_widget.setMinimumHeight(160)
        self.waveform_widget.setMaximumHeight(220)

        control_row = QHBoxLayout()
        control_row.setSpacing(8)
        self.play_button = QPushButton("播放")
        self.pause_button = QPushButton("暂停")
        self.replay_button = QPushButton("重听")
        self.play_button.setObjectName("SecondaryButton")
        self.pause_button.setObjectName("SecondaryButton")
        self.replay_button.setObjectName("SecondaryButton")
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
        if self.manual_trim_enabled and not self.noise_profile_enabled:
            self.trim_hint_label = QLabel("智能裁剪高亮已生成，可拖动边界微调后直接裁剪。")
            self.trim_hint_label.setObjectName("HintLabel")
            self.trim_hint_label.setWordWrap(True)

            trim_row = QHBoxLayout()
            trim_row.setSpacing(8)
            self.trim_range_label = QLabel("裁剪范围：未生成")
            self.trim_range_label.setObjectName("SummaryPill")
            self.restore_trim_button = QPushButton("恢复智能范围")
            self.restore_trim_button.setObjectName("ActionButton")
            self.apply_trim_button = QPushButton("按当前范围裁剪")
            self.apply_trim_button.setObjectName("PipelineButton")
            trim_row.addWidget(self.trim_range_label, 1)
            trim_row.addWidget(self.restore_trim_button)
            trim_row.addWidget(self.apply_trim_button)

            layout.addWidget(self.trim_hint_label)
            layout.addLayout(trim_row)

            self.restore_trim_button.clicked.connect(self._restore_trim_region)
            self.apply_trim_button.clicked.connect(self._apply_trim_region)
        elif self.noise_profile_enabled:
            mode_row = QHBoxLayout()
            mode_row.setSpacing(8)
            self.selection_mode_label = QLabel("当前框选：噪声样本（蓝色）")
            self.selection_mode_label.setObjectName("SummaryPill")
            self.noise_mode_button = QPushButton("框选噪声样本")
            self.noise_mode_button.setObjectName("ActionButton")
            self.trim_mode_button = QPushButton("框选裁剪范围")
            self.trim_mode_button.setObjectName("ActionButton")
            mode_row.addWidget(self.selection_mode_label, 1)
            mode_row.addWidget(self.noise_mode_button)
            mode_row.addWidget(self.trim_mode_button)

            self.noise_hint_label = QLabel(
                "蓝色选区用于提取噪声样本并降噪，橙色选区用于自由裁剪；进入裁剪模式后可拖动边界缩放，或拖动中间整体平移，两套选区互不影响。"
            )
            self.noise_hint_label.setObjectName("HintLabel")
            self.noise_hint_label.setWordWrap(True)

            self.noise_profile_badge = QLabel("当前噪声样本")
            self.noise_profile_badge.setObjectName("SummaryPill")
            self.noise_profile_badge.setVisible(self.is_noise_profile_source)

            noise_row = QHBoxLayout()
            noise_row.setSpacing(8)
            self.noise_range_label = QLabel("噪声样本：未选择")
            self.noise_range_label.setObjectName("SummaryPill")
            self.clear_noise_selection_button = QPushButton("清除噪声选区")
            self.clear_noise_selection_button.setObjectName("ActionButton")
            self.apply_current_noise_button = QPushButton("当前音频降噪")
            self.apply_current_noise_button.setObjectName("PipelineButton")
            self.capture_noise_button = QPushButton("提取噪声特征")
            self.capture_noise_button.setObjectName("PipelineButton")
            noise_row.addWidget(self.noise_range_label, 1)
            noise_row.addWidget(self.clear_noise_selection_button)
            noise_row.addWidget(self.apply_current_noise_button)
            noise_row.addWidget(self.capture_noise_button)

            trim_row = QHBoxLayout()
            trim_row.setSpacing(8)
            self.trim_range_label = QLabel("裁剪范围：未选择")
            self.trim_range_label.setObjectName("SummaryPill")
            self.clear_trim_selection_button = QPushButton("清除裁剪选区")
            self.clear_trim_selection_button.setObjectName("ActionButton")
            self.apply_trim_button = QPushButton("当前音频裁剪")
            self.apply_trim_button.setObjectName("PipelineButton")
            trim_row.addWidget(self.trim_range_label, 1)
            trim_row.addWidget(self.clear_trim_selection_button)
            trim_row.addWidget(self.apply_trim_button)

            layout.addLayout(mode_row)
            layout.addWidget(self.noise_hint_label)
            layout.addWidget(self.noise_profile_badge)
            layout.addLayout(noise_row)
            layout.addLayout(trim_row)

            self.noise_mode_button.clicked.connect(self._set_noise_selection_mode)
            self.trim_mode_button.clicked.connect(self._set_trim_selection_mode)
            self.clear_noise_selection_button.clicked.connect(self._clear_noise_selection)
            self.apply_current_noise_button.clicked.connect(self._apply_noise_to_current)
            self.capture_noise_button.clicked.connect(self._capture_noise_profile)
            self.clear_trim_selection_button.clicked.connect(self._clear_trim_selection)
            self.apply_trim_button.clicked.connect(self._apply_trim_region)

        self.play_button.clicked.connect(self.play)
        self.pause_button.clicked.connect(self.pause)
        self.replay_button.clicked.connect(self.replay)
        self.position_slider.sliderMoved.connect(self.player.setPosition)

    def _load_item(self) -> None:
        self.format_label.setText(f"格式：{self.item['format_text']}")
        self.duration_label.setText(f"时长：{self.audio_service.format_duration(self.item['duration_seconds'])}")
        self.path_label.setText(f"文件：{self.item['display_path']}")

        if isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            self.waveform_widget.load_file(
                self.display_path,
                self.item["duration_seconds"],
                self.default_trim_selection_region,
                self.default_noise_region,
            )
            self._sync_noise_range_label()
            self._sync_trim_range_label()
            self._sync_selection_mode_label()
        else:
            self.waveform_widget.load_file(
                self.display_path,
                self.item["duration_seconds"],
                self.item.get("trim_region"),
            )
            if isinstance(self.waveform_widget, EditableWaveformWidget):
                self.waveform_widget.set_trim_region(self.default_trim_region)
                self._sync_trim_range_label()

        self._update_position_label(0, int(self.item["duration_seconds"] * 1000))
        self._on_playback_state_changed(self.player.playbackState())

    def play(self) -> None:
        if not self._ensure_player_source():
            return
        self.request_play_callback(self)
        self.player.play()

    def pause(self) -> None:
        self.player.pause()

    def replay(self) -> None:
        if not self._ensure_player_source():
            return
        self.request_play_callback(self)
        self.player.setPosition(0)
        self.player.play()

    def stop(self) -> None:
        self.player.stop()
        self.waveform_widget.set_progress(0)
        self.position_slider.setValue(0)
        self._update_position_label(0, max(0, self.player.duration()))
        self._on_playback_state_changed(self.player.playbackState())
    def _restore_trim_region(self) -> None:
        if not isinstance(self.waveform_widget, EditableWaveformWidget):
            return
        self.waveform_widget.set_trim_region(self.default_trim_region)
        self._sync_trim_range_label()

    def _apply_trim_region(self) -> None:
        if self.apply_trim_callback is None:
            return
        trim_region = self.manual_trim_region()
        if trim_region is None:
            QMessageBox.information(self, "提示", "请先框选一段裁剪范围。")
            return
        self.apply_trim_callback(self.item["task_id"], trim_region[0], trim_region[1])

    def _clear_noise_selection(self) -> None:
        if isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            self.waveform_widget.clear_noise_selection()
        self._sync_noise_range_label()

    def _clear_trim_selection(self) -> None:
        if isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            self.waveform_widget.clear_trim_selection()
        self._sync_trim_range_label()

    def _capture_noise_profile(self) -> None:
        if self.set_noise_profile_callback is None:
            return
        selection = self.noise_selection_region()
        if selection is None:
            QMessageBox.information(self, "提示", "请先框选一段纯噪声区域。")
            return
        self.set_noise_profile_callback(self.item["task_id"], selection[0], selection[1])

    def _apply_noise_to_current(self) -> None:
        if self.apply_noise_current_callback is None:
            return
        selection = self.noise_selection_region()
        if selection is None:
            QMessageBox.information(self, "提示", "请先框选一段纯噪声区域。")
            return
        self.apply_noise_current_callback(self.item["task_id"], selection[0], selection[1])

    def _on_trim_region_changed(self, start_ms: int, end_ms: int) -> None:
        self._sync_trim_range_label(start_ms, end_ms)

    def _on_noise_selection_changed(self, start_ms: int, end_ms: int) -> None:
        self._sync_noise_range_label(start_ms, end_ms)

    def _set_noise_selection_mode(self) -> None:
        if not isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            return
        self.waveform_widget.set_active_selection_kind("noise")
        self._sync_selection_mode_label()

    def _set_trim_selection_mode(self) -> None:
        if not isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            return
        self.waveform_widget.set_active_selection_kind("trim")
        self._sync_selection_mode_label()

    def _sync_selection_mode_label(self) -> None:
        if not hasattr(self, "selection_mode_label"):
            return
        if not isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            return
        if self.waveform_widget.active_selection_kind() == "trim":
            self.selection_mode_label.setText("当前框选：裁剪范围（橙色）")
            return
        self.selection_mode_label.setText("当前框选：噪声样本（蓝色）")

    def _sync_trim_range_label(self, start_ms: int | None = None, end_ms: int | None = None) -> None:
        if not hasattr(self, "trim_range_label"):
            return
        if start_ms is None or end_ms is None:
            trim_region = self.manual_trim_region()
            if trim_region is None:
                self.trim_range_label.setText("裁剪范围：未选择" if self.noise_profile_enabled else "裁剪范围：未生成")
                return
            start_ms, end_ms = trim_region
        self.trim_range_label.setText(f"裁剪范围：{start_ms} ms - {end_ms} ms")

    def _sync_noise_range_label(self, start_ms: int | None = None, end_ms: int | None = None) -> None:
        if not hasattr(self, "noise_range_label"):
            return
        if start_ms is None or end_ms is None:
            selection = self.noise_selection_region()
            if selection is None:
                self.noise_range_label.setText("噪声样本：未选择")
                return
            start_ms, end_ms = selection
        self.noise_range_label.setText(f"噪声样本：{start_ms} ms - {end_ms} ms")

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
        has_file = self.display_path.exists()
        has_media = self.player.source().isValid()
        self.play_button.setEnabled(has_file and not is_playing)
        self.pause_button.setEnabled(has_media and is_playing)
        self.replay_button.setEnabled(has_file)

    def _update_position_label(self, position_ms: int, duration_ms: int) -> None:
        left = self.audio_service.format_duration(position_ms / 1000)
        right = self.audio_service.format_duration(duration_ms / 1000)
        self.position_label.setText(f"{left} / {right}")

    def _ensure_player_source(self) -> bool:
        if not self.display_path.exists():
            QMessageBox.warning(self, "播放失败", f"{self.item['task_name']} 的音频文件不存在。")
            return False
        try:
            media_path = (
                self.display_path
                if self.display_path.suffix.lower() == ".wav"
                else self.audio_service.ensure_preview_wav(self.display_path)
            )
        except Exception as exc:
            QMessageBox.warning(self, "播放准备失败", f"{self.item['task_name']} 无法准备播放音频：{exc}")
            return False

        if self._prepared_media_path != media_path or not self.player.source().isValid():
            self.player.setSource(QUrl.fromLocalFile(str(media_path)))
            self._prepared_media_path = media_path
        return True

    def manual_trim_region(self) -> tuple[int, int] | None:
        if isinstance(self.waveform_widget, EditableWaveformWidget):
            return self.waveform_widget.current_trim_region()
        if isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            return self.waveform_widget.current_trim_selection_region()
        return None

    def noise_selection_region(self) -> tuple[int, int] | None:
        if isinstance(self.waveform_widget, DualSelectionWaveformWidget):
            return self.waveform_widget.current_noise_selection_region()
        return None


class WaveformOverviewDialog(QDialog):
    def __init__(
        self,
        audio_service: AudioService,
        apply_trim_callback: Optional[Callable[[str, int, int], None]] = None,
        apply_trim_batch_callback: Optional[Callable[[list[tuple[str, int, int]]], None]] = None,
        set_noise_profile_callback: Optional[Callable[[str, int, int], None]] = None,
        apply_noise_current_callback: Optional[Callable[[str, int, int], None]] = None,
        apply_noise_batch_callback: Optional[Callable[[list[str]], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.audio_service = audio_service
        self.apply_trim_callback = apply_trim_callback
        self.apply_trim_batch_callback = apply_trim_batch_callback
        self.set_noise_profile_callback = set_noise_profile_callback
        self.apply_noise_current_callback = apply_noise_current_callback
        self.apply_noise_batch_callback = apply_noise_batch_callback
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.item_widgets: list[WaveformItemCard] = []
        self._build_ui()
        self._apply_styles()

    def _build_ui(self) -> None:
        self.setModal(False)
        self.resize(1260, 860)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        header_card = QFrame()
        header_card.setObjectName("HeroCard")
        header_layout = QVBoxLayout(header_card)
        header_layout.setContentsMargins(20, 18, 20, 18)
        header_layout.setSpacing(10)
        self.badge_label = QLabel("波形总览")
        self.badge_label.setObjectName("DialogTitle")

        self.note_label = QLabel("当前窗口会滚动展示当前列表中的全部音频波形。")
        self.note_label.setObjectName("DialogSubtitle")
        self.note_label.setWordWrap(True)

        self.summary_label = QLabel("共 0 条波形")
        self.summary_label.setObjectName("SummaryPill")

        self.manual_trim_summary_label = QLabel("")
        self.manual_trim_summary_label.setObjectName("SummaryPill")
        self.manual_trim_summary_label.setVisible(False)
        self.batch_apply_trim_button = QPushButton("按当前全部裁剪范围批量裁剪")
        self.batch_apply_trim_button.setObjectName("PipelineButton")
        self.batch_apply_trim_button.setEnabled(False)
        self.batch_apply_trim_button.setVisible(False)
        self.batch_apply_trim_button.clicked.connect(self._apply_all_trim_regions)
        batch_row = QHBoxLayout()
        batch_row.setSpacing(10)
        batch_row.addWidget(self.manual_trim_summary_label, 1)
        batch_row.addWidget(self.batch_apply_trim_button)

        self.noise_profile_summary_label = QLabel("")
        self.noise_profile_summary_label.setObjectName("SummaryPill")
        self.noise_profile_summary_label.setVisible(False)
        self.batch_apply_noise_button = QPushButton("对全部转换后音频降噪")
        self.batch_apply_noise_button.setObjectName("PipelineButton")
        self.batch_apply_noise_button.setEnabled(False)
        self.batch_apply_noise_button.setVisible(False)
        self.batch_apply_noise_button.clicked.connect(self._apply_noise_reduction_all)
        noise_row = QHBoxLayout()
        noise_row.setSpacing(10)
        noise_row.addWidget(self.noise_profile_summary_label, 1)
        noise_row.addWidget(self.batch_apply_noise_button)

        self.skipped_label = QLabel("")
        self.skipped_label.setWordWrap(True)
        self.skipped_label.setObjectName("WarningText")

        header_layout.addWidget(self.badge_label)
        header_layout.addWidget(self.note_label)
        header_layout.addWidget(self.summary_label)
        header_layout.addLayout(batch_row)
        header_layout.addLayout(noise_row)
        header_layout.addWidget(self.skipped_label)

        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("OverviewScrollArea")
        self.scroll_area.setWidgetResizable(True)

        self.scroll_container = QWidget()
        self.scroll_container.setObjectName("ScrollContainer")
        self.scroll_layout = QVBoxLayout(self.scroll_container)
        self.scroll_layout.setContentsMargins(12, 12, 12, 12)
        self.scroll_layout.setSpacing(14)
        self.scroll_area.setWidget(self.scroll_container)

        root.addWidget(header_card)
        root.addWidget(self.scroll_area, 1)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background: #efe9df;
                color: #24313a;
                font-family: 'Microsoft YaHei UI';
                font-size: 13px;
            }
            #HeroCard {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #173c49, stop:1 #245565);
                border: 1px solid #173742;
                border-radius: 18px;
            }
            #DialogTitle {
                background: transparent;
                color: #f7f4ef;
                font-size: 26px;
                font-weight: 700;
            }
            #DialogSubtitle {
                background: transparent;
                color: #dce8ec;
                line-height: 1.4;
            }
            #SummaryPill {
                background: #e8f0ee;
                color: #1d675e;
                border: 1px solid #c7dbd5;
                border-radius: 13px;
                padding: 6px 12px;
                font-weight: 700;
            }
            #WarningText {
                background: rgba(255, 248, 240, 0.18);
                color: #f5d2b5;
                border: 1px solid rgba(255, 248, 240, 0.24);
                border-radius: 10px;
                padding: 8px 10px;
            }
            #OverviewScrollArea {
                border: 1px solid #d5c8b8;
                border-radius: 14px;
                background: #fbf8f3;
            }
            #ScrollContainer {
                background: #fbf8f3;
            }
            QGroupBox#WaveformItemCard {
                border: 1px solid #d5c8b8;
                border-radius: 14px;
                margin-top: 14px;
                padding-top: 14px;
                background: #fbf8f3;
                font-weight: 700;
            }
            QGroupBox#WaveformItemCard::title {
                subcontrol-origin: margin;
                left: 14px;
                padding: 0 8px;
                color: #1f6f64;
            }
            #MetaChip {
                background: #edf3f2;
                color: #2b5660;
                border: 1px solid #d0dcd9;
                border-radius: 12px;
                padding: 4px 10px;
                font-weight: 600;
            }
            #PathLabel {
                background: #f4eee5;
                border: 1px solid #dccfbe;
                border-radius: 10px;
                padding: 8px 10px;
            }
            #HintLabel {
                color: #67757d;
                background: transparent;
            }
            QPushButton {
                background: #20695f;
                color: white;
                border: none;
                border-radius: 10px;
                padding: 10px 14px;
                min-height: 36px;
                min-width: 86px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: #1a5a52;
            }
            QPushButton:pressed {
                background: #154a44;
            }
            QPushButton:disabled {
                background: #9ba8a1;
                color: #eef3f1;
            }
            QPushButton#ActionButton {
                background: #1f7669;
                border: 1px solid #176356;
            }
            QPushButton#SecondaryButton {
                background: #1f7669;
                border: 1px solid #176356;
            }
            QPushButton#PipelineButton {
                background: #1f7669;
                border: 1px solid #176356;
            }
            QSlider::groove:horizontal {
                height: 6px;
                background: #d7d1c8;
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                width: 14px;
                margin: -5px 0;
                border-radius: 7px;
                background: #1f6f64;
            }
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
        noise_profile_info: Optional[dict] = None,
    ) -> None:
        self.stop_all()
        self.setWindowTitle(window_title)
        self.badge_label.setText(badge_text)
        self.note_label.setText(note_text)
        self.summary_label.setText(f"共 {len(items)} 条波形")
        scroll_bar = self.scroll_area.verticalScrollBar()
        previous_scroll_value = scroll_bar.value()
        self.setUpdatesEnabled(False)

        if skipped:
            preview = "；".join(skipped[:4])
            if len(skipped) > 4:
                preview += f"；其余 {len(skipped) - 4} 条已省略"
            self.skipped_label.setText(f"以下任务未纳入总览：{preview}")
        else:
            self.skipped_label.setText("")

        self._clear_items()
        manual_trim_count = 0
        noise_profile_count = 0
        for item in items:
            trim_enabled = bool(item.get("allow_manual_trim") or item.get("allow_trim_selection"))
            card = WaveformItemCard(
                self.audio_service,
                item,
                self._request_play,
                self.apply_trim_callback if trim_enabled else None,
                self.set_noise_profile_callback if item.get("allow_noise_profile") else None,
                self.apply_noise_current_callback if item.get("allow_noise_profile") else None,
            )
            self.item_widgets.append(card)
            self.scroll_layout.addWidget(card)
            if trim_enabled:
                manual_trim_count += 1
            if item.get("allow_noise_profile"):
                noise_profile_count += 1
        self.scroll_layout.addStretch(1)
        self._update_batch_trim_controls(manual_trim_count)
        self._update_noise_controls(noise_profile_count, noise_profile_info)
        self.setUpdatesEnabled(True)
        scroll_bar.setValue(min(previous_scroll_value, scroll_bar.maximum()))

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

    def _update_batch_trim_controls(self, manual_trim_count: int) -> None:
        if manual_trim_count <= 0:
            self.manual_trim_summary_label.setText("")
            self.batch_apply_trim_button.setEnabled(False)
            self.manual_trim_summary_label.setVisible(False)
            self.batch_apply_trim_button.setVisible(False)
            return
        self.manual_trim_summary_label.setVisible(True)
        self.batch_apply_trim_button.setVisible(True)
        self.manual_trim_summary_label.setText(
            f"当前可手动调整 {manual_trim_count} 条音频的裁剪选区，全部调整后可一次性批量裁剪。"
        )
        self.batch_apply_trim_button.setEnabled(self.apply_trim_batch_callback is not None)

    def _update_noise_controls(self, noise_profile_count: int, noise_profile_info: Optional[dict]) -> None:
        if noise_profile_count <= 0:
            self.noise_profile_summary_label.setText("")
            self.batch_apply_noise_button.setEnabled(False)
            self.noise_profile_summary_label.setVisible(False)
            self.batch_apply_noise_button.setVisible(False)
            return
        self.noise_profile_summary_label.setVisible(True)
        self.batch_apply_noise_button.setVisible(True)
        if noise_profile_info is None:
            self.noise_profile_summary_label.setText("未提取噪声特征，请先框选一段纯噪声区域。")
            self.batch_apply_noise_button.setEnabled(False)
            return
        self.noise_profile_summary_label.setText(
            f"当前噪声样本：{noise_profile_info['task_name']} "
            f"({noise_profile_info['start_ms']} ms - {noise_profile_info['end_ms']} ms)"
        )
        self.batch_apply_noise_button.setEnabled(self.apply_noise_batch_callback is not None)

    def _collect_manual_trim_payload(self) -> list[tuple[str, int, int]]:
        payload: list[tuple[str, int, int]] = []
        for card in self.item_widgets:
            trim_region = card.manual_trim_region()
            if trim_region is None:
                continue
            payload.append((card.item["task_id"], trim_region[0], trim_region[1]))
        return payload

    def _apply_all_trim_regions(self) -> None:
        if self.apply_trim_batch_callback is None:
            return
        payload = self._collect_manual_trim_payload()
        if not payload:
            QMessageBox.information(self, "提示", "当前没有可批量应用的裁剪选区。")
            return
        self.apply_trim_batch_callback(payload)

    def _apply_noise_reduction_all(self) -> None:
        if self.apply_noise_batch_callback is None:
            return
        task_ids = [card.item["task_id"] for card in self.item_widgets if card.noise_profile_enabled]
        if not task_ids:
            QMessageBox.information(self, "提示", "当前没有可用于批量降噪的转换后音频。")
            return
        self.apply_noise_batch_callback(task_ids)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop_all()
        super().closeEvent(event)
