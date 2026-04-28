from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSignalBlocker, Qt, QThread, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.domain.models import AppConfig, AudioTask, NoiseProfile, TaskStatus
from src.services.audio_service import AudioService
from src.services.enhancement_service import EnhancementService
from src.services.export_service import ExportService
from src.ui.waveform_overview_dialog_v3 import WaveformOverviewDialog
from src.ui.workers import NoiseReductionWorker, ProcessWorker, ScanWorker


class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig, logger) -> None:
        super().__init__()
        self.config = config
        self.logger = logger
        self.audio_service = AudioService(config)
        self.enhancement_service = EnhancementService(config, self.audio_service)
        self.export_service = ExportService()

        self.tasks: dict[str, AudioTask] = {}
        self.task_order: list[str] = []
        self.task_row_map: dict[str, int] = {}
        self.scan_worker: Optional[ScanWorker] = None
        self.process_worker: Optional[ProcessWorker] = None
        self.noise_reduction_worker: Optional[NoiseReductionWorker] = None
        self.current_task_id = ""
        self.noise_profile: Optional[NoiseProfile] = None
        self.waveform_windows: dict[str, WaveformOverviewDialog] = {}
        self._defer_waveform_refresh = False
        self._waveform_refresh_pending = False

        self._build_ui()
        self._apply_styles()
        self._connect_actions()
        self._on_enhancement_option_changed()
        self._on_trim_margin_changed()
        self._log_startup_state()

    def _build_ui(self) -> None:
        self.setWindowTitle("音频处理")
        self.setMinimumSize(1280, 860)
        self.resize(1560, 980)
        self.setAcceptDrops(True)

        central = QWidget(self)
        self.setCentralWidget(central)
        shell = QVBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        shell.addWidget(scroll_area)

        content = QWidget()
        scroll_area.setWidget(content)
        root = QVBoxLayout(content)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(14)

        root.addWidget(self._build_header_banner())
        root.addWidget(self._build_control_panel())

        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_splitter.setChildrenCollapsible(False)
        main_splitter.addWidget(self._build_task_panel())
        main_splitter.addWidget(self._build_right_panel())
        main_splitter.setStretchFactor(0, 5)
        main_splitter.setStretchFactor(1, 7)
        main_splitter.setSizes([560, 980])
        root.addWidget(main_splitter, 1)

        root.addWidget(self._build_status_panel())
        root.addWidget(self._build_log_panel())

        action = QAction("打开输出目录", self)
        action.triggered.connect(self.open_output_dir)
        self.addAction(action)

    def _build_header_banner(self) -> QWidget:
        banner = QFrame()
        banner.setObjectName("HeroCard")
        layout = QVBoxLayout(banner)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(10)

        title = QLabel("音频处理")
        title.setObjectName("TitleLabel")
        subtitle = QLabel(
            ""
        )
        subtitle.setObjectName("SubtitleLabel")
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        for text in (
            "批量导入与拖拽",
            "8000Hz / 单声道 / pcm_s16le",
            "波形总览与导出",
        ):
            badge = QLabel(text)
            badge.setObjectName("HeroBadge")
            badge_row.addWidget(badge)
        badge_row.addStretch(1)
        layout.addLayout(badge_row)
        return banner

    def _create_card(self, title: str, description: str = "") -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("PanelCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        title_label = QLabel(title)
        title_label.setObjectName("SectionTitle")
        layout.addWidget(title_label)

        if description:
            description_label = QLabel(description)
            description_label.setObjectName("SectionDescription")
            description_label.setWordWrap(True)
            layout.addWidget(description_label)

        return card, layout

    def _create_stat_card(self, title: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName("StatCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        title_label = QLabel(title)
        title_label.setObjectName("StatTitle")
        value_label = QLabel("0")
        value_label.setObjectName("StatValue")
        layout.addWidget(title_label)
        layout.addWidget(value_label)
        return card, value_label

    def _build_control_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        import_card, import_layout = self._create_card(
            "文件导入",
            "导入音频文件或文件夹，支持拖拽到窗口内直接扫描。",
        )
        import_grid = QGridLayout()
        import_grid.setHorizontalSpacing(12)
        import_grid.setVerticalSpacing(12)

        self.import_files_button = QPushButton("导入文件")
        self.import_folders_button = QPushButton("导入文件夹")
        self.open_output_button = QPushButton("打开输出目录")
        self.remove_selected_button = QPushButton("移除选中")
        self.clear_all_button = QPushButton("清空列表")

        for button in (
            self.import_files_button,
            self.import_folders_button,
            self.open_output_button,
            self.remove_selected_button,
            self.clear_all_button,
        ):
            button.setObjectName("ActionButton")
            button.setMinimumHeight(46)

        import_grid.addWidget(self.import_files_button, 0, 0)
        import_grid.addWidget(self.import_folders_button, 0, 1)
        import_grid.addWidget(self.open_output_button, 0, 2)
        import_grid.addWidget(self.remove_selected_button, 1, 0)
        import_grid.addWidget(self.clear_all_button, 1, 1)
        import_grid.setColumnStretch(0, 1)
        import_grid.setColumnStretch(1, 1)
        import_grid.setColumnStretch(2, 1)
        import_layout.addLayout(import_grid)

        config_card, config_layout = self._create_card(
            "输出与增强",
            "设置输出目录，并按需启用降噪增强链路。",
        )

        output_grid = QGridLayout()
        output_grid.setHorizontalSpacing(10)
        output_grid.setVerticalSpacing(10)
        self.output_dir_edit = QLineEdit(str(self.config.output_dir))
        self.output_dir_edit.setReadOnly(True)
        self.select_output_button = QPushButton("设置输出目录")
        self.select_output_button.setObjectName("SecondaryButton")
        self.select_output_button.setMinimumHeight(42)
        output_grid.addWidget(QLabel("输出目录"), 0, 0)
        output_grid.addWidget(self.output_dir_edit, 0, 1)
        output_grid.addWidget(self.select_output_button, 0, 2)
        output_grid.setColumnStretch(1, 1)
        config_layout.addLayout(output_grid)

        enhancement_bar = QFrame()
        enhancement_bar.setObjectName("SubPanel")
        enhancement_layout = QGridLayout(enhancement_bar)
        enhancement_layout.setContentsMargins(14, 12, 14, 12)
        enhancement_layout.setHorizontalSpacing(12)
        enhancement_layout.setVerticalSpacing(10)

        self.enhancement_toggle = QCheckBox("启用音频增强链路（可改善转换后闷声）")
        self.enhancement_engine_combo = QComboBox()
        self.enhancement_engine_combo.setMinimumHeight(40)
        self.enhancement_engine_combo.addItem("轻量降噪（兼容）", "rnnoise")
        self.enhancement_engine_combo.addItem("DeepFilterNet（质量优先）", "deepfilternet")
        self.enhancement_status_label = QLabel("增强已关闭")
        self.enhancement_status_label.setObjectName("HintLabel")
        self.enhancement_engine_combo.setEnabled(False)

        enhancement_layout.addWidget(self.enhancement_toggle, 0, 0)
        enhancement_layout.addWidget(QLabel("增强引擎"), 0, 1)
        enhancement_layout.addWidget(self.enhancement_engine_combo, 0, 2)
        enhancement_layout.addWidget(self.enhancement_status_label, 0, 3)
        enhancement_layout.setColumnStretch(0, 4)
        enhancement_layout.setColumnStretch(2, 2)
        enhancement_layout.setColumnStretch(3, 3)
        config_layout.addWidget(enhancement_bar)

        trim_margin_bar = QFrame()
        trim_margin_bar.setObjectName("SubPanel")
        trim_margin_layout = QGridLayout(trim_margin_bar)
        trim_margin_layout.setContentsMargins(14, 12, 14, 12)
        trim_margin_layout.setHorizontalSpacing(12)
        trim_margin_layout.setVerticalSpacing(10)

        self.trim_lead_margin_spin = QSpinBox()
        self.trim_lead_margin_spin.setRange(0, 3000)
        self.trim_lead_margin_spin.setSingleStep(10)
        self.trim_lead_margin_spin.setSuffix(" ms")
        self.trim_lead_margin_spin.setValue(self.config.trim_lead_ms)
        self.trim_lead_margin_spin.setMinimumHeight(40)

        self.trim_tail_margin_spin = QSpinBox()
        self.trim_tail_margin_spin.setRange(0, 3000)
        self.trim_tail_margin_spin.setSingleStep(10)
        self.trim_tail_margin_spin.setSuffix(" ms")
        self.trim_tail_margin_spin.setValue(self.config.trim_tail_ms)
        self.trim_tail_margin_spin.setMinimumHeight(40)

        self.trim_margin_hint_label = QLabel(
            "智能裁剪会在识别到的人声区域前后额外保留这段余量，默认前后均为 50 ms。"
        )
        self.trim_margin_hint_label.setObjectName("HintLabel")
        self.trim_margin_hint_label.setWordWrap(True)

        trim_margin_layout.addWidget(QLabel("段前余量"), 0, 0)
        trim_margin_layout.addWidget(self.trim_lead_margin_spin, 0, 1)
        trim_margin_layout.addWidget(QLabel("段后余量"), 0, 2)
        trim_margin_layout.addWidget(self.trim_tail_margin_spin, 0, 3)
        trim_margin_layout.setColumnStretch(1, 1)
        trim_margin_layout.setColumnStretch(3, 1)
        config_layout.addWidget(trim_margin_bar)
        config_layout.addWidget(self.trim_margin_hint_label)

        top_row.addWidget(import_card, 4)
        top_row.addWidget(config_card, 6)
        layout.addLayout(top_row)

        pipeline_card, pipeline_layout = self._create_card(
            "处理流程",
            "轻量版仅保留标准 WAV 转换、智能裁剪、手动微调和结果导出。",
        )

        flow_grid = QGridLayout()
        flow_grid.setHorizontalSpacing(12)
        flow_grid.setVerticalSpacing(12)

        self.convert_button = QPushButton("仅转换（标准WAV）")
        self.trim_only_button = QPushButton("仅裁剪（当前结果源）")
        self.trim_button = QPushButton("转换+裁剪")
        self.retry_button = QPushButton("重试失败项")
        self.export_button = QPushButton("导出结果")

        for button in (
            self.convert_button,
            self.trim_only_button,
            self.trim_button,
            self.retry_button,
            self.export_button,
        ):
            button.setObjectName("PipelineButton")
            button.setMinimumHeight(50)

        flow_grid.addWidget(self.convert_button, 0, 0)
        flow_grid.addWidget(self.trim_only_button, 0, 1)
        flow_grid.addWidget(self.trim_button, 1, 0)
        flow_grid.addWidget(self.retry_button, 1, 1)
        flow_grid.addWidget(self.export_button, 2, 0, 1, 2)
        flow_grid.setColumnStretch(0, 1)
        flow_grid.setColumnStretch(1, 1)
        pipeline_layout.addLayout(flow_grid)

        self.pipeline_hint_label = QLabel(
            "流程说明：仅转换只输出标准 WAV；仅裁剪（当前结果源）只会对现有的转换后或降噪后音频执行智能裁剪；"
            "转换+裁剪 会先转换为标准 WAV 再执行智能裁剪；如果你在原始波形总览里手动调整了范围，"
            "也可以在总览窗口里批量重新裁剪。"
        )
        self.pipeline_hint_label.setObjectName("HintLabel")
        self.pipeline_hint_label.setWordWrap(True)
        pipeline_layout.addWidget(self.pipeline_hint_label)

        layout.addWidget(pipeline_card)
        return panel

    def _build_task_panel(self) -> QWidget:
        card, layout = self._create_card(
            "任务列表",
            "支持多选处理；若未选中任何任务，则默认处理当前列表中的全部音频。",
        )

        summary_box = QFrame()
        summary_box.setObjectName("SubPanel")
        summary_layout = QHBoxLayout(summary_box)
        summary_layout.setContentsMargins(14, 10, 14, 10)
        summary_layout.setSpacing(10)
        self.summary_label = QLabel("暂无任务")
        self.summary_label.setObjectName("SummaryPill")
        summary_layout.addWidget(self.summary_label)
        summary_layout.addStretch(1)
        summary_layout.addWidget(QLabel("提示：多选后可批量执行转换或裁剪"))
        layout.addWidget(summary_box)

        self.task_table = QTableWidget(0, 7)
        self.task_table.setObjectName("DataTable")
        self.task_table.setHorizontalHeaderLabels(
            ["文件名", "格式", "时长", "采样率", "声道", "状态", "错误"]
        )
        self.task_table.setAlternatingRowColors(True)
        self.task_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.task_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.task_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.task_table.verticalHeader().setVisible(False)
        self.task_table.verticalHeader().setDefaultSectionSize(32)
        header = self.task_table.horizontalHeader()
        for column in range(7):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.resizeSection(6, 220)
        self.task_table.setMinimumHeight(360)
        layout.addWidget(self.task_table, 1)
        return card

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self._build_preview_group(), 1)
        return panel

    def _build_preview_group(self) -> QWidget:
        card, layout = self._create_card(
            "波形查看",
            "在独立窗口中查看当前列表的原始、转换后、裁剪后波形。",
        )

        summary_bar = QFrame()
        summary_bar.setObjectName("SubPanel")
        summary_layout = QVBoxLayout(summary_bar)
        summary_layout.setContentsMargins(14, 12, 14, 12)
        summary_layout.setSpacing(8)

        self.preview_summary_label = QLabel("当前列表：暂无任务")
        self.preview_summary_label.setObjectName("SummaryPill")
        self.preview_selected_label = QLabel("当前选中：无")
        self.preview_selected_label.setObjectName("HintLabel")
        self.preview_status_label = QLabel(
            "原始格式总览支持手动调整裁剪范围；转换后总览支持框选噪声样本并批量执行降噪。"
        )
        self.preview_status_label.setObjectName("HintLabel")
        self.preview_status_label.setWordWrap(True)
        summary_layout.addWidget(self.preview_summary_label)
        summary_layout.addWidget(self.preview_selected_label)
        summary_layout.addWidget(self.preview_status_label)
        layout.addWidget(summary_bar)

        stats_grid = QGridLayout()
        stats_grid.setHorizontalSpacing(12)
        stats_grid.setVerticalSpacing(12)
        source_card, self.preview_source_count_value = self._create_stat_card("原始格式")
        converted_card, self.preview_converted_count_value = self._create_stat_card("转换后")
        trimmed_card, self.preview_trimmed_count_value = self._create_stat_card("裁剪后")
        stats_grid.addWidget(source_card, 0, 0)
        stats_grid.addWidget(converted_card, 0, 1)
        stats_grid.addWidget(trimmed_card, 0, 2)
        layout.addLayout(stats_grid)

        button_grid = QGridLayout()
        button_grid.setHorizontalSpacing(12)
        button_grid.setVerticalSpacing(12)
        self.open_source_waveform_button = QPushButton("打开原始格式总览")
        self.open_converted_waveform_button = QPushButton("打开转换后总览")
        self.open_trimmed_waveform_button = QPushButton("打开裁剪后总览")
        for button in (
            self.open_source_waveform_button,
            self.open_converted_waveform_button,
            self.open_trimmed_waveform_button,
        ):
            button.setObjectName("PipelineButton")
            button.setMinimumHeight(46)
            button.setEnabled(False)
        button_grid.addWidget(self.open_source_waveform_button, 0, 0)
        button_grid.addWidget(self.open_converted_waveform_button, 0, 1)
        button_grid.addWidget(self.open_trimmed_waveform_button, 0, 2)
        layout.addLayout(button_grid)
        return card

    def _build_detail_group(self) -> QWidget:
        card, layout = self._create_card(
            "任务详情",
            "查看当前音频的文件路径，并按毫秒微调智能裁剪区间。",
        )

        form_card = QFrame()
        form_card.setObjectName("SubPanel")
        form_layout = QGridLayout(form_card)
        form_layout.setContentsMargins(14, 12, 14, 12)
        form_layout.setHorizontalSpacing(10)
        form_layout.setVerticalSpacing(10)

        self.source_path_edit = QLineEdit()
        self.source_path_edit.setReadOnly(True)
        self.converted_path_edit = QLineEdit()
        self.converted_path_edit.setReadOnly(True)
        self.trimmed_path_edit = QLineEdit()
        self.trimmed_path_edit.setReadOnly(True)

        self.trim_start_spin = QSpinBox()
        self.trim_start_spin.setRange(0, 24 * 60 * 60 * 1000)
        self.trim_start_spin.setSuffix(" ms")
        self.trim_end_spin = QSpinBox()
        self.trim_end_spin.setRange(0, 24 * 60 * 60 * 1000)
        self.trim_end_spin.setSuffix(" ms")

        self.apply_manual_trim_button = QPushButton("按当前范围重新裁剪")
        self.apply_manual_trim_button.setObjectName("PipelineButton")
        self.apply_manual_trim_button.setMinimumHeight(46)

        self.detail_hint_label = QLabel(
            "建议先执行一次“转换+裁剪”生成智能范围，再在原始格式总览里拖动高亮区域，或在这里继续微调起止时间。"
        )
        self.detail_hint_label.setObjectName("HintLabel")
        self.detail_hint_label.setWordWrap(True)

        form_layout.addWidget(QLabel("原始路径"), 0, 0)
        form_layout.addWidget(self.source_path_edit, 0, 1, 1, 3)
        form_layout.addWidget(QLabel("转换后"), 1, 0)
        form_layout.addWidget(self.converted_path_edit, 1, 1, 1, 3)
        form_layout.addWidget(QLabel("裁剪后"), 2, 0)
        form_layout.addWidget(self.trimmed_path_edit, 2, 1, 1, 3)
        form_layout.addWidget(QLabel("起点"), 3, 0)
        form_layout.addWidget(self.trim_start_spin, 3, 1)
        form_layout.addWidget(QLabel("终点"), 3, 2)
        form_layout.addWidget(self.trim_end_spin, 3, 3)
        form_layout.addWidget(self.apply_manual_trim_button, 4, 2, 1, 2)
        form_layout.setColumnStretch(1, 1)
        form_layout.setColumnStretch(3, 1)

        layout.addWidget(form_card)
        layout.addWidget(self.detail_hint_label)
        return card

    def _build_status_panel(self) -> QWidget:
        card, layout = self._create_card(
            "处理状态",
            "实时展示扫描、转换、裁剪和导出的执行进度。",
        )
        row = QHBoxLayout()
        row.setSpacing(12)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.status_label = QLabel("准备就绪")
        self.status_label.setObjectName("StatusLabel")
        row.addWidget(self.progress_bar, 1)
        row.addWidget(self.status_label)
        layout.addLayout(row)
        return card

    def _build_log_panel(self) -> QWidget:
        card, layout = self._create_card(
            "运行日志",
            "记录导入、转换、裁剪、增强和导出等关键过程，便于排查问题。",
        )
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMinimumHeight(180)
        self.log_edit.setMaximumBlockCount(2000)
        layout.addWidget(self.log_edit)
        return card

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background: #efe9df;
                color: #24313a;
                font-family: "Microsoft YaHei UI";
                font-size: 13px;
            }
            QMainWindow {
                background: #efe9df;
            }
            #HeroCard {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #173c49, stop:1 #245565);
                border: 1px solid #173742;
                border-radius: 20px;
            }
            #TitleLabel {
                color: #f7f4ef;
                font-size: 24px;
                font-weight: 700;
                background: transparent;
            }
            #SubtitleLabel {
                color: #dce8ec;
                background: transparent;
            }
            #HeroBadge {
                background: rgba(255, 255, 255, 0.12);
                color: #f4f8fa;
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 14px;
                padding: 6px 12px;
                font-weight: 600;
            }
            #PanelCard {
                background: #fbf8f3;
                border: 1px solid #d8ccbd;
                border-radius: 18px;
            }
            #SectionTitle {
                color: #124d64;
                font-size: 20px;
                font-weight: 700;
                background: transparent;
            }
            #SectionDescription {
                color: #65757c;
                background: transparent;
            }
            #SubPanel {
                background: #f5efe7;
                border: 1px solid #ddd0bf;
                border-radius: 14px;
            }
            #SummaryPill {
                background: #e8f0ee;
                color: #1d675e;
                border: 1px solid #c7dbd5;
                border-radius: 14px;
                padding: 6px 12px;
                font-weight: 700;
            }
            #HintLabel {
                color: #66767d;
                background: transparent;
            }
            #StatusLabel {
                color: #11495d;
                font-weight: 700;
                background: transparent;
            }
            #StatCard {
                background: #f5efe7;
                border: 1px solid #ddd0bf;
                border-radius: 14px;
            }
            #StatTitle {
                color: #61727a;
                background: transparent;
                font-weight: 600;
            }
            #StatValue {
                color: #1f6f64;
                background: transparent;
                font-size: 28px;
                font-weight: 700;
            }
            QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
                background: #fffdfa;
                border: 1px solid #d6c8b8;
                border-radius: 10px;
                padding: 8px 10px;
            }
            QLineEdit:read-only {
                background: #f9f5ef;
            }
            QTableWidget {
                background: #fffdfa;
                alternate-background-color: #f7f2ea;
                border: 1px solid #d6c8b8;
                border-radius: 12px;
                gridline-color: #e3d7c7;
                selection-background-color: #d6ece7;
                selection-color: #203039;
            }
            QHeaderView::section {
                background: #f2eadf;
                border: none;
                border-right: 1px solid #e1d4c4;
                border-bottom: 1px solid #e1d4c4;
                padding: 8px 10px;
                color: #28434c;
                font-weight: 700;
            }
            QPushButton {
                background: #1f7669;
                color: white;
                border: 1px solid #176356;
                border-radius: 12px;
                padding: 10px 16px;
                min-height: 38px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: #19665b;
            }
            QPushButton:pressed {
                background: #14534b;
            }
            QPushButton:disabled {
                background: #9ba8a1;
                border-color: #9ba8a1;
                color: #eef3f1;
            }
            QPushButton#SecondaryButton {
                background: #3b7d9f;
                border-color: #316b88;
            }
            QPushButton#SecondaryButton:hover {
                background: #356f8a;
            }
            QProgressBar {
                background: #f5efe7;
                border: 1px solid #d6c8b8;
                border-radius: 10px;
                text-align: center;
                min-height: 22px;
            }
            QProgressBar::chunk {
                background: #c86f35;
                border-radius: 9px;
            }
            """
        )

    def _connect_actions(self) -> None:
        self.import_files_button.clicked.connect(self.import_files)
        self.import_folders_button.clicked.connect(self.import_folders)
        self.open_output_button.clicked.connect(self.open_output_dir)
        self.remove_selected_button.clicked.connect(self.remove_selected_tasks)
        self.clear_all_button.clicked.connect(self.clear_all_tasks)
        self.select_output_button.clicked.connect(self.select_output_dir)
        self.convert_button.clicked.connect(lambda: self.start_processing(["convert"]))
        self.trim_only_button.clicked.connect(lambda: self.start_processing(["trim_only"]))
        self.trim_button.clicked.connect(lambda: self.start_processing(["convert", "trim"]))
        self.retry_button.clicked.connect(self.retry_failed_tasks)
        self.export_button.clicked.connect(self.export_results)
        self.enhancement_toggle.toggled.connect(self._on_enhancement_option_changed)
        self.enhancement_engine_combo.currentIndexChanged.connect(self._on_enhancement_option_changed)
        self.trim_lead_margin_spin.valueChanged.connect(self._on_trim_margin_changed)
        self.trim_tail_margin_spin.valueChanged.connect(self._on_trim_margin_changed)
        self.task_table.itemSelectionChanged.connect(self.on_task_selection_changed)
        self.open_source_waveform_button.clicked.connect(lambda: self.open_waveform_window("source"))
        self.open_converted_waveform_button.clicked.connect(lambda: self.open_waveform_window("converted"))
        self.open_trimmed_waveform_button.clicked.connect(lambda: self.open_waveform_window("trimmed"))

    def _log_startup_state(self) -> None:
        self.log_message("程序已启动。")
        self.log_message(f"FFmpeg：{self.config.ffmpeg_path or '未检测到'}")
        if self.config.rnnoise_model_path:
            self.log_message(f"轻量降噪模型：{self.config.rnnoise_model_path}")
        else:
            self.log_message("轻量降噪模型：未检测到，将自动使用 FFmpeg 兼容降噪模式")
        if self.config.deepfilter_model_dir:
            self.log_message(f"DeepFilterNet 模型：{self.config.deepfilter_model_dir}")
        else:
            self.log_message("DeepFilterNet 模型：未检测到（可放到 models/deepfilternet/DeepFilterNet3）")

    def _current_enhancement_options(self) -> tuple[bool, str]:
        enabled = self.enhancement_toggle.isChecked()
        engine = str(self.enhancement_engine_combo.currentData() or "rnnoise")
        return enabled, engine

    def _on_trim_margin_changed(self) -> None:
        self.config.trim_lead_ms = self.trim_lead_margin_spin.value()
        self.config.trim_tail_ms = self.trim_tail_margin_spin.value()
        self.trim_margin_hint_label.setText(
            f"智能裁剪当前会在人声前保留 {self.config.trim_lead_ms} ms，"
            f"在人声后保留 {self.config.trim_tail_ms} ms。"
        )

    def _on_enhancement_option_changed(self) -> None:
        enabled, engine = self._current_enhancement_options()
        self.enhancement_engine_combo.setEnabled(enabled)
        if not enabled:
            self.enhancement_status_label.setText("增强已关闭")
            return

        ok, message = self.enhancement_service.get_engine_status(engine)
        engine_name = self.enhancement_service.engine_display_name(engine)
        if ok:
            self.enhancement_status_label.setText(f"{engine_name} 可用")
        else:
            self.enhancement_status_label.setText(f"{engine_name} 不可用：{message}")

    def import_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择音频文件",
            "",
            "音频文件 (*.wav *.mp3 *.flac *.m4a *.aac *.ogg *.wma *.opus *.amr *.aif *.aiff *.mp4)",
        )
        if files:
            self.scan_inputs(files)

    def import_folders(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择音频文件夹", "")
        if directory:
            self.scan_inputs([directory])

    def scan_inputs(self, paths: list[str]) -> None:
        if self.scan_worker and self.scan_worker.isRunning():
            QMessageBox.information(self, "提示", "当前正在扫描，请稍候。")
            return
        existing_paths = {task.source_path for task in self.tasks.values()}
        self.status_label.setText("扫描中")
        self.scan_worker = ScanWorker(paths, existing_paths, self.audio_service)
        self.scan_worker.task_found.connect(self._on_task_found)
        self.scan_worker.log.connect(self.log_message)
        self.scan_worker.finished_scan.connect(self._on_scan_finished)
        self.scan_worker.start(QThread.Priority.LowPriority)

    def _on_task_found(self, task: AudioTask) -> None:
        if task.task_id in self.tasks:
            return
        self.tasks[task.task_id] = task
        self.task_order.append(task.task_id)
        self._rebuild_task_row_map()
        self._upsert_task_row(task)
        if not self.current_task_id:
            self.current_task_id = task.task_id
            self._select_task_row(task.task_id)
            self.refresh_detail(task)

    def _on_scan_finished(self) -> None:
        self.status_label.setText("扫描完成")
        self.log_message("扫描完成。")
        if self.current_task_id and self.current_task_id in self.tasks:
            self.refresh_detail(self.tasks[self.current_task_id])
        self._refresh_summary()

    def select_output_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择输出目录", str(self.config.output_dir))
        if not selected:
            return
        base = Path(selected)
        self.config.output_dir = base
        self.config.converted_dir = base / "转换结果"
        self.config.denoised_dir = base / "降噪结果"
        self.config.trimmed_dir = base / "裁剪结果"
        self.config.reports_dir = base / "导出结果"
        for directory in (
            self.config.output_dir,
            self.config.converted_dir,
            self.config.denoised_dir,
            self.config.trimmed_dir,
            self.config.reports_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.output_dir_edit.setText(str(base))
        self.log_message(f"输出目录已设置：{base}")

    def open_output_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.config.output_dir)))

    def remove_selected_tasks(self) -> None:
        selected_ids = self.selected_task_ids()
        if not selected_ids:
            return
        self._clear_noise_profile_if_removed(selected_ids)
        for task_id in selected_ids:
            self.tasks.pop(task_id, None)
            if task_id in self.task_order:
                self.task_order.remove(task_id)
        if self.current_task_id in selected_ids:
            self.current_task_id = ""
        self._rebuild_table()
        if self.task_order:
            self.current_task_id = self.task_order[0]
            self._select_task_row(self.current_task_id)
            self.refresh_detail(self.tasks.get(self.current_task_id))
        else:
            self.refresh_detail(None)
        self._refresh_open_waveform_windows()

    def clear_all_tasks(self) -> None:
        self.noise_profile = None
        self.tasks.clear()
        self.task_order.clear()
        self.task_row_map.clear()
        self.current_task_id = ""
        self._rebuild_table()
        self.refresh_detail(None)
        self._refresh_open_waveform_windows()

    def selected_task_ids(self) -> list[str]:
        selected_ids: list[str] = []
        for item in self.task_table.selectedItems():
            if item.column() != 0:
                continue
            task_id = item.data(Qt.ItemDataRole.UserRole)
            if task_id and task_id not in selected_ids:
                selected_ids.append(task_id)
        return selected_ids

    def tasks_for_processing(self) -> list[AudioTask]:
        selected_ids = self.selected_task_ids()
        if selected_ids:
            return [self.tasks[task_id] for task_id in selected_ids if task_id in self.tasks]
        return [self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks]

    def start_processing(self, stages: list[str]) -> None:
        if (
            (self.process_worker and self.process_worker.isRunning())
            or (self.noise_reduction_worker and self.noise_reduction_worker.isRunning())
        ):
            QMessageBox.information(self, "提示", "当前已有任务在处理中，请稍候。")
            return

        tasks = self.tasks_for_processing()
        if not tasks:
            QMessageBox.information(self, "提示", "请先导入音频文件。")
            return

        enhancement_enabled, enhancement_engine = self._current_enhancement_options()
        if enhancement_enabled:
            ok, reason = self.enhancement_service.get_engine_status(enhancement_engine)
            if not ok:
                QMessageBox.warning(
                    self,
                    "增强引擎不可用",
                    f"{self.enhancement_service.engine_display_name(enhancement_engine)} 当前不可用：{reason}",
                )
                return

        self.progress_bar.setRange(0, len(tasks))
        self.progress_bar.setValue(0)
        self.status_label.setText("处理中")
        self._set_processing_controls_enabled(False)
        self._begin_waveform_refresh_deferral()

        self.process_worker = ProcessWorker(
            tasks,
            stages,
            self.audio_service,
            self.enhancement_service,
            enhancement_enabled,
            enhancement_engine,
        )
        self.process_worker.task_updated.connect(self._on_task_updated)
        self.process_worker.log.connect(self.log_message)
        self.process_worker.progress.connect(self._on_processing_progress)
        self.process_worker.finished_processing.connect(self._on_processing_finished)
        self.process_worker.start(QThread.Priority.LowPriority)

    def retry_failed_tasks(self) -> None:
        failed = [task for task in self.tasks.values() if task.status == TaskStatus.FAILED.value]
        if not failed:
            QMessageBox.information(self, "提示", "当前没有失败任务。")
            return
        for task in failed:
            task.clear_error()
            self._upsert_task_row(task)
        self.start_processing(["convert", "trim"])

    def export_results(self) -> None:
        if not self.tasks:
            QMessageBox.information(self, "提示", "没有可导出的结果。")
            return
        default_name = self.config.reports_dir / f"处理结果_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出结果",
            str(default_name),
            "Excel (*.xlsx);;CSV (*.csv)",
        )
        if not file_path:
            return
        self.export_service.export_results(
            [self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks],
            Path(file_path),
        )
        self.log_message(f"结果已导出：{file_path}")

    def _rebuild_table(self) -> None:
        blocker = QSignalBlocker(self.task_table)
        self.task_table.setRowCount(0)
        self._rebuild_task_row_map()
        for task_id in self.task_order:
            row = self.task_row_map[task_id]
            self.task_table.insertRow(row)
            self._fill_task_row(row, self.tasks[task_id])
        del blocker
        self._refresh_summary()

    def _rebuild_task_row_map(self) -> None:
        self.task_row_map = {task_id: index for index, task_id in enumerate(self.task_order)}

    def _upsert_task_row(self, task: AudioTask, refresh_summary: bool = True) -> None:
        if task.task_id not in self.task_row_map:
            self._rebuild_task_row_map()
        row = self.task_row_map[task.task_id]
        blocker = QSignalBlocker(self.task_table)
        while self.task_table.rowCount() <= row:
            self.task_table.insertRow(self.task_table.rowCount())
        self._fill_task_row(row, task)
        del blocker
        if refresh_summary:
            self._refresh_summary()

    def _fill_task_row(self, row: int, task: AudioTask) -> None:
        values = [
            task.file_name,
            task.metadata.file_format,
            self.audio_service.format_duration(task.metadata.duration_seconds),
            str(task.metadata.sample_rate),
            str(task.metadata.channels),
            task.status,
            task.error_message,
        ]
        for column, value in enumerate(values):
            item = self.task_table.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                self.task_table.setItem(row, column, item)
            item.setText(value)
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, task.task_id)

    def _refresh_summary(self) -> None:
        total = len(self.task_order)
        completed = len([task for task in self.tasks.values() if task.status == TaskStatus.COMPLETED.value])
        failed = len([task for task in self.tasks.values() if task.status == TaskStatus.FAILED.value])
        self.summary_label.setText(f"总任务 {total} | 已完成 {completed} | 失败 {failed}")
        self._update_waveform_buttons(self.tasks.get(self.current_task_id))

    def on_task_selection_changed(self) -> None:
        selected_ids = self.selected_task_ids()
        if not selected_ids:
            self.current_task_id = ""
            self.refresh_detail(None)
            return
        self.current_task_id = selected_ids[0]
        self.refresh_detail(self.tasks.get(self.current_task_id))

    def refresh_detail(self, task: Optional[AudioTask]) -> None:
        self._update_waveform_buttons(task)

    def _update_waveform_buttons(self, task: Optional[AudioTask]) -> None:
        tasks = [self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks]
        total = len(tasks)
        source_count = sum(1 for item in tasks if item.source_path and Path(item.source_path).exists())
        converted_count = sum(1 for item in tasks if item.converted_path and Path(item.converted_path).exists())
        trimmed_count = sum(1 for item in tasks if item.trimmed_path and Path(item.trimmed_path).exists())

        self.open_source_waveform_button.setEnabled(source_count > 0)
        self.open_converted_waveform_button.setEnabled(converted_count > 0)
        self.open_trimmed_waveform_button.setEnabled(trimmed_count > 0)

        self.preview_source_count_value.setText(str(source_count))
        self.preview_converted_count_value.setText(str(converted_count))
        self.preview_trimmed_count_value.setText(str(trimmed_count))

        if total == 0:
            self.preview_summary_label.setText("当前列表：暂无任务")
            self.preview_selected_label.setText("当前选中：无")
            self.preview_status_label.setText("请先导入音频文件，再打开对应的波形总览窗口。")
            return

        self.preview_summary_label.setText(f"当前列表：共 {total} 条任务")
        if task is not None:
            self.preview_selected_label.setText(f"当前选中：{task.file_name}")
        else:
            self.preview_selected_label.setText("当前选中：无")
        self.preview_status_label.setText(
            "原始格式总览支持查看智能裁剪高亮并手动微调；转换后总览支持框选一段纯噪声，提取特征后对全部转换后音频批量降噪；"
            "完成降噪后，可回到主界面点击“仅裁剪（当前结果源）”直接裁剪降噪结果。"
        )

    def open_waveform_window(self, mode: str) -> None:
        payload = self._resolve_waveform_request(mode)
        if payload is None:
            QMessageBox.information(self, "提示", "当前列表没有可查看的对应波形。")
            return

        dialog = self.waveform_windows.get(mode)
        if dialog is None:
            dialog = WaveformOverviewDialog(
                self.audio_service,
                apply_trim_callback=(
                    self._apply_manual_trim_from_waveform if mode in {"source", "converted"} else None
                ),
                apply_trim_batch_callback=(
                    self._apply_manual_trim_batch_from_waveform if mode in {"source", "converted"} else None
                ),
                set_noise_profile_callback=self._capture_noise_profile_from_waveform if mode == "converted" else None,
                apply_noise_current_callback=(
                    self._apply_noise_reduction_current_from_waveform if mode == "converted" else None
                ),
                apply_noise_batch_callback=(
                    self._apply_noise_reduction_batch_from_waveform if mode == "converted" else None
                ),
                parent=self,
            )
            dialog.destroyed.connect(lambda *_: self._discard_waveform_window(mode))
            self.waveform_windows[mode] = dialog

        dialog.load_overview(
            window_title=payload["window_title"],
            badge_text=payload["badge_text"],
            note_text=payload["note_text"],
            items=payload["items"],
            skipped=payload["skipped"],
            noise_profile_info=payload.get("noise_profile_info"),
        )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _discard_waveform_window(self, mode: str) -> None:
        self.waveform_windows.pop(mode, None)

    def _resolve_waveform_request(self, mode: str) -> Optional[dict]:
        mode_titles = {
            "source": "\u539f\u59cb\u683c\u5f0f\u6ce2\u5f62\u603b\u89c8",
            "converted": "\u8f6c\u6362\u540e\u6ce2\u5f62\u603b\u89c8",
            "trimmed": "\u88c1\u526a\u540e\u6ce2\u5f62\u603b\u89c8",
        }
        mode_path_getters = {
            "source": lambda task: task.source_path,
            "converted": lambda task: task.converted_path,
            "trimmed": lambda task: task.trimmed_path,
        }
        note_map = {
            "source": "\u5f53\u524d\u7a97\u53e3\u4f1a\u6eda\u52a8\u5c55\u793a\u5f53\u524d\u5217\u8868\u4e2d\u7684\u5168\u90e8\u539f\u59cb\u97f3\u9891\u6ce2\u5f62\u3002\u82e5\u5df2\u751f\u6210\u667a\u80fd\u88c1\u526a\u8303\u56f4\uff0c\u53ef\u76f4\u63a5\u62d6\u52a8\u9ad8\u4eae\u533a\u57df\u540e\u91cd\u65b0\u88c1\u526a\u3002",
            "converted": "\u5f53\u524d\u7a97\u53e3\u4f1a\u6eda\u52a8\u5c55\u793a\u5f53\u524d\u5217\u8868\u4e2d\u7684\u5168\u90e8\u8f6c\u6362\u540e\u97f3\u9891\u6ce2\u5f62\u3002\u84dd\u8272\u9009\u533a\u7528\u4e8e\u566a\u58f0\u6837\u672c\u4e0e\u964d\u566a\uff0c\u6a59\u8272\u9009\u533a\u7528\u4e8e\u81ea\u7531\u88c1\u526a\uff1b\u4f60\u53ef\u4ee5\u53ea\u5bf9\u5f53\u524d\u97f3\u9891\u964d\u566a\uff0c\u4e5f\u53ef\u4ee5\u63d0\u53d6\u566a\u58f0\u7279\u5f81\u540e\u6279\u91cf\u964d\u566a\uff0c\u518d\u76f4\u63a5\u5728\u672c\u7a97\u53e3\u6309\u6a59\u8272\u9009\u533a\u88c1\u526a\u3002",
            "trimmed": "\u5f53\u524d\u7a97\u53e3\u4f1a\u6eda\u52a8\u5c55\u793a\u5f53\u524d\u5217\u8868\u4e2d\u7684\u5168\u90e8\u88c1\u526a\u540e\u97f3\u9891\u6ce2\u5f62\u3002",
        }

        path_getter = mode_path_getters.get(mode)
        if path_getter is None:
            return None

        items: list[dict] = []
        skipped: list[str] = []
        noise_profile_info = self._noise_profile_info()
        for index, task in enumerate(
            (self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks),
            start=1,
        ):
            display_value = path_getter(task)
            if not display_value:
                continue
            display_path = Path(display_value)
            if not display_path.exists():
                skipped.append(f"{task.file_name}：文件不存在")
                continue
            try:
                duration_seconds = self._resolve_waveform_duration(task, mode, display_path)
            except Exception as exc:
                skipped.append(f"{task.file_name}：{exc}")
                self.log_message(f"波形总览跳过 {task.file_name}：{exc}")
                continue

            trim_region = None
            if mode != "trimmed" and task.trim_end_ms > task.trim_start_ms:
                trim_region = (task.trim_start_ms, task.trim_end_ms)
            is_noise_profile_source = (
                mode == "converted"
                and self.noise_profile is not None
                and self.noise_profile.source_task_id == task.task_id
            )
            noise_selection_region = None
            if is_noise_profile_source and self.noise_profile is not None:
                noise_selection_region = (self.noise_profile.start_ms, self.noise_profile.end_ms)
            trim_selection_region = trim_region if mode == "converted" else None

            items.append(
                {
                    "index": index,
                    "task_id": task.task_id,
                    "task_name": task.file_name,
                    "display_path": display_path,
                    "duration_seconds": duration_seconds,
                    "trim_region": trim_region,
                    "trim_selection_region": trim_selection_region,
                    "format_text": task.metadata.file_format or display_path.suffix.replace(".", "").upper(),
                    "allow_manual_trim": mode == "source" and trim_region is not None,
                    "allow_trim_selection": mode == "converted",
                    "allow_noise_profile": mode == "converted",
                    "noise_selection_region": noise_selection_region,
                    "is_noise_profile_source": is_noise_profile_source,
                }
            )

        if not items:
            return None

        return {
            "window_title": f"{mode_titles.get(mode, '波形总览')}（共 {len(items)} 条）",
            "badge_text": mode_titles.get(mode, "波形总览"),
            "note_text": note_map.get(mode, "当前窗口会滚动展示波形。"),
            "items": items,
            "skipped": skipped,
            "noise_profile_info": noise_profile_info if mode == "converted" else None,
        }

    def _resolve_waveform_duration(self, task: AudioTask, mode: str, display_path: Path) -> float:
        if mode == "trimmed" and task.trim_end_ms > task.trim_start_ms:
            return max(0.0, (task.trim_end_ms - task.trim_start_ms) / 1000)
        if task.metadata.duration_seconds > 0:
            return float(task.metadata.duration_seconds)
        return float(self.audio_service.inspect(display_path).duration_seconds)

    def _noise_profile_info(self) -> Optional[dict]:
        if self.noise_profile is None:
            return None
        task = self.tasks.get(self.noise_profile.source_task_id)
        task_name = task.file_name if task is not None else Path(self.noise_profile.source_path).name
        return {
            "task_name": task_name,
            "start_ms": self.noise_profile.start_ms,
            "end_ms": self.noise_profile.end_ms,
        }

    def _clear_noise_profile_if_removed(self, removed_task_ids: list[str]) -> None:
        if self.noise_profile is None:
            return
        if self.noise_profile.source_task_id in removed_task_ids:
            self.noise_profile = None

    def _capture_noise_profile_from_waveform(self, task_id: str, start_ms: int, end_ms: int) -> None:
        task = self.tasks.get(task_id)
        if task is None:
            QMessageBox.warning(self, "提示", "当前任务已不存在，无法提取噪声特征。")
            return

        try:
            self.noise_profile = self._extract_noise_profile_for_task(task, start_ms, end_ms)
        except Exception as exc:
            QMessageBox.warning(self, "提取失败", str(exc))
            self.log_message(f"{task.file_name} 提取噪声特征失败：{exc}")
            return

        self.log_message(f"{task.file_name} 已提取噪声特征：{start_ms}ms - {end_ms}ms")
        self._refresh_open_waveform_windows()

    def _apply_noise_reduction_current_from_waveform(self, task_id: str, start_ms: int, end_ms: int) -> None:
        task = self.tasks.get(task_id)
        if task is None:
            QMessageBox.warning(self, "提示", "当前任务已不存在，无法执行当前音频降噪。")
            return
        if self._is_processing_busy():
            QMessageBox.information(self, "提示", "当前已有任务在处理中，请稍候。")
            return

        try:
            self.noise_profile = self._extract_noise_profile_for_task(task, start_ms, end_ms)
        except Exception as exc:
            QMessageBox.warning(self, "降噪失败", str(exc))
            self.log_message(f"{task.file_name} 当前音频降噪前提取噪声特征失败：{exc}")
            return

        self.log_message(f"{task.file_name} 已提取当前降噪样本：{start_ms}ms - {end_ms}ms")
        self._refresh_open_waveform_windows()
        self._start_noise_reduction(
            [task],
            status_text="当前音频降噪中",
            start_message=f"{task.file_name} 当前音频降噪已开始，波形总览会在处理完成后统一刷新。",
        )

    def _apply_noise_reduction_batch_from_waveform(self, task_ids: list[str]) -> None:
        if self._is_processing_busy():
            QMessageBox.information(self, "提示", "当前已有任务在处理中，请稍候。")
            return
        if self.noise_profile is None:
            QMessageBox.information(self, "提示", "请先在转换后总览中框选一段纯噪声并提取特征。")
            return

        tasks = [
            self.tasks[task_id]
            for task_id in task_ids
            if task_id in self.tasks and self.tasks[task_id].converted_path and Path(self.tasks[task_id].converted_path).exists()
        ]
        if not tasks:
            QMessageBox.information(self, "提示", "当前没有可用于批量降噪的转换后音频。")
            return

        self._start_noise_reduction(
            tasks,
            status_text="批量降噪中",
            start_message="批量降噪已开始，波形总览会在处理完成后统一刷新。",
        )

    def _extract_noise_profile_for_task(self, task: AudioTask, start_ms: int, end_ms: int):
        if not task.converted_path or not Path(task.converted_path).exists():
            raise RuntimeError("当前任务缺少转换后音频，请先执行转换。")
        return self.audio_service.extract_noise_profile(
            Path(task.converted_path),
            start_ms,
            end_ms,
            source_task_id=task.task_id,
        )

    def _is_processing_busy(self) -> bool:
        return bool(
            (self.process_worker and self.process_worker.isRunning())
            or (self.noise_reduction_worker and self.noise_reduction_worker.isRunning())
        )

    def _start_noise_reduction(self, tasks: list[AudioTask], *, status_text: str, start_message: str) -> None:
        self.progress_bar.setRange(0, len(tasks))
        self.progress_bar.setValue(0)
        self.status_label.setText(status_text)
        self._set_processing_controls_enabled(False)
        self._begin_waveform_refresh_deferral()
        self.log_message(start_message)

        self.noise_reduction_worker = NoiseReductionWorker(tasks, self.noise_profile, self.audio_service)
        self.noise_reduction_worker.task_updated.connect(self._on_task_updated)
        self.noise_reduction_worker.log.connect(self.log_message)
        self.noise_reduction_worker.progress.connect(self._on_processing_progress)
        self.noise_reduction_worker.finished_processing.connect(self._on_noise_reduction_finished)
        self.noise_reduction_worker.start(QThread.Priority.LowPriority)

    def apply_manual_trim(self) -> None:
        task = self.tasks.get(self.current_task_id)
        if task is None:
            QMessageBox.information(self, "提示", "请先选中一条任务。")
            return
        start_ms = self.trim_start_spin.value()
        end_ms = self.trim_end_spin.value()
        if end_ms <= start_ms:
            QMessageBox.warning(self, "参数错误", "结束位置必须大于起点。")
            return
        try:
            self._apply_trim_to_task(task, start_ms, end_ms)
        except Exception as exc:
            QMessageBox.warning(self, "裁剪失败", str(exc))
            self.log_message(f"{task.file_name} 手动裁剪失败：{exc}")

    def _apply_manual_trim_from_waveform(self, task_id: str, start_ms: int, end_ms: int) -> None:
        task = self.tasks.get(task_id)
        if task is None:
            QMessageBox.warning(self, "提示", "当前任务已不存在，无法应用裁剪。")
            return
        try:
            self._apply_trim_to_task(task, start_ms, end_ms)
            self.log_message(f"{task.file_name} 已按手动范围重新裁剪：{start_ms}ms - {end_ms}ms")
        except Exception as exc:
            QMessageBox.warning(self, "裁剪失败", str(exc))
            self.log_message(f"{task.file_name} 手动微调裁剪失败：{exc}")

    def _apply_manual_trim_batch_from_waveform(self, batch_items: list[tuple[str, int, int]]) -> None:
        if not batch_items:
            QMessageBox.information(self, "提示", "当前没有可批量应用的手动裁剪范围。")
            return

        success_count = 0
        failed_items: list[str] = []
        for task_id, start_ms, end_ms in batch_items:
            task = self.tasks.get(task_id)
            if task is None:
                failed_items.append(f"{task_id}: 任务不存在")
                continue
            try:
                self._apply_trim_to_task(task, start_ms, end_ms, refresh_ui=False)
                success_count += 1
            except Exception as exc:
                failed_items.append(f"{task.file_name}: {exc}")

        self._refresh_summary()
        self._refresh_open_waveform_windows()
        current_task = self.tasks.get(self.current_task_id)
        if current_task is not None:
            self.refresh_detail(current_task)

        if failed_items:
            preview = "；".join(failed_items[:3])
            if len(failed_items) > 3:
                preview += f"；其余 {len(failed_items) - 3} 条已省略"
            QMessageBox.warning(
                self,
                "批量裁剪已完成（部分失败）",
                f"成功 {success_count} 条，失败 {len(failed_items)} 条。\n{preview}",
            )
            self.log_message(f"批量手动裁剪完成：成功 {success_count} 条，失败 {len(failed_items)} 条。")
            return

        QMessageBox.information(self, "批量裁剪完成", f"已按手动范围完成 {success_count} 条音频裁剪。")
        self.log_message(f"批量手动裁剪完成：成功 {success_count} 条。")

    def _apply_trim_to_task(
        self,
        task: AudioTask,
        start_ms: int,
        end_ms: int,
        refresh_ui: bool = True,
    ) -> None:
        if end_ms <= start_ms:
            raise RuntimeError("结束位置必须大于起点。")

        if not task.converted_path or not Path(task.converted_path).exists():
            output_path = self.config.converted_dir / f"{Path(task.source_path).stem}.wav"
            enhancement_enabled, enhancement_engine = self._current_enhancement_options()
            if enhancement_enabled:
                ok, reason = self.enhancement_service.get_engine_status(enhancement_engine)
                if not ok:
                    raise RuntimeError(
                        f"{self.enhancement_service.engine_display_name(enhancement_engine)} 不可用：{reason}"
                    )
                temp_output = self.audio_service.temp_wav_path(Path(task.source_path), "manual_convert_tmp")
                try:
                    self.audio_service.convert_to_standard(Path(task.source_path), temp_output)
                    self.enhancement_service.enhance(temp_output, output_path, enhancement_engine)
                finally:
                    temp_output.unlink(missing_ok=True)
                task.enhanced_path = str(output_path)
                task.metadata = self.audio_service.inspect(output_path)
            else:
                task.enhanced_path = ""
                task.metadata = self.audio_service.convert_to_standard(Path(task.source_path), output_path)
            task.base_converted_path = str(output_path)
            task.denoised_path = ""
            task.converted_path = str(output_path)

        output_path = self.config.trimmed_dir / f"{Path(task.source_path).stem}.wav"
        self.audio_service.trim_audio(Path(task.converted_path), output_path, start_ms, end_ms)

        task.trimmed_path = str(output_path)
        task.trim_start_ms = start_ms
        task.trim_end_ms = end_ms
        task.error_message = ""
        task.set_status(TaskStatus.TRIMMED)

        self.current_task_id = task.task_id
        self._upsert_task_row(task, refresh_summary=refresh_ui)

        if refresh_ui:
            self._select_task_row(task.task_id)
            self.refresh_detail(task)
            self._refresh_open_waveform_windows()

    def _select_task_row(self, task_id: str) -> None:
        row = self.task_row_map.get(task_id)
        if row is None:
            return
        blocker = QSignalBlocker(self.task_table)
        self.task_table.selectRow(row)
        del blocker

    def _refresh_open_waveform_windows(self) -> None:
        for mode, dialog in list(self.waveform_windows.items()):
            payload = self._resolve_waveform_request(mode)
            if payload is None:
                dialog.close()
                continue
            dialog.load_overview(
                window_title=payload["window_title"],
                badge_text=payload["badge_text"],
                note_text=payload["note_text"],
                items=payload["items"],
                skipped=payload["skipped"],
                noise_profile_info=payload.get("noise_profile_info"),
            )

    def _begin_waveform_refresh_deferral(self) -> None:
        self._defer_waveform_refresh = True
        self._waveform_refresh_pending = False

    def _request_waveform_refresh(self, *, force: bool = False) -> None:
        if self._defer_waveform_refresh and not force:
            self._waveform_refresh_pending = True
            return
        self._waveform_refresh_pending = False
        self._refresh_open_waveform_windows()

    def _end_waveform_refresh_deferral(self) -> None:
        self._defer_waveform_refresh = False
        if self._waveform_refresh_pending:
            self._waveform_refresh_pending = False
            self._refresh_open_waveform_windows()

    def _on_task_updated(self, task: AudioTask) -> None:
        self.tasks[task.task_id] = task
        self._upsert_task_row(task)
        self._request_waveform_refresh()
        if self.current_task_id == task.task_id:
            self.refresh_detail(task)

    def _on_processing_progress(self, current: int, total: int) -> None:
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(current)
        self.status_label.setText(f"处理中 {current}/{total}")

    def _on_processing_finished(self) -> None:
        self.process_worker = None
        self.status_label.setText("处理完成")
        self._set_processing_controls_enabled(True)
        self._end_waveform_refresh_deferral()
        self.log_message("处理完成。")
        if self.current_task_id and self.current_task_id in self.tasks:
            self.refresh_detail(self.tasks[self.current_task_id])

    def _on_noise_reduction_finished(self) -> None:
        self.noise_reduction_worker = None
        self.status_label.setText("降噪完成")
        self._set_processing_controls_enabled(True)
        self.log_message("降噪完成。")
        self._end_waveform_refresh_deferral()
        if self.current_task_id and self.current_task_id in self.tasks:
            self.refresh_detail(self.tasks[self.current_task_id])

    def _set_processing_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.import_files_button,
            self.import_folders_button,
            self.select_output_button,
            self.convert_button,
            self.trim_only_button,
            self.trim_button,
            self.retry_button,
            self.export_button,
            self.remove_selected_button,
            self.clear_all_button,
            self.enhancement_toggle,
            self.trim_lead_margin_spin,
            self.trim_tail_margin_spin,
        ):
            widget.setEnabled(enabled)
        self.enhancement_engine_combo.setEnabled(enabled and self.enhancement_toggle.isChecked())

    def log_message(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_edit.appendPlainText(f"[{timestamp}] {message}")
        self.logger.info(message)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.scan_inputs(paths)
            event.acceptProposedAction()
        else:
            event.ignore()
