from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import json
from pathlib import Path
import subprocess
import shutil
from typing import Any, Optional
from uuid import uuid4

from src.utils.process_utils import run_hidden


class TaskStatus(str, Enum):
    READY = "待处理"
    SCANNING = "扫描中"
    CONVERTING = "转换中"
    CONVERTED = "已转换"
    TRIMMING = "裁剪中"
    TRIMMED = "已裁剪"
    COMPLETED = "已完成"
    FAILED = "失败"


@dataclass
class AudioMetadata:
    duration_seconds: float = 0.0
    sample_rate: int = 0
    channels: int = 0
    file_format: str = ""


@dataclass
class NoiseProfile:
    source_task_id: str
    source_path: str
    start_ms: int
    end_ms: int
    sample_rate: int
    fft_size: int
    hop_size: int
    noise_mean: list[float]
    noise_std: list[float]


@dataclass
class TrimSampleRecord:
    sample_id: str
    source_file: str
    source_hash: str
    segment_file: str
    label: str
    start_ms: int
    end_ms: int
    duration_ms: int
    sample_rate: int = 8000
    channels: int = 1
    file_format: str = "WAV"
    sample_subtype: str = "PCM_16"
    label_source: str = "manual_confirmed"
    trim_model_precision: str = "high"
    created_at: str = ""
    app_version: str = ""
    note: str = ""
    negative_type: str = ""
    saved: bool = True
    skip_reason: str = ""


@dataclass
class TrimSampleProfile:
    enabled: bool = False
    positive_count: int = 0
    negative_count: int = 0
    feature_version: str = "v1"
    positive_center: Any = None
    negative_center: Any = None
    positive_vectors: Any = None
    negative_vectors: Any = None
    feature_mean: Any = None
    feature_std: Any = None
    updated_at: str = ""
    message: str = ""
    cache_status: str = "missing"
    manifest_hash: str = ""
    nonstandard_count: int = 0
    sample_weight: float = 0.35
    negative_veto: bool = True
    negative_veto_margin: float = 0.25


@dataclass
class TrimSampleSettings:
    guided_enabled: bool = False
    sample_dir: Path = field(default_factory=Path)
    min_positive: int = 10
    min_negative: int = 10
    weight: float = 0.35
    negative_veto: bool = True
    negative_veto_margin: float = 0.25
    allow_accepted_auto: bool = False


@dataclass
class AudioTask:
    source_path: str
    file_name: str
    metadata: AudioMetadata
    task_id: str = field(default_factory=lambda: uuid4().hex)
    status: str = TaskStatus.READY.value
    base_converted_path: str = ""
    converted_path: str = ""
    enhanced_path: str = ""
    denoised_path: str = ""
    amplified_path: str = ""
    trimmed_path: str = ""
    error_message: str = ""
    trim_start_ms: int = 0
    trim_end_ms: int = 0
    notes: str = ""
    final_output_name: str = ""
    final_output_path: str = ""
    processing_steps: list[str] = field(default_factory=list)
    trim_model_precision: str = "normal"
    output_name_conflict: bool = False
    output_conflict_with: list[str] = field(default_factory=list)

    @property
    def display_path(self) -> str:
        if self.trimmed_path:
            return self.trimmed_path
        if self.converted_path:
            return self.converted_path
        return self.source_path

    @property
    def source_suffix(self) -> str:
        return Path(self.source_path).suffix.lower()

    def set_status(self, status: TaskStatus) -> None:
        self.status = status.value

    def mark_failed(self, message: str) -> None:
        self.status = TaskStatus.FAILED.value
        self.error_message = message

    def clear_error(self) -> None:
        self.error_message = ""
        if self.status == TaskStatus.FAILED.value:
            self.status = TaskStatus.READY.value

    def to_record(self) -> dict:
        record = asdict(self)
        record["original_file_name"] = self.file_name
        record["final_output_name"] = self.final_output_name or f"{Path(self.source_path).stem}.wav"
        record["processing_steps"] = " / ".join(self.processing_steps)
        record["output_name_conflict"] = "是" if self.output_name_conflict else "否"
        record["output_conflict_with"] = " / ".join(self.output_conflict_with)
        record["duration_seconds"] = round(self.metadata.duration_seconds, 3)
        record["sample_rate"] = self.metadata.sample_rate
        record["channels"] = self.metadata.channels
        record["file_format"] = self.metadata.file_format
        record.pop("enhanced_path", None)
        record.pop("metadata", None)
        return record

