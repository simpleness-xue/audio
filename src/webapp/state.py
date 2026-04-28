from __future__ import annotations

import os
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from src.domain.models import AppConfig, AudioTask, NoiseProfile, TaskStatus
from src.services.audio_service import AudioService
from src.services.excel_mapping_service import ExcelMappingService, SUPPORTED_WORKBOOK_EXTENSIONS
from src.services.export_service import ExportService
from src.services.trim_sample_service import TrimSampleService


MODE_NOTES = {
    "source": "当前页面会滚动展示当前任务列表中的全部原始音频波形，可在这里先查看智能裁剪结果，再手动拖动范围做微调。",
    "converted": "当前页面会滚动展示当前任务列表中的全部转换后音频波形。蓝色选区用于提取噪声样本与降噪，橙色选区用于自由裁剪；顶部还可直接对当前列表执行音量增幅。",
    "trimmed": "当前页面会滚动展示当前任务列表中的全部裁剪后音频波形，可集中复核结果并试听。",
}

MODE_TITLES = {
    "source": "原始格式波形总览",
    "converted": "转换后波形总览",
    "trimmed": "裁剪后波形总览",
}

GAIN_MODE_LABELS = {
    "fixed": "普通增幅",
    "loudnorm": "智能增幅",
    "dynaudnorm": "均衡增幅",
}

QA_TEMPLATE_DIRNAME = "QA模板"
QA_TEMPLATE_ALT_DIRNAME = "qa_templates"
QA_TEMPLATE_PRIORITY = (
    ("通用", 0),
    ("法律", 1),
    ("国际物流", 2),
    ("生产制造", 3),
)


