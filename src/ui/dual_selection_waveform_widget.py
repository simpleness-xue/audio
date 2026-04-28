from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen

from src.services.audio_service import AudioService
from src.ui.waveform_widget import WaveformWidget


class DualSelectionWaveformWidget(WaveformWidget):
    noiseSelectionChanged = Signal(int, int)
    trimSelectionChanged = Signal(int, int)

    def __init__(self, audio_service: AudioService, parent: Optional[object] = None) -> None:
        super().__init__(audio_service, parent)
        self._editable = False
        self._selecting = False
        self._anchor_ms = 0
        self._active_selection_kind = "noise"
        self._min_selection_ms = 80
        self._trim_drag_mode: str | None = None
        self._trim_drag_anchor_ms = 0
        self._trim_drag_initial_region = (0, 0)
        self._trim_handle_hit_px = 12.0
        self._trim_min_region_ms = 120
        self._noise_region: tuple[int, int] | None = None
        self._trim_selection_region: tuple[int, int] | None = None

        self.noise_fill_color = QColor(46, 98, 214, 24)
        self.noise_start_color = QColor("#2e62d6")
        self.noise_end_color = QColor("#4ea4ff")

        self.trim_fill_color = QColor(217, 103, 43, 28)
        self.trim_start_color_alt = QColor("#d9672b")
        self.trim_end_color_alt = QColor("#f09a53")

    def load_file(
        self,
        file_path,
        duration_seconds: float = 0.0,
        trim_region: tuple[int, int] | None = None,
        noise_region: tuple[int, int] | None = None,
    ) -> None:
        super().load_file(file_path, duration_seconds, None)
        self._trim_selection_region = self._normalize_region(trim_region)
        self._noise_region = self._normalize_region(noise_region)
        self.update()

    def set_selection_editable(self, editable: bool) -> None:
        self._editable = editable
        self._update_cursor()
        self.update()

    def set_active_selection_kind(self, selection_kind: str) -> None:
        if selection_kind not in {"noise", "trim"}:
            return
        self._active_selection_kind = selection_kind
        self._update_cursor()
        self.update()

    def active_selection_kind(self) -> str:
        return self._active_selection_kind

    def set_noise_selection_region(self, selection_region: tuple[int, int] | None) -> None:
        self._noise_region = self._normalize_region(selection_region)
        self.update()

    def current_noise_selection_region(self) -> tuple[int, int] | None:
        return self._noise_region

    def clear_noise_selection(self) -> None:
        self._noise_region = None
        self.update()

    def set_trim_selection_region(self, selection_region: tuple[int, int] | None) -> None:
        self._trim_selection_region = self._normalize_region(selection_region)
        self.update()

    def current_trim_selection_region(self) -> tuple[int, int] | None:
        return self._trim_selection_region

    def clear_trim_selection(self) -> None:
        self._trim_selection_region = None
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._editable
            and self.duration_ms > 0
            and self.samples.size > 0
        ):
            if self._active_selection_kind == "trim" and self._trim_selection_region:
                drag_mode = self._trim_hit_test(event.position().x())
                if drag_mode is not None:
                    self._trim_drag_mode = drag_mode
                    self._trim_drag_anchor_ms = self._ms_from_x(event.position().x())
                    self._trim_drag_initial_region = self._trim_selection_region
                    if drag_mode == "move":
                        self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    event.accept()
                    return
            self._selecting = True
            self._anchor_ms = self._ms_from_x(event.position().x())
            self._set_region((self._anchor_ms, self._anchor_ms), allow_single_point=True)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._trim_drag_mode and self._trim_selection_region and self.duration_ms > 0:
            updated_region = self._trim_region_for_drag(event.position().x())
            if updated_region != self._trim_selection_region:
                self._trim_selection_region = updated_region
                self.trimSelectionChanged.emit(updated_region[0], updated_region[1])
                self.update()
            event.accept()
            return
        if self._selecting:
            current_ms = self._ms_from_x(event.position().x())
            self._set_region((self._anchor_ms, current_ms), allow_single_point=True)
            self.update()
            event.accept()
            return
        self._update_cursor(event.position().x())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._trim_drag_mode:
            self._trim_drag_mode = None
            self._update_cursor(event.position().x())
            event.accept()
            return
        if self._selecting:
            self._selecting = False
            region = self._normalize_region(self._current_region())
            self._set_region(region, emit_signal=True)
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
        if not self._editable or self.duration_ms <= 0 or self.samples.size == 0:
            return

        rect = self._waveform_rect()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        self._draw_region(
            painter,
            rect,
            self._trim_selection_region,
            self.trim_fill_color,
            self.trim_start_color_alt,
            self.trim_end_color_alt,
            "裁剪选区（橙色）",
            text_top=10,
        )
        self._draw_region(
            painter,
            rect,
            self._noise_region,
            self.noise_fill_color,
            self.noise_start_color,
            self.noise_end_color,
            "噪声样本（蓝色）",
            text_top=34,
        )

        active_text = "当前框选：噪声样本（蓝色）" if self._active_selection_kind == "noise" else "当前框选：裁剪范围（橙色）"
        painter.setPen(QPen(QColor("#163b45"), 1))
        painter.drawText(
            QRectF(rect.left() + 8, rect.bottom() - 28, rect.width() - 16, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            active_text,
        )

    def _draw_region(
        self,
        painter: QPainter,
        rect: QRectF,
        region: tuple[int, int] | None,
        fill_color: QColor,
        start_color: QColor,
        end_color: QColor,
        label: str,
        *,
        text_top: float,
    ) -> None:
        if region is None:
            return
        start_x, end_x = self._region_pixels(rect, region)
        painter.fillRect(
            QRectF(start_x, rect.top(), max(1.0, end_x - start_x), rect.height()),
            fill_color,
        )
        painter.setPen(QPen(start_color, 2.2))
        painter.drawLine(QPointF(start_x, rect.top()), QPointF(start_x, rect.bottom()))
        painter.setPen(QPen(end_color, 2.2))
        painter.drawLine(QPointF(end_x, rect.top()), QPointF(end_x, rect.bottom()))
        if region == self._trim_selection_region:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(start_color)
            painter.drawEllipse(QPointF(start_x, rect.center().y()), 5.5, 5.5)
            painter.setBrush(end_color)
            painter.drawEllipse(QPointF(end_x, rect.center().y()), 5.5, 5.5)
        painter.setPen(QPen(start_color.darker(110), 1))
        painter.drawText(
            QRectF(rect.left() + 8, rect.top() + text_top, rect.width() - 16, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            label,
        )

    def _set_region(
        self,
        selection_region: tuple[int, int] | None,
        *,
        allow_single_point: bool = False,
        emit_signal: bool = False,
    ) -> None:
        region = self._normalize_region(selection_region, allow_single_point=allow_single_point)
        if self._active_selection_kind == "noise":
            self._noise_region = region
            if emit_signal and region is not None:
                self.noiseSelectionChanged.emit(region[0], region[1])
            return
        self._trim_selection_region = region
        if emit_signal and region is not None:
            self.trimSelectionChanged.emit(region[0], region[1])

    def _current_region(self) -> tuple[int, int] | None:
        if self._active_selection_kind == "noise":
            return self._noise_region
        return self._trim_selection_region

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
        rect = self._waveform_rect()
        if rect.width() <= 0 or self.duration_ms <= 0:
            return 0
        ratio = (pos_x - rect.left()) / rect.width()
        ratio = max(0.0, min(1.0, ratio))
        return int(round(ratio * self.duration_ms))

    def _region_pixels(self, rect: QRectF, region: tuple[int, int]) -> tuple[float, float]:
        start_ms, end_ms = region
        start_x = rect.left() + rect.width() * (start_ms / max(1, self.duration_ms))
        end_x = rect.left() + rect.width() * (end_ms / max(1, self.duration_ms))
        return start_x, end_x

    def _update_cursor(self, pos_x: float | None = None) -> None:
        if not self._editable or self.samples.size == 0:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._trim_drag_mode == "move":
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if self._selecting:
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self._active_selection_kind == "trim" and self._trim_selection_region:
            hit = self._trim_hit_test(pos_x) if pos_x is not None else None
            if hit in {"start", "end"}:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                return
            if hit == "move":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
                return
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _waveform_rect(self) -> QRectF:
        return QRectF(self.rect().adjusted(12, 12, -12, -12))

    def _trim_hit_test(self, pos_x: float) -> str | None:
        if not self._trim_selection_region or self.duration_ms <= 0:
            return None
        rect = self._waveform_rect()
        start_x, end_x = self._region_pixels(rect, self._trim_selection_region)
        if abs(pos_x - start_x) <= self._trim_handle_hit_px:
            return "start"
        if abs(pos_x - end_x) <= self._trim_handle_hit_px:
            return "end"
        if start_x < pos_x < end_x:
            return "move"
        return None

    def _trim_region_for_drag(self, pos_x: float) -> tuple[int, int]:
        current_ms = self._ms_from_x(pos_x)
        start_ms, end_ms = self._trim_drag_initial_region
        min_span = max(self._trim_min_region_ms, self.audio_service.config.vad_min_speech_ms)

        if self._trim_drag_mode == "start":
            new_start = max(0, min(current_ms, end_ms - min_span))
            return new_start, end_ms
        if self._trim_drag_mode == "end":
            new_end = min(self.duration_ms, max(current_ms, start_ms + min_span))
            return start_ms, new_end
        if self._trim_drag_mode == "move":
            span = end_ms - start_ms
            delta = current_ms - self._trim_drag_anchor_ms
            new_start = max(0, min(start_ms + delta, self.duration_ms - span))
            return new_start, new_start + span
        return self._trim_selection_region or (0, self.duration_ms)