@dataclass
class AppConfig:
    project_root: Path
    work_root: Path
    settings_path: Path
    output_dir: Path
    converted_dir: Path
    denoised_dir: Path
    gain_dir: Path
    trimmed_dir: Path
    reports_dir: Path
    temp_dir: Path
    logs_dir: Path
    trim_lead_ms: int = 50
    trim_tail_ms: int = 50
    trim_detection_mode: str = "sound"
    trim_model_precision: str = "normal"
    trim_sample_guided_enabled: bool = False
    trim_sample_dir: Path = field(default_factory=Path)
    trim_sample_min_positive: int = 10
    trim_sample_min_negative: int = 10
    trim_sample_weight: float = 0.35
    trim_sample_negative_veto: bool = True
    trim_sample_negative_veto_margin: float = 0.25
    trim_sample_allow_accepted_auto: bool = False
    silence_lead_ms: int = 300
    silence_tail_ms: int = 300
    silence_insert_ms: int = 300
    vad_merge_gap_ms: int = 180
    vad_min_speech_ms: int = 120
    vad_refine_window_ms: int = 420
    preview_points: int = 2000
    ffmpeg_path: Optional[Path] = None
    ffprobe_path: Optional[Path] = None
    rnnoise_model_path: Optional[Path] = None
    deepfilter_model_dir: Optional[Path] = None
    fsmn_vad_model_dir: Optional[Path] = None
    sensevoice_model_dir: Optional[Path] = None

    @classmethod
    def build(cls, project_root: Path, work_root: Optional[Path] = None) -> "AppConfig":
        work_root = work_root or project_root
        settings_path = work_root / "app_settings.json"
        saved_settings = _load_app_settings(settings_path)
        output_dir = _resolve_output_dir(saved_settings.get("output_dir"), work_root / "输出结果")
        converted_dir = output_dir / "处理后结果"
        denoised_dir = converted_dir
        gain_dir = converted_dir
        trimmed_dir = converted_dir
        reports_dir = output_dir / "导出结果"
        temp_dir = work_root / "temp"
        logs_dir = work_root / "logs"
        for directory in (
            work_root,
            output_dir,
            converted_dir,
            denoised_dir,
            gain_dir,
            trimmed_dir,
            reports_dir,
            temp_dir,
            logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

        ffmpeg_path = _locate_binary(project_root, "ffmpeg.exe")
        ffprobe_path = _locate_binary(project_root, "ffprobe.exe")
        rnnoise_model_path = _locate_rnnoise_model(project_root)
        deepfilter_model_dir = _locate_deepfilter_model(project_root)
        fsmn_vad_model_dir = _locate_fsmn_vad_model(project_root)
        sensevoice_model_dir = _locate_sensevoice_model(project_root)

        return cls(
            project_root=project_root,
            work_root=work_root,
            settings_path=settings_path,
            output_dir=output_dir,
            converted_dir=converted_dir,
            denoised_dir=denoised_dir,
            gain_dir=gain_dir,
            trimmed_dir=trimmed_dir,
            reports_dir=reports_dir,
            temp_dir=temp_dir,
            logs_dir=logs_dir,
            trim_lead_ms=_coerce_non_negative_int(saved_settings.get("trim_lead_ms"), 50),
            trim_tail_ms=_coerce_non_negative_int(saved_settings.get("trim_tail_ms"), 50),
            trim_detection_mode=_coerce_trim_detection_mode(saved_settings.get("trim_detection_mode"), "sound"),
            trim_model_precision=_coerce_trim_model_precision(
                saved_settings.get("trim_model_precision"),
                saved_settings.get("trim_detection_mode"),
            ),
            trim_sample_guided_enabled=_coerce_bool(saved_settings.get("trim_sample_guided_enabled"), False),
            trim_sample_dir=_resolve_work_path(
                saved_settings.get("trim_sample_dir"),
                work_root,
                work_root / "本地样本集" / "智能裁剪",
            ),
            trim_sample_min_positive=_coerce_non_negative_int(saved_settings.get("trim_sample_min_positive"), 10),
            trim_sample_min_negative=_coerce_non_negative_int(saved_settings.get("trim_sample_min_negative"), 10),
            trim_sample_weight=_coerce_float(saved_settings.get("trim_sample_weight"), 0.35, minimum=0.0),
            trim_sample_negative_veto=_coerce_bool(saved_settings.get("trim_sample_negative_veto"), True),
            trim_sample_negative_veto_margin=_coerce_float(
                saved_settings.get("trim_sample_negative_veto_margin"),
                0.25,
                minimum=0.0,
            ),
            trim_sample_allow_accepted_auto=_coerce_bool(
                saved_settings.get("trim_sample_allow_accepted_auto"),
                False,
            ),
            silence_lead_ms=_coerce_non_negative_int(saved_settings.get("silence_lead_ms"), 300),
            silence_tail_ms=_coerce_non_negative_int(saved_settings.get("silence_tail_ms"), 300),
            silence_insert_ms=_coerce_non_negative_int(saved_settings.get("silence_insert_ms"), 300),
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            rnnoise_model_path=rnnoise_model_path,
            deepfilter_model_dir=deepfilter_model_dir,
            fsmn_vad_model_dir=fsmn_vad_model_dir,
            sensevoice_model_dir=sensevoice_model_dir,
        )

    def save_runtime_settings(self) -> None:
        payload = {
            "output_dir": str(self.output_dir),
            "trim_lead_ms": int(self.trim_lead_ms),
            "trim_tail_ms": int(self.trim_tail_ms),
            "trim_detection_mode": str(self.trim_detection_mode or "sound"),
            "trim_model_precision": str(self.trim_model_precision or "normal"),
            "trim_sample_guided_enabled": bool(self.trim_sample_guided_enabled),
            "trim_sample_dir": str(self.trim_sample_dir),
            "trim_sample_min_positive": int(self.trim_sample_min_positive),
            "trim_sample_min_negative": int(self.trim_sample_min_negative),
            "trim_sample_weight": float(self.trim_sample_weight),
            "trim_sample_negative_veto": bool(self.trim_sample_negative_veto),
            "trim_sample_negative_veto_margin": float(self.trim_sample_negative_veto_margin),
            "trim_sample_allow_accepted_auto": bool(self.trim_sample_allow_accepted_auto),
            "silence_lead_ms": int(self.silence_lead_ms),
            "silence_tail_ms": int(self.silence_tail_ms),
            "silence_insert_ms": int(self.silence_insert_ms),
        }
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _load_app_settings(settings_path: Path) -> dict:
    if not settings_path.exists() or not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _resolve_output_dir(raw_value: object, fallback: Path) -> Path:
    if raw_value is None:
        return fallback
    text = str(raw_value).strip()
    if not text:
        return fallback
    try:
        return Path(text).expanduser().resolve()
    except Exception:
        return fallback


def _resolve_work_path(raw_value: object, work_root: Path, fallback: Path) -> Path:
    if raw_value is None:
        return fallback
    text = str(raw_value).strip()
    if not text:
        return fallback
    try:
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = work_root / path
        return path.resolve()
    except Exception:
        return fallback


def _coerce_non_negative_int(raw_value: object, fallback: int) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return fallback
    return max(0, value)


def _coerce_float(raw_value: object, fallback: float, *, minimum: Optional[float] = None) -> float:
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return fallback
    if minimum is not None:
        value = max(minimum, value)
    return value


def _coerce_bool(raw_value: object, fallback: bool) -> bool:
    if raw_value is None:
        return fallback
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, (int, float)):
        return bool(raw_value)
    value = str(raw_value).strip().lower()
    if value in {"1", "true", "yes", "y", "on", "启用", "是"}:
        return True
    if value in {"0", "false", "no", "n", "off", "禁用", "否"}:
        return False
    return fallback