class WebAppState:
    def __init__(self, config: AppConfig, logger) -> None:
        self.config = config
        self.logger = logger
        self.audio_service = AudioService(config)
        self.trim_sample_service = TrimSampleService(config, self.audio_service, logger)
        self.excel_mapping_service = ExcelMappingService()
        self.export_service = ExportService()

        self._lock = threading.RLock()
        self.tasks: dict[str, AudioTask] = {}
        self.task_order: list[str] = []
        self.current_task_id = ""
        self.noise_profile: Optional[NoiseProfile] = None
        self.smart_trim_preview_ranges: dict[str, tuple[int, int]] = {}

        self.status_text = "准备就绪"
        self.progress_current = 0
        self.progress_total = 0
        self.busy_kind = ""
        self.revision = 0

        self.scan_thread: Optional[threading.Thread] = None
        self.process_thread: Optional[threading.Thread] = None
        self.noise_thread: Optional[threading.Thread] = None
        self.excel_thread: Optional[threading.Thread] = None

        self.excel_source_path = ""
        self.qa_template_options = self._load_builtin_qa_template_options()
        self.selected_qa_template_key = self._default_qa_template_key()
        self.excel_qa_template_path = self._resolve_selected_qa_template_path(self.selected_qa_template_key)
        self.excel_import_template_path = self._resolve_builtin_excel_template_path("import_script_template.xlsx")
        self.excel_result: Optional[dict[str, Any]] = None

        self.logs: deque[dict[str, str]] = deque(maxlen=600)
        self.log_message("程序已启动。")
        if self.config.ffmpeg_path:
            self.log_message(f"FFmpeg：{self.config.ffmpeg_path}")
        else:
            self.log_message("FFmpeg：未检测到")
        if self.config.rnnoise_model_path:
            self.log_message(f"轻量降噪模型：{self.config.rnnoise_model_path}")
        else:
            self.log_message("轻量降噪模型：未检测到，将自动使用 FFmpeg 兼容模式")
        if self.config.deepfilter_model_dir:
            self.log_message(f"DeepFilterNet 模型：{self.config.deepfilter_model_dir}")
        else:
            self.log_message("DeepFilterNet 模型：未检测到")
        if self.config.fsmn_vad_model_dir:
            self.log_message(f"FSMN VAD 模型：{self.config.fsmn_vad_model_dir}")
        else:
            self.log_message(
                "FSMN VAD 模型：未检测到本地目录。请放置 damo/speech_fsmn_vad_zh-cn-8k-common-onnx 到 models 目录；"
                "若需在线拉取，请设置 FUNASR_ALLOW_ONLINE_MODEL=1。"
            )
        if self.config.sensevoice_model_dir:
            self.log_message(f"SenseVoice 模型：{self.config.sensevoice_model_dir}")
        else:
            self.log_message(
                "SenseVoice 模型：未检测到本地目录。请放置 iic/SenseVoiceSmall 到 models 目录；"
                "若需在线拉取，请确保机器可访问 ModelScope。"
            )
        self.log_message(f"裁剪样本集目录：{self.config.trim_sample_dir}")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._refresh_final_output_paths_locked()
            return {
                "revision": self.revision,
                "status_text": self.status_text,
                "progress_current": self.progress_current,
                "progress_total": self.progress_total,
                "busy": self._is_any_worker_running_locked(),
                "scan_busy": self._is_thread_running(self.scan_thread),
                "process_busy": self._is_thread_running(self.process_thread),
                "noise_busy": self._is_thread_running(self.noise_thread),
                "excel_busy": self._is_thread_running(self.excel_thread),
                "busy_kind": self.busy_kind,
                "trim_lead_ms": self.config.trim_lead_ms,
                "trim_tail_ms": self.config.trim_tail_ms,
                "trim_detection_mode": self.config.trim_detection_mode,
                "trim_model_precision": self.config.trim_model_precision,
                "trim_sample_guided_enabled": self.config.trim_sample_guided_enabled,
                "trim_sample_status": self.trim_sample_status(load_profile=False),
                "silence_lead_ms": self.config.silence_lead_ms,
                "silence_tail_ms": self.config.silence_tail_ms,
                "silence_insert_ms": self.config.silence_insert_ms,
                "output_dir": str(self.config.output_dir),
                "counts": self._count_summary_locked(),
                "tasks": [
                    self._task_payload_locked(self.tasks[task_id])
                    for task_id in self.task_order
                    if task_id in self.tasks
                ],
                "current_task_id": self.current_task_id,
                "noise_profile": self._noise_profile_payload_locked(),
                "excel": self._excel_payload_locked(),
                "logs": list(self.logs)[-120:],
            }

    def log_message(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        entry = {"time": timestamp, "message": message}
        with self._lock:
            self.logs.append(entry)
        self.logger.info(message)

    def set_trim_margins(
        self,
        lead_ms: int,
        tail_ms: int,
        detection_mode: Optional[str] = None,
        trim_model_precision: Optional[str] = None,
        trim_sample_guided_enabled: Optional[bool] = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.config.trim_lead_ms = max(0, int(lead_ms))
            self.config.trim_tail_ms = max(0, int(tail_ms))
            if trim_sample_guided_enabled is not None:
                self.config.trim_sample_guided_enabled = bool(trim_sample_guided_enabled)
            if trim_model_precision is not None:
                self.config.trim_model_precision = AudioService.normalize_trim_model_precision(trim_model_precision)
                self.config.trim_detection_mode = "speech" if self.config.trim_model_precision == "high" else "sound"
            elif detection_mode is not None:
                self.config.trim_detection_mode = AudioService.normalize_trim_detection_mode(detection_mode)
                self.config.trim_model_precision = (
                    "high" if self.config.trim_detection_mode == "speech" else "normal"
                )
            self.config.save_runtime_settings()
            self._bump_revision_locked()
            return {
                "trim_lead_ms": self.config.trim_lead_ms,
                "trim_tail_ms": self.config.trim_tail_ms,
                "trim_detection_mode": self.config.trim_detection_mode,
                "trim_model_precision": self.config.trim_model_precision,
                "trim_sample_guided_enabled": self.config.trim_sample_guided_enabled,
                "trim_sample_status": self.trim_sample_status(load_profile=False),
            }

    def set_silence_padding(self, lead_ms: int, tail_ms: int, insert_ms: int) -> dict[str, int]:
        with self._lock:
            self.config.silence_lead_ms = max(0, int(lead_ms))
            self.config.silence_tail_ms = max(0, int(tail_ms))
            self.config.silence_insert_ms = max(0, int(insert_ms))
            self.config.save_runtime_settings()
            self._bump_revision_locked()
            return {
                "silence_lead_ms": self.config.silence_lead_ms,
                "silence_tail_ms": self.config.silence_tail_ms,
                "silence_insert_ms": self.config.silence_insert_ms,
            }

    def set_output_dir(self, directory: str) -> str:
        base = Path(directory).expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.config.output_dir = base
            self.config.converted_dir = base / "处理后结果"
            self.config.denoised_dir = self.config.converted_dir
            self.config.gain_dir = self.config.converted_dir
            self.config.trimmed_dir = self.config.converted_dir
            self.config.reports_dir = base / "导出结果"
            for target in {
                self.config.output_dir,
                self.config.converted_dir,
                self.config.denoised_dir,
                self.config.gain_dir,
                self.config.trimmed_dir,
                self.config.reports_dir,
            }:
                target.mkdir(parents=True, exist_ok=True)
            self.config.save_runtime_settings()
            self._refresh_final_output_paths_locked()
            self._bump_revision_locked()
        self.log_message(f"输出目录已设置：{base}")
        return str(base)

    def set_excel_paths(
        self,
        *,
        source_path: Optional[str] = None,
        qa_template_key: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            changed = False
            if source_path is not None:
                normalized_source_path = self._normalize_optional_file_path(source_path)
                if self.excel_source_path != normalized_source_path:
                    self.excel_source_path = normalized_source_path
                    changed = True
            if qa_template_key is not None:
                selected_key = str(qa_template_key or "").strip()
                if not selected_key:
                    selected_key = self._default_qa_template_key()
                if selected_key and not any(option["key"] == selected_key for option in self.qa_template_options):
                    raise RuntimeError(f"无效的 QA 模板版本：{selected_key}")
                if self.selected_qa_template_key != selected_key:
                    self.selected_qa_template_key = selected_key
                    self.excel_qa_template_path = self._resolve_selected_qa_template_path(self.selected_qa_template_key)
                    changed = True
            if changed:
                self.excel_result = None
            self._bump_revision_locked()
            return self._excel_payload_locked()

    def start_excel_mapping(self) -> None:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("\u5f53\u524d\u5df2\u6709\u4efb\u52a1\u5904\u7406\u4e2d\uff0c\u8bf7\u7a0d\u540e\u518d\u8bd5\u3002")
            if not self.excel_source_path:
                raise RuntimeError("\u8bf7\u5148\u9009\u62e9\u6e90\u8bdd\u672f Excel \u5de5\u4f5c\u7c3f\u3002")
            if not self.excel_qa_template_path:
                raise RuntimeError("\u7cfb\u7edf\u5185\u7f6e QA \u6a21\u677f\u7f3a\u5931\uff0c\u8bf7\u68c0\u67e5\u5b89\u88c5\u5305\u3002")
            if not self.excel_import_template_path:
                raise RuntimeError("\u7cfb\u7edf\u5185\u7f6e\u5bfc\u5165\u8bdd\u672f\u6a21\u677f\u7f3a\u5931\uff0c\u8bf7\u68c0\u67e5\u5b89\u88c5\u5305\u3002")

            self.status_text = "\u8bdd\u672f Excel \u56de\u586b\u4e2d"
            self.progress_current = 0
            self.progress_total = 1
            self.busy_kind = "excel"
            self.excel_result = None
            self._bump_revision_locked()
            self.excel_thread = threading.Thread(
                target=self._excel_mapping_worker,
                name="excel-mapping-worker",
                daemon=True,
            )
            self.excel_thread.start()

    def _excel_mapping_worker(self) -> None:
        try:
            qa_template_label = self._selected_qa_template_label()
            result = self.excel_mapping_service.process(
                Path(self.excel_source_path),
                Path(self.excel_qa_template_path),
                Path(self.excel_import_template_path),
                self.config.reports_dir,
                qa_template_label=qa_template_label,
            )
            with self._lock:
                self.excel_result = result
                self.status_text = "\u8bdd\u672f Excel \u56de\u586b\u5b8c\u6210"
                self.progress_current = 1
                self.progress_total = 1
                self.busy_kind = ""
                self.excel_thread = None
                self._bump_revision_locked()
            self.log_message(
                "\u8bdd\u672f Excel \u56de\u586b\u5b8c\u6210\uff1aQA\u6a21\u677f={label}\uff0cQA={qa}\uff0c\u5bfc\u5165\u6a21\u677f={tpl}\uff0c\u7ed3\u675f\u8bed\u63d0\u793a={warnings}\u6761".format(
                    label=qa_template_label or "-",
                    qa=result.get("qa_output_path", ""),
                    tpl=result.get("import_output_path", ""),
                    warnings=len(result.get("ending_phrase_warnings") or []),
                )
            )
        except Exception as exc:
            with self._lock:
                self.status_text = "\u8bdd\u672f Excel \u56de\u586b\u5931\u8d25"
                self.progress_current = 0
                self.progress_total = 0
                self.busy_kind = ""
                self.excel_thread = None
                self._bump_revision_locked()
            self.log_message(f"\u8bdd\u672f Excel \u56de\u586b\u5931\u8d25\uff1a{exc}")

    def open_output_dir(self) -> None:
        output_dir = str(self.config.output_dir)
        if os.name == "nt":
            os.startfile(output_dir)  # type: ignore[attr-defined]
            return
        raise RuntimeError("当前系统暂不支持直接打开输出目录。")

    def start_scan(self, paths: list[str]) -> None:
        normalized = [str(Path(path).expanduser().resolve()) for path in paths if str(path).strip()]
        if not normalized:
            raise RuntimeError("没有可扫描的路径。")
        with self._lock:
            if self._is_thread_running(self.scan_thread):
                raise RuntimeError("当前正在扫描，请稍后再试。")
            self.status_text = "扫描中"
            self.progress_current = 0
            self.progress_total = 0
            self.busy_kind = "scan"
            self._bump_revision_locked()
            self.scan_thread = threading.Thread(
                target=self._scan_worker,
                args=(normalized,),
                name="audio-scan-worker",
                daemon=True,
            )
            self.scan_thread.start()

    def remove_tasks(self, task_ids: list[str]) -> None:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前有任务处理中，暂时不能移除。")
            removed_ids = [task_id for task_id in task_ids if task_id in self.tasks]
            if not removed_ids:
                return
            if self.noise_profile and self.noise_profile.source_task_id in removed_ids:
                self.noise_profile = None
            for task_id in removed_ids:
                self.tasks.pop(task_id, None)
                self.smart_trim_preview_ranges.pop(task_id, None)
                if task_id in self.task_order:
                    self.task_order.remove(task_id)
            if self.current_task_id in removed_ids:
                self.current_task_id = self.task_order[0] if self.task_order else ""
            self._refresh_final_output_paths_locked()
            self._bump_revision_locked()

    def clear_all_tasks(self) -> None:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前有任务处理中，暂时不能清空。")
            self.tasks.clear()
            self.task_order.clear()
            self.current_task_id = ""
            self.noise_profile = None
            self.smart_trim_preview_ranges.clear()
            self._refresh_final_output_paths_locked()
            self._bump_revision_locked()

    def retry_failed(self) -> None:
        with self._lock:
            failed_ids = [
                task.task_id
                for task in self.tasks.values()
                if task.status == TaskStatus.FAILED.value
            ]
        self.start_processing("trim", failed_ids)

    def export_results(self, output_path: Path) -> Path:
        with self._lock:
            self._refresh_final_output_paths_locked()
            tasks = [self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks]
        if not tasks:
            raise RuntimeError("当前没有可导出的结果。")
        self.export_service.export_results(tasks, output_path)
        self.log_message(f"结果已导出：{output_path}")
        return output_path

    def extract_noise_profile(self, task_id: str, start_ms: int, end_ms: int) -> dict[str, Any]:
        task = self._require_task(task_id)
        if not task.converted_path or not Path(task.converted_path).exists():
            raise RuntimeError("当前任务缺少转换后音频，请先执行转换。")
        profile = self.audio_service.extract_noise_profile(
            Path(task.converted_path),
            int(start_ms),
            int(end_ms),
            source_task_id=task.task_id,
        )
        with self._lock:
            self.noise_profile = profile
            self._bump_revision_locked()
        self.log_message(f"{task.file_name} 已提取噪声特征：{start_ms} ms - {end_ms} ms")
        return self._noise_profile_payload_locked() or {}

    def start_noise_reduction_current(self, task_id: str, start_ms: int, end_ms: int) -> None:
        task = self._require_task(task_id)
        self.extract_noise_profile(task_id, start_ms, end_ms)
        self._start_noise_reduction([task], status_text="当前音频降噪中")

    def start_smart_noise_reduction_current(self, task_id: str) -> None:
        task = self._require_task(task_id)
        if not task.converted_path or not Path(task.converted_path).exists():
            raise RuntimeError("当前任务缺少转换后音频，请先执行转换。")
        self._start_smart_noise_reduction([task], status_text="当前音频智能降噪中")

    def start_smart_noise_reduction_batch(self, task_ids: list[str]) -> None:
        tasks = [
            self.tasks[task_id]
            for task_id in task_ids
            if task_id in self.tasks
            and self.tasks[task_id].converted_path
            and Path(self.tasks[task_id].converted_path).exists()
        ]
        if not tasks:
            raise RuntimeError("当前没有可用于批量智能降噪的转换后音频。")
        conflicts = self._output_name_conflicts_for_tasks(tasks)
        if conflicts:
            raise RuntimeError(self._format_output_conflict_message(conflicts))
        self._start_smart_noise_reduction(tasks, status_text="批量智能降噪中")

    def start_noise_reduction_batch(self, task_ids: list[str]) -> None:
        with self._lock:
            if self.noise_profile is None:
                raise RuntimeError("请先提取一段纯噪声作为降噪样本。")
        tasks = [
            self.tasks[task_id]
            for task_id in task_ids
            if task_id in self.tasks
            and self.tasks[task_id].converted_path
            and Path(self.tasks[task_id].converted_path).exists()
        ]
        if not tasks:
            raise RuntimeError("当前没有可用于批量降噪的转换后音频。")
        conflicts = self._output_name_conflicts_for_tasks(tasks)
        if conflicts:
            raise RuntimeError(self._format_output_conflict_message(conflicts))
        self._start_noise_reduction(tasks, status_text="批量降噪中")

    def start_gain_current(self, task_id: str, options: dict[str, Any]) -> None:
        task = self._require_task(task_id)
        if not task.converted_path or not Path(task.converted_path).exists():
            raise RuntimeError("当前任务缺少可增幅的转换后音频，请先执行转换。")
        self._start_gain_processing([task], self._normalize_gain_options(options), status_text="当前音频增幅中")

    def start_gain_batch(self, task_ids: list[str], options: dict[str, Any]) -> None:
        tasks = [
            self.tasks[task_id]
            for task_id in task_ids
            if task_id in self.tasks
            and self.tasks[task_id].converted_path
            and Path(self.tasks[task_id].converted_path).exists()
        ]
        if not tasks:
            raise RuntimeError("当前没有可用于批量增幅的转换后音频。")
        conflicts = self._output_name_conflicts_for_tasks(tasks)
        if conflicts:
            raise RuntimeError(self._format_output_conflict_message(conflicts))
        self._start_gain_processing(tasks, self._normalize_gain_options(options), status_text="批量音量增幅中")

    def apply_manual_trim(self, task_id: str, start_ms: int, end_ms: int) -> dict[str, Any]:
        task = self._require_task(task_id)
        self._apply_trim_to_task(task, int(start_ms), int(end_ms))
        self.log_message(f"{task.file_name} 已按手动范围重新裁剪：{start_ms} ms - {end_ms} ms")
        with self._lock:
            self._bump_revision_locked()
            return self._task_payload_locked(task)

    def save_current_trim_label(
        self,
        task_id: str,
        start_ms: int,
        end_ms: int,
        *,
        label_source: str = "manual_confirmed",
        note: str = "",
        mode: str = "",
    ) -> dict[str, Any]:
        self._require_high_precision_for_trim_samples()
        task = self._require_task(task_id)
        source_path = self._resolve_trim_sample_source(task, mode)
        result = self.trim_sample_service.save_trim_label(
            source_path,
            int(start_ms),
            int(end_ms),
            label_source=self._normalize_trim_label_source(label_source),
            trim_model_precision=self.config.trim_model_precision,
            note=str(note or ""),
        )
        self.log_message(
            f"{task.file_name} 已保存裁剪样本：正样本 {result.get('positive_saved', 0)}，"
            f"负样本 {result.get('negative_saved', 0)}"
        )
        with self._lock:
            self._bump_revision_locked()
        return result

    def save_no_speech_trim_label(
        self,
        task_id: str,
        *,
        label_source: str = "manual_confirmed",
        note: str = "",
        mode: str = "",
    ) -> dict[str, Any]:
        self._require_high_precision_for_trim_samples()
        task = self._require_task(task_id)
        source_path = self._resolve_trim_sample_source(task, mode)
        result = self.trim_sample_service.save_no_speech_label(
            source_path,
            label_source=self._normalize_trim_label_source(label_source),
            trim_model_precision=self.config.trim_model_precision,
            note=str(note or ""),
        )
        self.log_message(f"{task.file_name} 已标记为无有效人声，保存负样本 {result.get('negative_saved', 0)}")
        with self._lock:
            self._bump_revision_locked()
        return result

    def reload_trim_samples(self) -> dict[str, Any]:
        result = self.trim_sample_service.reload()
        self.log_message(
            f"裁剪样本集已重载：正样本 {result.get('positive_count', 0)}，"
            f"负样本 {result.get('negative_count', 0)}，状态 {result.get('cache_status', '')}"
        )
        with self._lock:
            self._bump_revision_locked()
        return result

    def list_trim_samples(self) -> dict[str, Any]:
        return self.trim_sample_service.list_samples()

    def remove_trim_samples(self, sample_ids: list[str]) -> dict[str, Any]:
        result = self.trim_sample_service.remove_samples(sample_ids)
        self.log_message(
            f"已移除裁剪样本 {result.get('removed_count', 0)} 条，"
            f"删除样本文件 {result.get('deleted_file_count', 0)} 个。"
        )
        with self._lock:
            self._bump_revision_locked()
        return result

    def trim_sample_status(self, *, load_profile: bool = False) -> dict[str, Any]:
        return self.trim_sample_service.status(
            precision=AudioService.normalize_trim_model_precision(self.config.trim_model_precision),
            build_profile=load_profile,
        )

    def apply_silence_padding(self, task_id: str, before_ms: int, after_ms: int) -> dict[str, Any]:
        task = self._require_task(task_id)
        self._apply_silence_to_task(task, int(before_ms), int(after_ms))
        self.log_message(f"{task.file_name} 已补空白：段前 {before_ms} ms，段后 {after_ms} ms")
        with self._lock:
            self._bump_revision_locked()
            return self._task_payload_locked(task)

    def apply_insert_silence(self, task_id: str, position_ms: int, duration_ms: int) -> dict[str, Any]:
        task = self._require_task(task_id)
        self._insert_silence_into_task(task, int(position_ms), int(duration_ms))
        self.log_message(f"{task.file_name} 已在 {position_ms} ms 位置插入空白 {duration_ms} ms")
        with self._lock:
            self._bump_revision_locked()
            return self._task_payload_locked(task)

    def apply_delete_segment(self, task_id: str, start_ms: int, end_ms: int) -> dict[str, Any]:
        task = self._require_task(task_id)
        self._delete_segment_from_task(task, int(start_ms), int(end_ms))
        self.log_message(f"{task.file_name} 已删除片段：{start_ms} ms - {end_ms} ms")
        with self._lock:
            self._bump_revision_locked()
            return self._task_payload_locked(task)

    def start_manual_trim_batch(self, items: list[dict[str, Any]]) -> None:
        if not items:
            raise RuntimeError("当前没有可批量应用的裁剪选区。")
        payload: list[tuple[AudioTask, int, int]] = []
        for item in items:
            task_id = str(item.get("task_id") or "").strip()
            task = self._require_task(task_id)
            payload.append((task, int(item.get("start_ms", 0)), int(item.get("end_ms", 0))))
        conflicts = self._output_name_conflicts_for_tasks([task for task, _start, _end in payload])
        if conflicts:
            raise RuntimeError(self._format_output_conflict_message(conflicts))

        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前已有任务处理中，请稍后。")
            self.status_text = "批量裁剪中"
            self.progress_current = 0
            self.progress_total = len(payload)
            self.busy_kind = "trim-batch"
            self.smart_trim_preview_ranges.clear()
            self._bump_revision_locked()
            self.process_thread = threading.Thread(
                target=self._manual_trim_batch_worker,
                args=(payload,),
                name="audio-manual-trim-worker",
                daemon=True,
            )
            self.process_thread.start()

    def clear_smart_trim_preview(self) -> dict[str, int]:
        with self._lock:
            cleared = len(self.smart_trim_preview_ranges)
            self.smart_trim_preview_ranges.clear()
            self._bump_revision_locked()
        return {"cleared_count": cleared}

    def preview_smart_trim_batch(self, task_ids: list[str], *, replace_existing: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前已有任务处理中，请稍后再试。")
            normalized_ids = [task_id for task_id in task_ids if task_id in self.tasks]
            tasks = (
                [self.tasks[task_id] for task_id in normalized_ids]
                if normalized_ids
                else [self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks]
            )

        if not tasks:
            raise RuntimeError("当前没有可预览的转换后音频任务。")

        previewed: list[dict[str, Any]] = []
        preview_ranges: dict[str, tuple[int, int]] = {}
        skipped: list[str] = []
        for task in tasks:
            try:
                trim_source = self._resolve_trim_source(task, require_existing_source=True)
                sample_profile = self._trim_sample_profile_for_detection()
                start_ms, end_ms = self.audio_service.detect_voice_region(trim_source, sample_profile=sample_profile)
                preview_ranges[task.task_id] = (int(start_ms), int(end_ms))
                previewed.append(
                    {
                        "task_id": task.task_id,
                        "task_name": task.file_name,
                        "start_ms": int(start_ms),
                        "end_ms": int(end_ms),
                    }
                )
            except Exception as exc:
                skipped.append(f"{task.file_name}: {exc}")

        with self._lock:
            if replace_existing:
                self.smart_trim_preview_ranges = preview_ranges
            else:
                merged = dict(self.smart_trim_preview_ranges)
                merged.update(preview_ranges)
                self.smart_trim_preview_ranges = merged
            self._bump_revision_locked()

        self.log_message(f"已生成 {len(previewed)} 条智能裁剪预览范围。")
        if skipped:
            self.log_message(f"有 {len(skipped)} 条任务未能生成预览范围。")
        return {
            "previewed_count": len(previewed),
            "items": previewed,
            "skipped": skipped,
        }

    def overview_payload(self, mode: str) -> dict[str, Any]:
        mode = mode.strip().lower()
        if mode not in MODE_TITLES:
            raise RuntimeError(f"不支持的波形模式：{mode}")

        items: list[dict[str, Any]] = []
        skipped: list[str] = []
        reference_duration_ms = 0
        with self._lock:
            task_ids = list(self.task_order)
            noise_profile_info = self._noise_profile_payload_locked() if mode == "converted" else None
            smart_trim_preview_ranges = dict(self.smart_trim_preview_ranges) if mode == "converted" else {}
            trim_model_precision = self.config.trim_model_precision
            trim_sample_status = self.trim_sample_status(load_profile=False)

        for index, task_id in enumerate(task_ids, start=1):
            task = self.tasks.get(task_id)
            if task is None:
                continue
            display_path = self._mode_path(task, mode)
            if display_path is None:
                continue
            if not display_path.exists():
                skipped.append(f"{task.file_name}：文件不存在")
                continue
            try:
                duration_seconds = self._resolve_waveform_duration(task, mode, display_path)
            except Exception as exc:
                skipped.append(f"{task.file_name}：{exc}")
                continue
            duration_ms = max(0, int(round(duration_seconds * 1000)))
            reference_duration_ms = max(reference_duration_ms, duration_ms)

            trim_region = None
            if mode == "converted":
                preview_region = smart_trim_preview_ranges.get(task.task_id)
                if preview_region and preview_region[1] > preview_region[0]:
                    trim_region = preview_region
            elif mode != "trimmed" and task.trim_end_ms > task.trim_start_ms:
                trim_region = (task.trim_start_ms, task.trim_end_ms)

            items.append(
                {
                    "index": index,
                    "task_id": task.task_id,
                    "task_name": task.file_name,
                    "display_path": str(display_path),
                    "format_text": task.metadata.file_format or display_path.suffix.replace(".", "").upper(),
                    "duration_seconds": duration_seconds,
                    "duration_ms": duration_ms,
                    "trim_region": trim_region,
                    "trim_selection_region": trim_region if mode == "converted" else None,
                    "noise_selection_region": self._noise_selection_for_task(task, mode),
                    "allow_manual_trim": mode == "source" and trim_region is not None,
                    "allow_trim_selection": mode == "converted",
                    "allow_trim_label": (
                        AudioService.normalize_trim_model_precision(trim_model_precision) == "high"
                        and mode in {"source", "converted"}
                    ),
                    "allow_noise_profile": mode == "converted",
                    "is_noise_profile_source": bool(
                        mode == "converted"
                        and self.noise_profile is not None
                        and self.noise_profile.source_task_id == task.task_id
                    ),
                    "current_source_kind": self._converted_source_kind(task) if mode == "converted" else "",
                }
            )

        return {
            "mode": mode,
            "title": MODE_TITLES[mode],
            "note": MODE_NOTES[mode],
            "count": len(items),
            "items": items,
            "skipped": skipped,
            "noise_profile": noise_profile_info,
            "trim_model_precision": trim_model_precision,
            "trim_sample_status": trim_sample_status,
            "reference_duration_ms": reference_duration_ms,
        }

    def waveform_payload(self, task_id: str, mode: str) -> dict[str, Any]:
        task = self._require_task(task_id)
        mode = mode.strip().lower()
        display_path = self._mode_path(task, mode)
        if display_path is None or not display_path.exists():
            raise RuntimeError("当前模式下没有可用音频。")
        duration_seconds = self._resolve_waveform_duration(task, mode, display_path)
        points = self.audio_service.waveform_points(display_path, self.config.preview_points)
        preview_trim_region = None
        if mode == "converted":
            with self._lock:
                preview_trim_region = self.smart_trim_preview_ranges.get(task.task_id)
            if preview_trim_region and preview_trim_region[1] <= preview_trim_region[0]:
                preview_trim_region = None
        return {
            "task_id": task.task_id,
            "mode": mode,
            "duration_ms": int(duration_seconds * 1000),
            "points": points.astype(float).tolist(),
            "display_path": str(display_path),
            "audio_url_version": int(display_path.stat().st_mtime_ns),
            "trim_region": (
                preview_trim_region
                if mode == "converted"
                else (
                    (task.trim_start_ms, task.trim_end_ms)
                    if mode != "trimmed" and task.trim_end_ms > task.trim_start_ms
                    else None
                )
            ),
            "trim_selection_region": (
                preview_trim_region if mode == "converted" else None
            ),
            "noise_selection_region": self._noise_selection_for_task(task, mode),
        }

    def audio_preview_path(self, task_id: str, mode: str) -> tuple[Path, str]:
        task = self._require_task(task_id)
        mode = mode.strip().lower()
        display_path = self._mode_path(task, mode)
        if display_path is None or not display_path.exists():
            raise RuntimeError("当前模式下没有可用音频。")
        media_path = self.audio_service.ensure_preview_wav(display_path)
        return media_path, media_path.suffix.lower()

    def default_export_path(self) -> Path:
        return self.config.reports_dir / f"处理结果_{datetime.now():%Y%m%d_%H%M%S}.xlsx"

    def _scan_worker(self, paths: list[str]) -> None:
        existing_paths = {task.source_path for task in self.tasks.values()}
        try:
            for raw_path in paths:
                path = Path(raw_path)
                if path.is_dir():
                    for child in path.rglob("*"):
                        self._handle_scan_path(child, existing_paths)
                else:
                    self._handle_scan_path(path, existing_paths)
        finally:
            with self._lock:
                self.status_text = "扫描完成"
                self.busy_kind = ""
                self.scan_thread = None
                if not self.current_task_id and self.task_order:
                    self.current_task_id = self.task_order[0]
                self._refresh_final_output_paths_locked()
                self._bump_revision_locked()
            self.log_message("扫描完成。")

    def _handle_scan_path(self, path: Path, existing_paths: set[str]) -> None:
        if not path.is_file():
            return
        if not self.audio_service.is_supported(path):
            return
        resolved = str(path.resolve())
        if resolved in existing_paths:
            return
        try:
            metadata = self.audio_service.inspect(path)
        except Exception as exc:
            self.log_message(f"跳过 {path.name}：{exc}")
            return

        task = AudioTask(source_path=resolved, file_name=path.name, metadata=metadata)
        with self._lock:
            if resolved in {current.source_path for current in self.tasks.values()}:
                return
            self.tasks[task.task_id] = task
            self.task_order.append(task.task_id)
            if not self.current_task_id:
                self.current_task_id = task.task_id
            self._refresh_final_output_paths_locked()
            self._bump_revision_locked()
        existing_paths.add(resolved)

    def _start_noise_reduction(self, tasks: list[AudioTask], *, status_text: str) -> None:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前已有任务处理中，请稍后。")
            if self.noise_profile is None:
                raise RuntimeError("请先提取一段纯噪声作为降噪样本。")
            self.status_text = status_text
            self.progress_current = 0
            self.progress_total = len(tasks)
            self.busy_kind = "noise"
            self._bump_revision_locked()
            self.noise_thread = threading.Thread(
                target=self._noise_reduction_worker,
                args=(tasks, self.noise_profile),
                name="audio-noise-worker",
                daemon=True,
            )
            self.noise_thread.start()

    def _start_smart_noise_reduction(self, tasks: list[AudioTask], *, status_text: str) -> None:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前已有任务处理中，请稍后。")
            self.status_text = status_text
            self.progress_current = 0
            self.progress_total = len(tasks)
            self.busy_kind = "smart-noise"
            self._bump_revision_locked()
            self.noise_thread = threading.Thread(
                target=self._smart_noise_reduction_worker,
                args=(tasks,),
                name="audio-smart-noise-worker",
                daemon=True,
            )
            self.noise_thread.start()

    def _noise_reduction_worker(self, tasks: list[AudioTask], profile: NoiseProfile) -> None:
        total = len(tasks)
        for index, task in enumerate(tasks, start=1):
            try:
                task.clear_error()
                source_path = Path(task.converted_path or task.base_converted_path)
                if not source_path.exists():
                    raise RuntimeError("缺少可用于降噪的转换后音频。")
                task.set_status(TaskStatus.CONVERTING)
                output_path = source_path
                temp_output = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_noise_tmp")
                try:
                    metadata = self.audio_service.reduce_noise(source_path, temp_output, profile)
                    self.audio_service.copy_if_same(temp_output, output_path)
                finally:
                    temp_output.unlink(missing_ok=True)
                task.denoised_path = str(output_path)
                task.amplified_path = ""
                task.converted_path = str(output_path)
                task.metadata = metadata
                task.trimmed_path = ""
                task.trim_start_ms = 0
                task.trim_end_ms = 0
                task.notes = "降噪"
                self._record_processing_step(task, "降噪")
                task.set_status(TaskStatus.CONVERTED)
                self.log_message(f"{task.file_name} 已完成降噪")
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log_message(f"{task.file_name} 降噪失败：{exc}")
            finally:
                with self._lock:
                    self.progress_current = index
                    self.progress_total = total
                    self._bump_revision_locked()
        with self._lock:
            self.status_text = "降噪完成"
            self.busy_kind = ""
            self.noise_thread = None
            self._bump_revision_locked()
        self.log_message("降噪完成。")

    def _smart_noise_reduction_worker(self, tasks: list[AudioTask]) -> None:
        total = len(tasks)
        sample_profile = self._trim_sample_profile_for_detection()
        if sample_profile is None:
            self.log_message("智能降噪未加载样本画像，将使用自动噪声估计。")
        for index, task in enumerate(tasks, start=1):
            try:
                task.clear_error()
                source_path = Path(task.converted_path or task.base_converted_path)
                if not source_path.exists():
                    raise RuntimeError("缺少可用于智能降噪的转换后音频。")
                task.set_status(TaskStatus.CONVERTING)
                output_path = source_path
                temp_output = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_smart_noise_tmp")
                try:
                    metadata = self.audio_service.smart_reduce_noise(
                        source_path,
                        temp_output,
                        sample_profile=sample_profile,
                    )
                    self.audio_service.copy_if_same(temp_output, output_path)
                finally:
                    temp_output.unlink(missing_ok=True)
                task.denoised_path = str(output_path)
                task.amplified_path = ""
                task.converted_path = str(output_path)
                task.metadata = metadata
                task.trimmed_path = ""
                task.trim_start_ms = 0
                task.trim_end_ms = 0
                task.notes = "智能降噪"
                self._record_processing_step(task, "智能降噪")
                task.set_status(TaskStatus.CONVERTED)
                self.log_message(f"{task.file_name} 已完成智能降噪")
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log_message(f"{task.file_name} 智能降噪失败：{exc}")
            finally:
                with self._lock:
                    self.progress_current = index
                    self.progress_total = total
                    self._bump_revision_locked()
        with self._lock:
            self.status_text = "智能降噪完成"
            self.busy_kind = ""
            self.noise_thread = None
            self._bump_revision_locked()
        self.log_message("智能降噪完成。")

    def _start_gain_processing(
        self,
        tasks: list[AudioTask],
        options: dict[str, Any],
        *,
        status_text: str,
    ) -> None:
        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前已有任务处理中，请稍后。")
            self.status_text = status_text
            self.progress_current = 0
            self.progress_total = len(tasks)
            self.busy_kind = "gain"
            self._bump_revision_locked()
            self.process_thread = threading.Thread(
                target=self._gain_worker,
                args=(tasks, options),
                name="audio-gain-worker",
                daemon=True,
            )
            self.process_thread.start()

    def _gain_worker(self, tasks: list[AudioTask], options: dict[str, Any]) -> None:
        total = len(tasks)
        mode_display = self._gain_mode_display(options.get("mode", "loudnorm"))
        for index, task in enumerate(tasks, start=1):
            try:
                task.clear_error()
                self._apply_gain_to_task(task, options)
                self.log_message(f"{task.file_name} 已完成音量增幅：{mode_display}")
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log_message(f"{task.file_name} 音量增幅失败：{exc}")
            finally:
                with self._lock:
                    self.progress_current = index
                    self.progress_total = total
                    self._bump_revision_locked()
        with self._lock:
            self.status_text = "音量增幅完成"
            self.busy_kind = ""
            self.process_thread = None
            self._bump_revision_locked()
        self.log_message("音量增幅完成。")

    def _manual_trim_batch_worker(self, payload: list[tuple[AudioTask, int, int]]) -> None:
        total = len(payload)
        for index, (task, start_ms, end_ms) in enumerate(payload, start=1):
            try:
                task.clear_error()
                self._apply_trim_to_task(task, start_ms, end_ms, bump_revision=False)
                self.log_message(f"{task.file_name} 已按手动范围裁剪：{start_ms} ms - {end_ms} ms")
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log_message(f"{task.file_name} 手动裁剪失败：{exc}")
            finally:
                with self._lock:
                    self.progress_current = index
                    self.progress_total = total
                    self._bump_revision_locked()
        with self._lock:
            self.status_text = "批量裁剪完成"
            self.busy_kind = ""
            self.process_thread = None
            self._bump_revision_locked()
        self.log_message("批量裁剪完成。")

    def _apply_trim_to_task(
        self,
        task: AudioTask,
        start_ms: int,
        end_ms: int,
        *,
        bump_revision: bool = True,
    ) -> None:
        if end_ms <= start_ms:
            raise RuntimeError("结束位置必须大于起点。")

        source_path = self._ensure_editable_converted_result(task)
        output_path = Path(task.converted_path)
        temp_output = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_trim_tmp")
        try:
            self.audio_service.trim_audio(source_path, temp_output, start_ms, end_ms)
            self.audio_service.copy_if_same(temp_output, output_path)
        finally:
            temp_output.unlink(missing_ok=True)

        task.converted_path = str(output_path)
        task.trimmed_path = str(output_path)
        task.trim_start_ms = start_ms
        task.trim_end_ms = end_ms
        task.metadata = self.audio_service.inspect(output_path)
        task.error_message = ""
        task.notes = f"手动裁剪：{start_ms} ms - {end_ms} ms"
        self._record_processing_step(task, "手动裁剪")
        task.set_status(TaskStatus.TRIMMED)
        with self._lock:
            self.current_task_id = task.task_id
            if bump_revision:
                self._bump_revision_locked()

    def _apply_silence_to_task(
        self,
        task: AudioTask,
        before_ms: int,
        after_ms: int,
        *,
        bump_revision: bool = True,
    ) -> None:
        before_ms = max(0, int(before_ms))
        after_ms = max(0, int(after_ms))
        if before_ms <= 0 and after_ms <= 0:
            raise RuntimeError("段前或段后空白时长至少需要设置一项。")

        metadata = self._rewrite_converted_audio(
            task,
            rewrite_tag="silence",
            rewrite=lambda source_path, temp_output: self.audio_service.add_silence(
                source_path,
                temp_output,
                before_ms=before_ms,
                after_ms=after_ms,
            ),
        )
        self._finalize_rewritten_converted_audio(
            task,
            metadata,
            notes=f"补空白：前 {before_ms} ms，后 {after_ms} ms",
            bump_revision=bump_revision,
        )

    def _insert_silence_into_task(
        self,
        task: AudioTask,
        position_ms: int,
        duration_ms: int,
        *,
        bump_revision: bool = True,
    ) -> None:
        duration_ms = max(0, int(duration_ms))
        if duration_ms <= 0:
            raise RuntimeError("段中空白时长必须大于 0 ms。")

        metadata = self._rewrite_converted_audio(
            task,
            rewrite_tag="silence_insert",
            rewrite=lambda source_path, temp_output: self.audio_service.insert_silence_at(
                source_path,
                temp_output,
                position_ms=position_ms,
                duration_ms=duration_ms,
            ),
        )
        self._finalize_rewritten_converted_audio(
            task,
            metadata,
            notes=f"段中插入空白：位置 {position_ms} ms，时长 {duration_ms} ms",
            bump_revision=bump_revision,
        )

    def _delete_segment_from_task(
        self,
        task: AudioTask,
        start_ms: int,
        end_ms: int,
        *,
        bump_revision: bool = True,
    ) -> None:
        metadata = self._rewrite_converted_audio(
            task,
            rewrite_tag="segment_delete",
            rewrite=lambda source_path, temp_output: self.audio_service.delete_segment(
                source_path,
                temp_output,
                start_ms=start_ms,
                end_ms=end_ms,
            ),
        )
        self._finalize_rewritten_converted_audio(
            task,
            metadata,
            notes=f"删除片段：{start_ms} ms - {end_ms} ms",
            bump_revision=bump_revision,
        )

    def _rewrite_converted_audio(
        self,
        task: AudioTask,
        *,
        rewrite_tag: str,
        rewrite,
    ):
        source_path = self._ensure_editable_converted_result(task)
        output_path = Path(task.converted_path)
        task.set_status(TaskStatus.CONVERTING)
        temp_output = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_{rewrite_tag}_tmp")
        try:
            metadata = rewrite(source_path, temp_output)
            self.audio_service.copy_if_same(temp_output, output_path)
            return metadata
        finally:
            temp_output.unlink(missing_ok=True)

    def _finalize_rewritten_converted_audio(
        self,
        task: AudioTask,
        metadata,
        *,
        notes: str,
        bump_revision: bool,
    ) -> None:
        task.metadata = metadata
        task.trimmed_path = ""
        task.trim_start_ms = 0
        task.trim_end_ms = 0
        task.error_message = ""
        task.notes = notes
        self._record_processing_step(task, notes.split("：", 1)[0])
        task.set_status(TaskStatus.CONVERTED)
        with self._lock:
            if self.noise_profile is not None and self.noise_profile.source_task_id == task.task_id:
                self.noise_profile = None
            self.current_task_id = task.task_id
            if bump_revision:
                self._bump_revision_locked()

    def _apply_gain_to_task(self, task: AudioTask, options: dict[str, Any]) -> None:
        if not task.converted_path or not Path(task.converted_path).exists():
            raise RuntimeError("当前任务缺少可增幅的转换后音频，请先执行转换。")

        source_path = Path(task.converted_path)
        output_path = source_path
        task.set_status(TaskStatus.CONVERTING)

        temp_output = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_gain_tmp")
        try:
            metadata = self.audio_service.apply_gain(
                source_path,
                temp_output,
                mode=str(options.get("mode", "loudnorm")),
                gain_db=float(options.get("gain_db", 6.0)),
                loudness_preset=str(options.get("loudness_preset", "recommended")),
                dynamic_intensity=str(options.get("dynamic_intensity", "medium")),
                preserve_dynamics=bool(options.get("preserve_dynamics", True)),
            )
            self.audio_service.copy_if_same(temp_output, output_path)
        finally:
            temp_output.unlink(missing_ok=True)

        task.amplified_path = str(output_path)
        task.denoised_path = ""
        task.converted_path = str(output_path)
        task.metadata = metadata
        task.trimmed_path = ""
        task.trim_start_ms = 0
        task.trim_end_ms = 0
        task.notes = f"音量增幅：{self._gain_mode_display(options.get('mode', 'loudnorm'))}"
        self._record_processing_step(task, "音量增幅")
        task.set_status(TaskStatus.CONVERTED)

    def _normalize_gain_options(self, options: dict[str, Any]) -> dict[str, Any]:
        mode = str(options.get("mode", "loudnorm") or "loudnorm").strip().lower()
        if mode not in GAIN_MODE_LABELS:
            mode = "loudnorm"
        return {
            "mode": mode,
            "gain_db": max(-12.0, min(24.0, float(options.get("gain_db", 6.0) or 6.0))),
            "loudness_preset": str(options.get("loudness_preset", "recommended") or "recommended").strip().lower(),
            "dynamic_intensity": str(options.get("dynamic_intensity", "medium") or "medium").strip().lower(),
            "preserve_dynamics": bool(options.get("preserve_dynamics", True)),
        }

    def _gain_mode_display(self, mode: Any) -> str:
        return GAIN_MODE_LABELS.get(str(mode or "loudnorm").strip().lower(), GAIN_MODE_LABELS["loudnorm"])

    def _final_output_path_for_task(self, task: AudioTask) -> Path:
        return self.config.converted_dir / f"{Path(task.source_path).stem}.wav"

    def _set_task_final_output(self, task: AudioTask, output_path: Path) -> None:
        task.final_output_name = output_path.name
        task.final_output_path = str(output_path)

    def _refresh_final_output_paths_locked(self) -> None:
        groups: dict[str, list[AudioTask]] = {}
        for task in self.tasks.values():
            output_path = self._final_output_path_for_task(task)
            self._set_task_final_output(task, output_path)
            key = output_path.name.casefold()
            groups.setdefault(key, []).append(task)

        for tasks in groups.values():
            has_conflict = len(tasks) > 1
            for task in tasks:
                task.output_name_conflict = has_conflict
                task.output_conflict_with = [
                    f"{other.file_name} ({Path(other.source_path).parent})"
                    for other in tasks
                    if other.task_id != task.task_id
                ]

    def _output_name_conflicts_for_tasks(self, tasks: list[AudioTask]) -> dict[str, list[AudioTask]]:
        groups: dict[str, list[AudioTask]] = {}
        for task in tasks:
            output_name = self._final_output_path_for_task(task).name
            groups.setdefault(output_name.casefold(), []).append(task)
        return {
            self._final_output_path_for_task(items[0]).name: items
            for items in groups.values()
            if len(items) > 1
        }

    @staticmethod
    def _format_output_conflict_message(conflicts: dict[str, list[AudioTask]]) -> str:
        details = []
        for output_name, tasks in sorted(conflicts.items()):
            source_names = "、".join(task.file_name for task in tasks)
            details.append(f"{output_name} <- {source_names}")
        return "当前处理批次存在同名输出冲突，请分批处理或移除重复项：" + "；".join(details)

    @staticmethod
    def _record_processing_step(task: AudioTask, step: str) -> None:
        text = str(step or "").strip()
        if not text:
            return
        if not task.processing_steps or task.processing_steps[-1] != text:
            task.processing_steps.append(text)

    @staticmethod
    def _paths_equal(left: Path, right: Path) -> bool:
        try:
            return left.resolve() == right.resolve()
        except OSError:
            return left.absolute() == right.absolute()

    def _tasks_for_processing(self, task_ids: list[str]) -> list[AudioTask]:
        normalized_ids = [task_id for task_id in task_ids if task_id in self.tasks]
        with self._lock:
            if normalized_ids:
                return [self.tasks[task_id] for task_id in normalized_ids]
            return [self.tasks[task_id] for task_id in self.task_order if task_id in self.tasks]

    def _require_task(self, task_id: str) -> AudioTask:
        with self._lock:
            task = self.tasks.get(task_id)
        if task is None:
            raise RuntimeError("当前任务不存在或已被移除。")
        return task

    def _require_high_precision_for_trim_samples(self) -> None:
        if AudioService.normalize_trim_model_precision(self.config.trim_model_precision) != "high":
            raise RuntimeError("裁剪样本标注仅在高精度人声模型下启用。")

    @staticmethod
    def _normalize_trim_label_source(label_source: str) -> str:
        value = str(label_source or "").strip()
        if value == "accepted_auto":
            return "accepted_auto"
        return "manual_confirmed"

    def _resolve_trim_sample_source(self, task: AudioTask, mode: str = "") -> Path:
        normalized_mode = str(mode or "").strip().lower()
        candidates: list[Path] = []
        if normalized_mode == "source":
            candidates.append(Path(task.source_path))
        elif normalized_mode == "trimmed":
            if task.trimmed_path:
                candidates.append(Path(task.trimmed_path))
            if task.converted_path:
                candidates.append(Path(task.converted_path))
            candidates.append(Path(task.source_path))
        elif normalized_mode == "converted":
            if task.converted_path:
                candidates.append(Path(task.converted_path))
            candidates.append(Path(task.source_path))
        else:
            if task.converted_path:
                candidates.append(Path(task.converted_path))
            candidates.append(Path(task.source_path))

        for candidate in candidates:
            if candidate.exists() and candidate.is_file():
                return candidate
        raise RuntimeError("当前任务缺少可写入样本集的音频文件。")

    def _trim_sample_profile_for_detection(self):
        precision = AudioService.normalize_trim_model_precision(self.config.trim_model_precision)
        if precision != "high" or not self.config.trim_sample_guided_enabled:
            return None
        try:
            profile = self.trim_sample_service.load_profile_for_precision(precision)
        except Exception as exc:
            self.log_message(f"裁剪样本辅助加载失败，已继续使用基础高精度裁剪：{exc}")
            return None
        if not profile.enabled:
            return None
        return profile

    def _mode_path(self, task: AudioTask, mode: str) -> Optional[Path]:
        if mode == "source":
            return Path(task.source_path)
        if mode == "converted" and task.converted_path:
            return Path(task.converted_path)
        if mode == "trimmed" and task.trimmed_path:
            return Path(task.trimmed_path)
        return None

    def _resolve_waveform_duration(self, task: AudioTask, mode: str, display_path: Path) -> float:
        if mode == "trimmed" and task.trim_end_ms > task.trim_start_ms:
            return max(0.0, (task.trim_end_ms - task.trim_start_ms) / 1000.0)
        if task.metadata.duration_seconds > 0:
            return float(task.metadata.duration_seconds)
        return float(self.audio_service.inspect(display_path).duration_seconds)

    def _noise_selection_for_task(self, task: AudioTask, mode: str) -> tuple[int, int] | None:
        with self._lock:
            if (
                mode == "converted"
                and self.noise_profile is not None
                and self.noise_profile.source_task_id == task.task_id
            ):
                return (self.noise_profile.start_ms, self.noise_profile.end_ms)
        return None

    def _noise_profile_payload_locked(self) -> Optional[dict[str, Any]]:
        if self.noise_profile is None:
            return None
        source_task = self.tasks.get(self.noise_profile.source_task_id)
        task_name = source_task.file_name if source_task is not None else Path(self.noise_profile.source_path).name
        return {
            "source_task_id": self.noise_profile.source_task_id,
            "task_name": task_name,
            "start_ms": self.noise_profile.start_ms,
            "end_ms": self.noise_profile.end_ms,
        }

    def _count_summary_locked(self) -> dict[str, int]:
        converted = 0
        trimmed = 0
        failed = 0
        conflicts = 0
        for task in self.tasks.values():
            if task.converted_path and Path(task.converted_path).exists():
                converted += 1
            if task.trimmed_path and Path(task.trimmed_path).exists():
                trimmed += 1
            if task.status == TaskStatus.FAILED.value:
                failed += 1
            if task.output_name_conflict:
                conflicts += 1
        return {
            "total": len(self.task_order),
            "converted": converted,
            "trimmed": trimmed,
            "failed": failed,
            "conflicts": conflicts,
        }

    def _excel_payload_locked(self) -> dict[str, Any]:
        selected_option = self._selected_qa_template_option_locked()
        return {
            "source_path": self.excel_source_path,
            "qa_template_key": self.selected_qa_template_key,
            "qa_template_label": selected_option["label"] if selected_option else "",
            "qa_template_options": [
                {"key": option["key"], "label": option["label"]}
                for option in self.qa_template_options
            ],
            "builtin_qa_template_name": selected_option["file_name"] if selected_option else "",
            "builtin_import_template_name": Path(self.excel_import_template_path).name if self.excel_import_template_path else "",
            "builtin_templates_ready": bool(selected_option and self.excel_import_template_path),
            "busy": self._is_thread_running(self.excel_thread),
            "result": self.excel_result,
        }

    def _resolve_builtin_excel_template_path(self, file_name: str) -> str:
        candidate = self.config.project_root / "assets" / "excel_templates" / file_name
        if candidate.exists() and candidate.is_file():
            return str(candidate.resolve())
        return ""

    def _load_builtin_qa_template_options(self) -> list[dict[str, str]]:
        template_dir = self._resolve_builtin_qa_template_dir()
        if template_dir is None:
            return []

        options: list[dict[str, str]] = []
        for path in template_dir.iterdir():
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_WORKBOOK_EXTENSIONS:
                continue
            label = self._qa_template_label_for_name(path.stem)
            options.append(
                {
                    "key": path.name,
                    "label": label,
                    "path": str(path.resolve()),
                    "file_name": path.name,
                }
            )

        options.sort(
            key=lambda option: (
                self._qa_template_priority(option["label"]),
                option["label"],
                option["file_name"],
            )
        )
        return options

    def _resolve_builtin_qa_template_dir(self) -> Optional[Path]:
        for directory_name in (QA_TEMPLATE_DIRNAME, QA_TEMPLATE_ALT_DIRNAME):
            candidate = self.config.project_root / directory_name
            if candidate.exists() and candidate.is_dir():
                return candidate

        try:
            for candidate in sorted(self.config.project_root.iterdir(), key=lambda path: path.name):
                if not candidate.is_dir():
                    continue
                if not candidate.name.upper().startswith("QA"):
                    continue
                if any(
                    child.is_file() and child.suffix.lower() in SUPPORTED_WORKBOOK_EXTENSIONS
                    for child in candidate.iterdir()
                ):
                    return candidate
        except OSError:
            return None
        return None

    def _default_qa_template_key(self) -> str:
        if not self.qa_template_options:
            return ""
        return self.qa_template_options[0]["key"]

    def _resolve_selected_qa_template_path(self, template_key: str) -> str:
        for option in self.qa_template_options:
            if option["key"] == template_key:
                return option["path"]
        return ""

    def _selected_qa_template_option_locked(self) -> Optional[dict[str, str]]:
        for option in self.qa_template_options:
            if option["key"] == self.selected_qa_template_key:
                return option
        return None

    def _selected_qa_template_label(self) -> str:
        with self._lock:
            option = self._selected_qa_template_option_locked()
            return option["label"] if option else ""

    def _qa_template_label_for_name(self, name: str) -> str:
        for keyword, _priority in QA_TEMPLATE_PRIORITY:
            if keyword in name:
                return keyword
        return name

    def _qa_template_priority(self, label: str) -> int:
        for keyword, priority in QA_TEMPLATE_PRIORITY:
            if keyword in label:
                return priority
        return len(QA_TEMPLATE_PRIORITY) + 10

    def start_processing(self, action: str, task_ids: list[str]) -> None:
        action = action.strip().lower()
        stage_map = {
            "convert": ["convert"],
            "trim": ["convert", "trim"],
            "trim_only": ["trim_only"],
        }
        stages = stage_map.get(action)
        if stages is None:
            raise RuntimeError(f"不支持的处理动作：{action}")
        tasks = self._tasks_for_processing(task_ids)
        if not tasks:
            raise RuntimeError("请先导入可处理的音频任务。")
        conflicts = self._output_name_conflicts_for_tasks(tasks)
        if conflicts:
            raise RuntimeError(self._format_output_conflict_message(conflicts))

        with self._lock:
            if self._is_any_worker_running_locked():
                raise RuntimeError("当前已有任务在处理中，请稍后再试。")
            self._refresh_final_output_paths_locked()
            self.status_text = "处理中"
            self.progress_current = 0
            self.progress_total = len(tasks)
            self.busy_kind = "process"
            self._bump_revision_locked()
            self.process_thread = threading.Thread(
                target=self._process_worker,
                args=(tasks, stages),
                name="audio-process-worker",
                daemon=True,
            )
            self.process_thread.start()

    def _process_worker(self, tasks: list[AudioTask], stages: list[str]) -> None:
        total = len(tasks)
        for index, task in enumerate(tasks, start=1):
            try:
                task.clear_error()
                self._process_task(task, stages)
            except Exception as exc:
                task.mark_failed(str(exc))
                self.log_message(f"{task.file_name} 处理失败：{exc}")
            finally:
                with self._lock:
                    self.progress_current = index
                    self.progress_total = total
                    self._bump_revision_locked()
        with self._lock:
            self.status_text = "处理完成"
            self.busy_kind = ""
            self.process_thread = None
            self._bump_revision_locked()
        self.log_message("处理完成。")

    def _process_task(self, task: AudioTask, stages: list[str]) -> None:
        if "convert" in stages:
            self._ensure_converted(task)
        if "trim_only" in stages:
            self._ensure_trimmed(task, require_existing_source=True, overwrite_existing=True)
        elif "trim" in stages:
            self._ensure_trimmed(task)
        if task.status != TaskStatus.FAILED.value:
            task.set_status(TaskStatus.COMPLETED)

    def _ensure_converted(self, task: AudioTask) -> None:
        output_path = self._final_output_path_for_task(task)
        self._set_task_final_output(task, output_path)
        existing_converted = Path(task.converted_path) if task.converted_path else None
        if existing_converted and existing_converted.exists():
            if not self._paths_equal(existing_converted, output_path):
                self.audio_service.copy_if_same(existing_converted, output_path)
                existing_converted = output_path
            task.base_converted_path = task.base_converted_path or str(existing_converted)
            task.converted_path = str(existing_converted)
            task.enhanced_path = ""
            task.trim_model_precision = self.config.trim_model_precision
            return

        task.set_status(TaskStatus.CONVERTING)
        task.metadata = self.audio_service.convert_to_standard(Path(task.source_path), output_path)
        task.base_converted_path = str(output_path)
        task.converted_path = str(output_path)
        task.enhanced_path = ""
        task.denoised_path = ""
        task.amplified_path = ""
        task.trimmed_path = ""
        task.trim_start_ms = 0
        task.trim_end_ms = 0
        task.processing_steps = []
        task.trim_model_precision = self.config.trim_model_precision
        self._record_processing_step(task, "转换")
        task.set_status(TaskStatus.CONVERTED)
        self.log_message(f"{task.file_name} 已转换为标准 WAV")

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
        sample_profile = self._trim_sample_profile_for_detection()
        start_ms, end_ms = self.audio_service.detect_voice_region(trim_source, sample_profile=sample_profile)
        duration_seconds = task.metadata.duration_seconds or self.audio_service.inspect(trim_source).duration_seconds
        if end_ms <= start_ms:
            if AudioService.normalize_trim_model_precision(self.config.trim_model_precision) == "high":
                raise RuntimeError("高精度模式未检测到有效裁剪区间。")
            start_ms, end_ms = 0, int(duration_seconds * 1000)
        output_path = self._final_output_path_for_task(task)
        self._set_task_final_output(task, output_path)
        temp_output = self.audio_service.temp_wav_path(Path(task.source_path), f"{task.task_id[:8]}_smart_trim_tmp")
        try:
            self.audio_service.trim_audio(trim_source, temp_output, start_ms, end_ms)
            self.audio_service.copy_if_same(temp_output, output_path)
        finally:
            temp_output.unlink(missing_ok=True)
        task.converted_path = str(output_path)
        task.trimmed_path = str(output_path)
        task.trim_start_ms = start_ms
        task.trim_end_ms = end_ms
        task.metadata = self.audio_service.inspect(output_path)
        task.trim_model_precision = self.config.trim_model_precision
        self._record_processing_step(task, "智能裁剪")
        task.set_status(TaskStatus.TRIMMED)
        if require_existing_source:
            self.log_message(f"{task.file_name} 已按当前结果源完成智能裁剪")
        else:
            self.log_message(f"{task.file_name} 已完成转换与智能裁剪")

    def _resolve_trim_source(
        self,
        task: AudioTask,
        *,
        require_existing_source: bool,
    ) -> Path:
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
            raise RuntimeError("仅裁剪模式需要已有转换结果，请先执行转换。")

        self._ensure_converted(task)
        if task.converted_path and Path(task.converted_path).exists():
            return Path(task.converted_path)
        raise RuntimeError("无法准备可裁剪的转换后音频。")

    def _ensure_editable_converted_result(self, task: AudioTask) -> Path:
        output_path = self._final_output_path_for_task(task)
        self._set_task_final_output(task, output_path)
        if task.converted_path and Path(task.converted_path).exists():
            converted_path = Path(task.converted_path)
            if not self._paths_equal(converted_path, output_path):
                self.audio_service.copy_if_same(converted_path, output_path)
                task.converted_path = str(output_path)
                return output_path
            return converted_path

        task.metadata = self.audio_service.convert_to_standard(Path(task.source_path), output_path)
        task.base_converted_path = str(output_path)
        task.converted_path = str(output_path)
        task.enhanced_path = ""
        task.denoised_path = ""
        task.amplified_path = ""
        task.trimmed_path = ""
        task.trim_start_ms = 0
        task.trim_end_ms = 0
        task.processing_steps = []
        task.trim_model_precision = self.config.trim_model_precision
        self._record_processing_step(task, "转换")
        return output_path

    def _converted_source_kind(self, task: AudioTask) -> str:
        if task.trimmed_path and task.converted_path == task.trimmed_path:
            return "裁剪后"
        if task.amplified_path and task.converted_path == task.amplified_path:
            return "增幅后"
        if task.denoised_path and task.converted_path == task.denoised_path:
            return "降噪后"
        return "转换后"

    def _current_enhancement_status_locked(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "engine": "",
            "engine_display_name": "",
            "available": False,
            "message": "removed",
        }

    def _task_payload_locked(self, task: AudioTask) -> dict[str, Any]:
        self._set_task_final_output(task, self._final_output_path_for_task(task))
        return {
            "task_id": task.task_id,
            "file_name": task.file_name,
            "status": task.status,
            "source_path": task.source_path,
            "final_output_name": task.final_output_name,
            "final_output_path": task.final_output_path,
            "processing_steps": list(task.processing_steps),
            "trim_model_precision": task.trim_model_precision,
            "output_name_conflict": task.output_name_conflict,
            "output_conflict_with": list(task.output_conflict_with),
            "converted_path": task.converted_path,
            "denoised_path": task.denoised_path,
            "amplified_path": task.amplified_path,
            "trimmed_path": task.trimmed_path,
            "trim_start_ms": task.trim_start_ms,
            "trim_end_ms": task.trim_end_ms,
            "error_message": task.error_message,
            "notes": task.notes,
            "metadata": {
                "duration_seconds": round(task.metadata.duration_seconds, 3),
                "sample_rate": task.metadata.sample_rate,
                "channels": task.metadata.channels,
                "file_format": task.metadata.file_format,
            },
            "current_source_kind": self._converted_source_kind(task) if task.converted_path else "",
        }

    def _normalize_optional_file_path(self, file_path: str) -> str:
        text = str(file_path or "").strip()
        if not text:
            return ""
        resolved = Path(text).expanduser().resolve()
        if not resolved.exists() or not resolved.is_file():
            raise RuntimeError(f"\u65e0\u6548\u7684\u6587\u4ef6\u8def\u5f84\uff1a{resolved}")
        return str(resolved)

    def _bump_revision_locked(self) -> None:
        self.revision += 1

    def _is_thread_running(self, thread: Optional[threading.Thread]) -> bool:
        return thread is not None and thread.is_alive()

    def _is_any_worker_running_locked(self) -> bool:
        return any(
            (
                self._is_thread_running(self.scan_thread),
                self._is_thread_running(self.process_thread),
                self._is_thread_running(self.noise_thread),
                self._is_thread_running(self.excel_thread),
            )
        )
