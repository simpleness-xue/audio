from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen

from src.services.audio_service import AudioService
from src.ui.waveform_widget import WaveformWidget


class SelectionWaveformWidget(WaveformWidget):
    selectionChanged = Signal(int, int)

    def __init__(self, audio_service: AudioService, parent: Optional[object] = None) -> None:
        super().__init__(audio_service, parent)
        self._editable = False
        self._selecting = False
        self._anchor_ms = 0
        self._min_selection_ms = 80

    def set_selection_editable(self, editable: bool) -> None:
        self._editable = editable
        self._update_cursor()
        self.update()

    def set_selection_region(self, selection_region: tuple[int, int] | None) -> None:
        self.trim_region = self._normalize_region(selection_region)
        self.update()

    def current_selection_region(self) -> tuple[int, int] | None:
        return self.trim_region

    def clear_selection(self) -> None:
        self.trim_region = None
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._editable
            and self.duration_ms > 0
            and self.samples.size > 0
        ):
            self._selecting = True
            self._anchor_ms = self._ms_from_x(event.position().x())
            self.trim_region = (self._anchor_ms, self._anchor_ms)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._selecting:
            current_ms = self._ms_from_x(event.position().x())
            self.trim_region = self._normalize_region((self._anchor_ms, current_ms), allow_single_point=True)
            self.update()
            event.accept()
            return
        self._update_cursor(event.position().x())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._selecting:
            self._selecting = False
            self.trim_region = self._normalize_region(self.trim_region)
            if self.trim_region is not None:
                self.selectionChanged.emit(self.trim_region[0], self.trim_region[1])
            self._update_cursor(event.position().x())
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        self._update_cursor()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._editable or not self.trim_region or self.duration_ms <= 0 or self.samples.size == 0:
            return

        rect = QRectF(self.rect().adjusted(12, 12, -12, -12))
        start_x, end_x = self._region_pixels(rect)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(
            QRectF(start_x, rect.top(), max(1.0, end_x - start_x), rect.height()),
            QColor(46, 98, 214, 18),
        )
        painter.setPen(QPen(self.trim_start_color, 2.2))
        painter.drawLine(QPointF(start_x, rect.top()), QPointF(start_x, rect.bottom()))
        painter.setPen(QPen(self.trim_end_color, 2.2))
        painter.drawLine(QPointF(end_x, rect.top()), QPointF(end_x, rect.bottom()))
        painter.setPen(QPen(QColor("#163b45"), 1))
        painter.drawText(
            QRectF(rect.left() + 8, rect.top() + 8, rect.width() - 16, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "拖拽框选一段纯噪声区域，用于提取降噪特征",
        )

    def _normalize_region(
        self,
        selection_region: tuple[int, int] | None,
        *,
        allow_single_point: bool = False,
    ) -> tuple[int, int] | None:
        if selection_region is None:
            return None
        start_ms = max(0, min(int(selection_region[0]), int(selection_region[1])))
        end_ms = max(0, max(int(selection_region[0]), int(selection_region[1])))
        if self.duration_ms > 0:
            end_ms = min(end_ms, self.duration_ms)
        if allow_single_point and start_ms == end_ms:
            return start_ms, end_ms
        if end_ms - start_ms < self._min_selection_ms:
            if self.duration_ms <= self._min_selection_ms:
                return 0, self.duration_ms
            end_ms = min(self.duration_ms, start_ms + self._min_selection_ms)
            start_ms = max(0, end_ms - self._min_selection_ms)
        return start_ms, end_ms

    def _ms_from_x(self, pos_x: float) -> int:
        rect = QRectF(self.rect().adjusted(12, 12, -12, -12))
        if rect.width() <= 0 or self.duration_ms <= 0:
            return 0
        ratio = (pos_x - rect.left()) / rect.width()
        ratio = max(0.0, min(1.0, ratio))
        return int(round(ratio * self.duration_ms))

    def _region_pixels(self, rect: QRectF) -> tuple[float, float]:
        start_ms, end_ms = self.trim_region or (0, self.duration_ms)
        start_x = rect.left() + rect.width() * (start_ms / max(1, self.duration_ms))
        end_x = rect.left() + rect.width() * (end_ms / max(1, self.duration_ms))
        return start_x, end_x

    def _update_cursor(self, pos_x: float | None = None) -> None:
        if not self._editable or self.samples.size == 0:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._selecting:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        self.setCursor(Qt.CursorShape.CrossCursor)