def _coerce_trim_detection_mode(raw_value: object, fallback: str = "sound") -> str:
    fallback_mode = "sound" if str(fallback or "").strip().lower() == "sound" else "speech"
    if raw_value is None:
        return fallback_mode
    value = str(raw_value).strip().lower()
    if value in {"sound", "voice", "energy"}:
        return "sound"
    if value in {"speech", "human", "vad"}:
        return "speech"
    return fallback_mode


def _coerce_trim_model_precision(raw_value: object, detection_mode: object = None) -> str:
    value = str(raw_value or "").strip().lower()
    if value in {"high", "speech", "human", "vad"}:
        return "high"
    if value in {"normal", "sound", "voice", "energy"}:
        return "normal"
    return "high" if _coerce_trim_detection_mode(detection_mode, "sound") == "speech" else "normal"


def _locate_binary(project_root: Path, binary_name: str) -> Optional[Path]:
    candidates = [
        project_root / "tools" / "ffmpeg" / binary_name,
        project_root / binary_name,
    ]

    common_dirs = [
        Path(r"D:\installationSite\EVCapture"),
        Path(r"D:\installationSite\CapCut\6.9.0.2786"),
        Path(r"D:\installationSite\JianyingPro\10.3.0.13901"),
        Path(r"D:\installationSite\JianyingPro\9.6.0.13691"),
        Path(r"C:\Program Files\ffmpeg\bin"),
        Path(r"C:\Program Files (x86)\ffmpeg\bin"),
    ]
    candidates.extend(directory / binary_name for directory in common_dirs)

    for candidate in candidates:
        if candidate.exists() and _is_binary_healthy(candidate):
            return candidate

    system_binary = shutil.which(binary_name)
    if system_binary:
        system_path = Path(system_binary)
        if _is_binary_healthy(system_path):
            return system_path
    return None


