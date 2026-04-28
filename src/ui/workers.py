from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from src.domain.models import AudioTask, NoiseProfile, TaskStatus
from src.services.audio_service import AudioService
from src.services.enhancement_service import EnhancementService


class ScanWorker(QThread):
    task_found = Signal(object)
    log = Signal(str)
    finished_scan = Signal()

    def __init__(self, input_paths: list[str], existing_paths: set[str], audio_service: AudioService) -> None:
        super().__init__()
        self.input_paths = [Path(path) for path in input_paths]
        self.existing_paths = existing_paths
        self.audio_service = audio_service

    def run(self) -> None:
        for path in self.input_paths:
            if path.is_dir():
                for child in path.rglob("*"):
                    self._handle_path(child)
            else:
                self._handle_path(path)
        self.finished_scan.emit()

    def _handle_path(self, path: Path) -> None:
        if not path.is_file():
            return
        resolved = str(path.resolve())
        if resolved in self.existing_paths:
            return
        if not self.audio_service.is_supported(path):
            return
        try:
            metadata = self.audio_service.inspect(path)
            task = AudioTask(source_path=resolved, file_name=path.name, metadata=metadata)
            self.existing_paths.add(resolved)
            self.task_found.emit(task)
        except Exception as exc:
            self.log.emit(f"跳过 {path.name}：{exc}")


class ProcessWorker(QThread):
    task_updated = Signal(object)
    log = Signal(str)
    progress = Signal(int, int)
    finished_processing = Signal()

    def __init__(
        self,
        tasks: list[AudioTask],
        stages: list[str],
        audio_service: AudioService,
        enhancement_service: EnhancementService,
        enhancement_enabled: bool,
        enhancement_engine: str,
    ) -> None:
        super().__init__()
        self.tasks = tasks
        self.stages = stages
        self.audio_service = audio_service
        self.enhancement_service = enhancement_service
        self.enhancement_enabled = enhancement_enabled
        self.enhancement_engine = enhancement_engine

    def run(self) -> None:
        total = len(self.tasks)
        for index, task in enumerate(self.tasks, start=1):
            try:
                task.clear_error()
                self._process_task(task)
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log.emit(f"{task.file_name} 处理失败：{exc}")
            self.task_updated.emit(task)
            self.progress.emit(index, total)
        self.finished_processing.emit()

    def _process_task(self, task: AudioTask) -> None:
        if "convert" in self.stages:
            self._ensure_converted(task)
        if "trim_only" in self.stages:
            self._ensure_trimmed(task, require_existing_source=True, overwrite_existing=True)
        elif "trim" in self.stages:
            self._ensure_trimmed(task)
        if task.status != TaskStatus.FAILED.value:
            task.set_status(TaskStatus.COMPLETED)

    @staticmethod
    def _output_filename(source_path: str) -> str:
        return f"{Path(source_path).stem}.wav"

    def _ensure_converted(self, task: AudioTask) -> None:
        existing_converted = Path(task.converted_path) if task.converted_path else None
        if existing_converted and existing_converted.exists():
            if self.enhancement_enabled:
                existing_enhanced = Path(task.enhanced_path) if task.enhanced_path else None
                if existing_enhanced and existing_enhanced.exists():
                    if not task.base_converted_path:
                        task.base_converted_path = str(existing_enhanced)
                    task.converted_path = str(existing_enhanced)
                    task.metadata = self.audio_service.inspect(existing_enhanced)
                    return

                task.set_status(TaskStatus.CONVERTING)
                self.task_updated.emit(task)
                temp_output = self.audio_service.temp_wav_path(Path(task.source_path), "enhance_tmp")
                try:
                    self.enhancement_service.enhance(existing_converted, temp_output, self.enhancement_engine)
                    shutil.copyfile(temp_output, existing_converted)
                finally:
                    if temp_output.exists():
                        temp_output.unlink(missing_ok=True)
                task.base_converted_path = str(existing_converted)
                task.enhanced_path = str(existing_converted)
                task.denoised_path = ""
                task.converted_path = str(existing_converted)
                task.metadata = self.audio_service.inspect(existing_converted)
                task.set_status(TaskStatus.CONVERTED)
                engine_name = self.enhancement_service.engine_display_name(self.enhancement_engine)
                self.log.emit(f"{task.file_name} 已补做音频增强：{engine_name}")
            return

        task.set_status(TaskStatus.CONVERTING)
        self.task_updated.emit(task)
        output_path = self.audio_service.config.converted_dir / self._output_filename(task.source_path)
        metadata = None

        if self.enhancement_enabled:
            temp_converted = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_convert_tmp")
            try:
                self.audio_service.convert_to_standard(Path(task.source_path), temp_converted)
                self.enhancement_service.enhance(temp_converted, output_path, self.enhancement_engine)
            finally:
                temp_converted.unlink(missing_ok=True)
            metadata = self.audio_service.inspect(output_path)
            task.enhanced_path = str(output_path)
            engine_name = self.enhancement_service.engine_display_name(self.enhancement_engine)
            self.log.emit(f"{task.file_name} 已应用音频增强：{engine_name}")
        else:
            task.enhanced_path = ""
            metadata = self.audio_service.convert_to_standard(Path(task.source_path), output_path)

        task.base_converted_path = str(output_path)
        task.denoised_path = ""
        task.converted_path = str(output_path)
        task.metadata = metadata
        task.set_status(TaskStatus.CONVERTED)
        self.log.emit(f"{task.file_name} 已转换为标准 WAV")

    def _ensure_trimmed(
        self,
        task: AudioTask,
        *,
        require_existing_source: bool = False,
        overwrite_existing: bool = False,
    ) -> None:
        if not overwrite_existing and task.trimmed_path and Path(task.trimmed_path).exists():
            return

        trim_source = self._resolve_trim_source(task, require_existing_source=require_existing_source)
        task.set_status(TaskStatus.TRIMMING)
        self.task_updated.emit(task)
        start_ms, end_ms = self.audio_service.detect_voice_region(trim_source)
        duration_seconds = task.metadata.duration_seconds
        if duration_seconds <= 0:
            duration_seconds = self.audio_service.inspect(trim_source).duration_seconds
        if end_ms <= start_ms:
            start_ms, end_ms = 0, int(duration_seconds * 1000)
        output_path = self.audio_service.config.trimmed_dir / self._output_filename(task.source_path)
        self.audio_service.trim_audio(trim_source, output_path, start_ms, end_ms)
        task.trimmed_path = str(output_path)
        task.trim_start_ms = start_ms
        task.trim_end_ms = end_ms
        task.set_status(TaskStatus.TRIMMED)
        if require_existing_source:
            self.log.emit(f"{task.file_name} 已按当前结果源完成智能裁剪")
        else:
            self.log.emit(f"{task.file_name} 已完成智能裁剪")

    def _resolve_trim_source(self, task: AudioTask, *, require_existing_source: bool) -> Path:
        if task.converted_path:
            converted_path = Path(task.converted_path)
            if converted_path.exists():
                return converted_path

        if task.denoised_path:
            denoised_path = Path(task.denoised_path)
            if denoised_path.exists():
                task.converted_path = str(denoised_path)
                return denoised_path

        if require_existing_source:
            raise RuntimeError("缺少可裁剪的结果音频，请先执行转换或批量降噪。")

        self._ensure_converted(task)
        if task.converted_path:
            converted_path = Path(task.converted_path)
            if converted_path.exists():
                return converted_path
        raise RuntimeError("当前任务缺少可裁剪的转换后音频。")


