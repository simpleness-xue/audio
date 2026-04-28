from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.domain.models import AudioTask


EXPORT_COLUMN_ORDER = [
    "original_file_name",
    "file_name",
    "final_output_name",
    "final_output_path",
    "processing_steps",
    "trim_model_precision",
    "output_name_conflict",
    "output_conflict_with",
    "file_format",
    "duration_seconds",
    "sample_rate",
    "channels",
    "status",
    "source_path",
    "base_converted_path",
    "converted_path",
    "denoised_path",
    "amplified_path",
    "trimmed_path",
    "trim_start_ms",
    "trim_end_ms",
    "error_message",
    "notes",
    "task_id",
]

EXPORT_COLUMN_LABELS = {
    "original_file_name": "原始文件名",
    "file_name": "文件名",
    "final_output_name": "最终输出文件名",
    "final_output_path": "最终输出路径",
    "processing_steps": "处理步骤",
    "trim_model_precision": "模型精度",
    "output_name_conflict": "是否同名冲突",
    "output_conflict_with": "同名冲突对象",
    "file_format": "格式",
    "duration_seconds": "时长(秒)",
    "sample_rate": "采样率",
    "channels": "声道数",
    "status": "处理状态",
    "source_path": "原始路径",
    "base_converted_path": "原始转换路径",
    "converted_path": "转换后路径",
    "denoised_path": "降噪后路径",
    "amplified_path": "增幅后路径",
    "trimmed_path": "裁剪后路径",
    "trim_start_ms": "裁剪起点(ms)",
    "trim_end_ms": "裁剪终点(ms)",
    "error_message": "错误信息",
    "notes": "备注",
    "task_id": "任务ID",
}


class ExportService:
    def export_results(self, tasks: list[AudioTask], target_path: Path) -> None:
        dataframe = pd.DataFrame([task.to_record() for task in tasks])
        if not dataframe.empty:
            ordered_columns = [column for column in EXPORT_COLUMN_ORDER if column in dataframe.columns]
            remaining_columns = [column for column in dataframe.columns if column not in ordered_columns]
            dataframe = dataframe[ordered_columns + remaining_columns]
            dataframe = dataframe.rename(columns=EXPORT_COLUMN_LABELS)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        suffix = target_path.suffix.lower()
        if suffix == ".csv":
            dataframe.to_csv(target_path, index=False, encoding="utf-8-sig")
            return
        dataframe.to_excel(target_path, index=False)
