from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from src.services.audio_service import AudioService


class WaveformWidget(QWidget):
    def __init__(self, audio_service: AudioService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.audio_service = audio_service
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.samples = np.array([], dtype=np.float32)
        self.progress_ms = 0
        self.duration_ms = 0
        self.trim_region: tuple[int, int] | None = None

        # High-contrast trim boundaries: start in red, end in blue.
        self.trim_start_color = QColor("#d94343")
        self.trim_end_color = QColor("#2e62d6")

        self.placeholder_text = "请选择一条音频任务查看波形"

    def load_file(
        self,
        file_path: Optional[Path],
        duration_seconds: float = 0.0,
        trim_region: tuple[int, int] | None = None,
    ) -> None:
        self.samples = np.array([], dtype=np.float32)
        self.progress_ms = 0
        self.duration_ms = int(duration_seconds * 1000)
        self.trim_region = trim_region

        if not file_path or not Path(file_path).exists():
            self.placeholder_text = "当前没有可预览的音频文件"
            self.update()
            return

        try:
            self.samples = self.audio_service.waveform_points(
                Path(file_path),
                self.audio_service.config.preview_points,
            )
            if self.duration_ms <= 0:
                metadata = self.audio_service.inspect(Path(file_path))
                self.duration_ms = int(metadata.duration_seconds * 1000)
            self.placeholder_text = ""
        except Exception as exc:
            self.samples = np.array([], dtype=np.float32)
            self.placeholder_text = f"波形加载失败：{exc}"

        self.update()

    def set_progress(self, position_ms: int) -> None:
        self.progress_ms = max(0, position_ms)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        outer = self.rect()
        painter.fillRect(outer, QColor("#fffdfa"))

        rect = QRectF(outer.adjusted(12, 12, -12, -12))
        if rect.width() <= 0 or rect.height() <= 0:
            return

        painter.fillRect(rect, QColor("#f5efe7"))

        if self.samples.size == 0:
            painter.setPen(QPen(QColor("#6f7d83"), 1))
            painter.drawText(
                rect,
                Qt.AlignmentFlag.AlignCenter,
                self.placeholder_text or "暂无波形数据",
            )
            return

        center_y = rect.center().y()
        painter.setPen(QPen(QColor("#d6c8b8"), 1))
        painter.drawLine(rect.left(), center_y, rect.right(), center_y)

        if self.trim_region and self.duration_ms > 0:
            start_x = rect.left() + rect.width() * (self.trim_region[0] / self.duration_ms)
            end_x = rect.left() + rect.width() * (self.trim_region[1] / self.duration_ms)
            painter.fillRect(
                QRectF(start_x, rect.top(), max(1.0, end_x - start_x), rect.height()),
                QColor(26, 115, 95, 28),
            )
            painter.setPen(QPen(self.trim_start_color, 2))
            painter.drawLine(QPointF(start_x, rect.top()), QPointF(start_x, rect.bottom()))
            painter.setPen(QPen(self.trim_end_color, 2))
            painter.drawLine(QPointF(end_x, rect.top()), QPointF(end_x, rect.bottom()))

        values = np.clip(np.abs(self.samples), 0.0, 1.0)
        painter.setPen(QPen(QColor("#1f6f64"), 1.2))
        step = rect.width() / max(1, len(values) - 1)
        for index, value in enumerate(values):
            x = rect.left() + index * step
            amplitude = max(1.0, float(value) * rect.height() * 0.46)
            painter.drawLine(QPointF(x, center_y - amplitude), QPointF(x, center_y + amplitude))

        if self.duration_ms > 0 and self.progress_ms > 0:
            progress_x = rect.left() + rect.width() * min(1.0, self.progress_ms / self.duration_ms)
            painter.setPen(QPen(QColor("#b65032"), 2))
            painter.drawLine(QPointF(progress_x, rect.top()), QPointF(progress_x, rect.bottom()))