def _is_binary_healthy(binary_path: Path) -> bool:
    try:
        result = run_hidden(
            [str(binary_path), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=3,
        )
    except Exception:
        return False
    return result.returncode == 0

def _locate_rnnoise_model(project_root: Path) -> Optional[Path]:
    explicit_candidates = [
        project_root / "models" / "rnnoise" / "rnnoise-model.rnnn",
        project_root / "models" / "rnnoise" / "model.rnnn",
    ]
    for candidate in explicit_candidates:
        if candidate.exists() and candidate.is_file():
            return candidate

    rnnoise_dir = project_root / "models" / "rnnoise"
    if rnnoise_dir.exists() and rnnoise_dir.is_dir():
        for model_path in sorted(rnnoise_dir.glob("*.rnnn")):
            if model_path.is_file():
                return model_path
    return None


def _locate_deepfilter_model(project_root: Path) -> Optional[Path]:
    candidates = [
        project_root / "models" / "deepfilternet" / "DeepFilterNet3",
        project_root / "models" / "deepfilternet" / "DeepFilterNet2",
        project_root / "models" / "deepfilternet" / "DeepFilterNet",
        project_root / "models" / "DeepFilterNet3",
        project_root / "models" / "DeepFilterNet2",
        project_root / "models" / "DeepFilterNet",
    ]
    for candidate in candidates:
        if not candidate.exists() or not candidate.is_dir():
            continue
        has_config = (candidate / "config.ini").exists()
        has_checkpoints = (candidate / "checkpoints").is_dir()
        if has_config and has_checkpoints:
            return candidate
    return None


def _locate_fsmn_vad_model(project_root: Path) -> Optional[Path]:
    candidates = [
        project_root / "models" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
        project_root / "models" / "damo" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
        project_root / "models" / "funasr" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
        project_root / "models" / "damo___speech_fsmn_vad_zh-cn-8k-common-onnx",
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate
    return None


def _locate_sensevoice_model(project_root: Path) -> Optional[Path]:
    candidates = [
        project_root / "models" / "SenseVoiceSmall",
        project_root / "models" / "SenseVoice-Small",
        project_root / "models" / "iic" / "SenseVoiceSmall",
        project_root / "models" / "funasr" / "SenseVoiceSmall",
        project_root / "models" / "iic___SenseVoiceSmall",
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate
    return None