class NoiseReductionWorker(QThread):
    task_updated = Signal(object)
    log = Signal(str)
    progress = Signal(int, int)
    finished_processing = Signal()

    def __init__(
        self,
        tasks: list[AudioTask],
        noise_profile: NoiseProfile,
        audio_service: AudioService,
    ) -> None:
        super().__init__()
        self.tasks = tasks
        self.noise_profile = noise_profile
        self.audio_service = audio_service

    @staticmethod
    def _output_filename(source_path: str) -> str:
        return f"{Path(source_path).stem}.wav"

    def run(self) -> None:
        total = len(self.tasks)
        for index, task in enumerate(self.tasks, start=1):
            try:
                task.clear_error()
                self._reduce_noise(task)
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log.emit(f"{task.file_name} 降噪失败：{exc}")
            self.task_updated.emit(task)
            self.progress.emit(index, total)
        self.finished_processing.emit()

    def _reduce_noise(self, task: AudioTask) -> None:
        source_path = Path(task.base_converted_path or task.converted_path)
        if not source_path.exists():
            raise RuntimeError("缺少可用于降噪的转换后音频。")

        task.set_status(TaskStatus.CONVERTING)
        self.task_updated.emit(task)

        output_path = self.audio_service.config.denoised_dir / self._output_filename(task.source_path)
        metadata = self.audio_service.reduce_noise(source_path, output_path, self.noise_profile)
        task.denoised_path = str(output_path)
        task.converted_path = str(output_path)
        task.metadata = metadata
        task.trimmed_path = ""
        task.trim_start_ms = 0
        task.trim_end_ms = 0
        task.set_status(TaskStatus.CONVERTED)
        self.log.emit(f"{task.file_name} 已应用批量降噪")
