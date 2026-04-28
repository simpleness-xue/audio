from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen

from src.services.audio_service import AudioService
from src.ui.waveform_widget import WaveformWidget


class EditableWaveformWidget(WaveformWidget):
    trimRegionChanged = Signal(int, int)

    def __init__(self, audio_service: AudioService, parent: Optional[object] = None) -> None:
        super().__init__(audio_service, parent)
        self._editable = False
        self._drag_mode: str | None = None
        self._drag_anchor_ms = 0
        self._drag_initial_region = (0, 0)
        self._handle_hit_px = 12.0
        self._min_region_ms = 120

    def set_trim_editable(self, editable: bool) -> None:
        self._editable = editable
        self._update_cursor()
        self.update()

    def set_trim_region(self, trim_region: tuple[int, int] | None) -> None:
        self.trim_region = self._normalize_region(trim_region)
        self.update()

    def current_trim_region(self) -> tuple[int, int] | None:
        return self.trim_region

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._editable
            and self.trim_region
            and self.duration_ms > 0
            and self.samples.size > 0
        ):
            drag_mode = self._hit_test(event.position().x())
            if drag_mode is not None:
                self._drag_mode = drag_mode
                self._drag_anchor_ms = self._ms_from_x(event.position().x())
                self._drag_initial_region = self.trim_region
                if drag_mode == "move":
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode and self.trim_region and self.duration_ms > 0:
            updated_region = self._region_for_drag(event.position().x())
            if updated_region != self.trim_region:
                self.trim_region = updated_region
                self.trimRegionChanged.emit(updated_region[0], updated_region[1])
                self.update()
            event.accept()
            return
        self._update_cursor(event.position().x())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_mode:
            self._drag_mode = None
            self._update_cursor(event.position().x())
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

        rect = self._waveform_rect()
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

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.trim_start_color)
        painter.drawEllipse(QPointF(start_x, rect.center().y()), 5.5, 5.5)
        painter.setBrush(self.trim_end_color)
        painter.drawEllipse(QPointF(end_x, rect.center().y()), 5.5, 5.5)

        painter.setPen(QPen(QColor("#163b45"), 1))
        painter.drawText(
            QRectF(rect.left() + 8, rect.top() + 8, rect.width() - 16, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "拖动两侧边界可缩放范围，拖动高亮中间可整体平移",
        )

    def _hit_test(self, pos_x: float) -> str | None:
        if not self.trim_region or self.duration_ms <= 0:
            return None
        rect = self._waveform_rect()
        start_x, end_x = self._region_pixels(rect)
        if abs(pos_x - start_x) <= self._handle_hit_px:
            return "start"
        if abs(pos_x - end_x) <= self._handle_hit_px:
            return "end"
        if start_x < pos_x < end_x:
            return "move"
        return None

    def _region_for_drag(self, pos_x: float) -> tuple[int, int]:
        current_ms = self._ms_from_x(pos_x)
        start_ms, end_ms = self._drag_initial_region
        min_span = max(self._min_region_ms, self.audio_service.config.vad_min_speech_ms)

        if self._drag_mode == "start":
            new_start = max(0, min(current_ms, end_ms - min_span))
            return new_start, end_ms
        if self._drag_mode == "end":
            new_end = min(self.duration_ms, max(current_ms, start_ms + min_span))
            return start_ms, new_end
        if self._drag_mode == "move":
            span = end_ms - start_ms
            delta = current_ms - self._drag_anchor_ms
            new_start = max(0, min(start_ms + delta, self.duration_ms - span))
            return new_start, new_start + span
        return self.trim_region or (0, self.duration_ms)

    def _normalize_region(self, trim_region: tuple[int, int] | None) -> tuple[int, int] | None:
        if trim_region is None:
            return None
        start_ms = max(0, int(trim_region[0]))
        end_ms = max(start_ms, int(trim_region[1]))
        if self.duration_ms > 0:
            end_ms = min(end_ms, self.duration_ms)
        if end_ms - start_ms < self._min_region_ms:
            end_ms = min(self.duration_ms or end_ms + self._min_region_ms, start_ms + self._min_region_ms)
        return start_ms, end_ms

    def _waveform_rect(self) -> QRectF:
        return QRectF(self.rect().adjusted(12, 12, -12, -12))

    def _region_pixels(self, rect: QRectF) -> tuple[float, float]:
        start_ms, end_ms = self.trim_region or (0, self.duration_ms)
        start_x = rect.left() + rect.width() * (start_ms / max(1, self.duration_ms))
        end_x = rect.left() + rect.width() * (end_ms / max(1, self.duration_ms))
        return start_x, end_x

    def _ms_from_x(self, pos_x: float) -> int:
        rect = self._waveform_rect()
        if rect.width() <= 0 or self.duration_ms <= 0:
            return 0
        ratio = (pos_x - rect.left()) / rect.width()
        ratio = max(0.0, min(1.0, ratio))
        return int(round(ratio * self.duration_ms))

    def _update_cursor(self, pos_x: float | None = None) -> None:
        if not self._editable or not self.trim_region or self.samples.size == 0:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._drag_mode == "move":
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        hit = self._hit_test(pos_x) if pos_x is not None else None
        if hit in {"start", "end"}:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif hit == "move":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
