from __future__ import annotations

import contextlib
import io
import json
import math
import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional
from uuid import uuid4

import numpy as np
import soundfile as sf

from src.domain.models import AppConfig, AudioMetadata, NoiseProfile, TrimSampleProfile
from src.services.trim_sample_service import score_trim_sample_audio
from src.utils.process_utils import run_hidden


SUPPORTED_EXTENSIONS = {
    ".wav",
    ".mp3",
    ".flac",
    ".m4a",
    ".aac",
    ".ogg",
    ".wma",
    ".opus",
    ".amr",
    ".aif",
    ".aiff",
    ".mp4",
}

FUNASR_FSMN_VAD_MODEL_ID = "damo/speech_fsmn_vad_zh-cn-8k-common-onnx"
FUNASR_FSMN_VAD_DECIBEL_THRES = -32.0
FUNASR_SENSEVOICE_MODEL_ID = "iic/SenseVoiceSmall"
SENSEVOICE_SAMPLE_RATE = 16000
VAD_CHUNK_MS = 8000
VAD_CHUNK_OVERLAP_MS = 200
VAD_MIN_CHUNK_MS = 1000
SINGLE_CHAR_MAX_SEGMENT_MS = 2400
HIGH_PRECISION_MIN_SPEECH_MS = 300
HIGH_PRECISION_MIN_SNR_DB = 6.0
HIGH_PRECISION_STRICT_SNR_DB = 10.0
HIGH_PRECISION_EDGE_GAP_MS = 800


class AudioService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._fsmn_vad_model = None
        self._fsmn_vad_init_error: Optional[str] = None
        self._fsmn_vad_lock = threading.Lock()
        self._sensevoice_model = None
        self._sensevoice_init_error: Optional[str] = None
        self._sensevoice_lock = threading.Lock()
        self._prepare_funasr_runtime_env()

    def _prepare_funasr_runtime_env(self) -> None:
        ffmpeg_path = self.config.ffmpeg_path
        if not ffmpeg_path or not ffmpeg_path.exists():
            return
        ffmpeg_dir = str(ffmpeg_path.parent.resolve())
        path_items = os.environ.get("PATH", "").split(os.pathsep)
        if ffmpeg_dir not in path_items:
            os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")
        os.environ.setdefault("FFMPEG_BINARY", str(ffmpeg_path.resolve()))

    def is_supported(self, path: Path) -> bool:
        return path.suffix.lower() in SUPPORTED_EXTENSIONS

    def inspect(self, file_path: Path) -> AudioMetadata:
        try:
            info = sf.info(str(file_path))
            return AudioMetadata(
                duration_seconds=float(info.duration),
                sample_rate=int(info.samplerate),
                channels=int(info.channels),
                file_format=(info.format or file_path.suffix.replace(".", "")).upper(),
            )
        except RuntimeError:
            ffprobe_error: Optional[Exception] = None
            if self.config.ffprobe_path and self.config.ffprobe_path.exists():
                try:
                    return self._inspect_with_ffprobe(file_path)
                except Exception as exc:
                    ffprobe_error = exc

            if self.config.ffmpeg_path and self.config.ffmpeg_path.exists():
                try:
                    return self._inspect_by_decoding(file_path)
                except Exception as exc:
                    if ffprobe_error is not None:
                        raise RuntimeError(
                            f"{self._unsupported_format_message(file_path)} "
                            f"ffprobe 失败：{ffprobe_error}；ffmpeg 解码回退也失败：{exc}"
                        ) from exc
                    raise RuntimeError(
                        f"{self._unsupported_format_message(file_path)} ffmpeg 解码回退失败：{exc}"
                    ) from exc

            if ffprobe_error is not None:
                raise RuntimeError(
                    f"{self._unsupported_format_message(file_path)} ffprobe 失败：{ffprobe_error}"
                ) from ffprobe_error
            raise RuntimeError(self._unsupported_format_message(file_path))

    def convert_to_standard(self, source_path: Path, output_path: Path) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_convert_error: Optional[Exception] = None

        if self.config.ffmpeg_path and self.config.ffmpeg_path.exists():
            try:
                self._convert_with_ffmpeg(source_path, output_path)
                return self.inspect(output_path)
            except Exception as exc:
                ffmpeg_convert_error = exc

        samples, sample_rate = self.load_audio(source_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            if ffmpeg_convert_error is not None:
                raise RuntimeError(
                    f"{source_path.name} 无法转换（FFmpeg 与回退链路都失败）：{ffmpeg_convert_error}"
                ) from ffmpeg_convert_error
            raise RuntimeError(f"{source_path.name} 解码后为空，无法转换。")
        converted = self.resample(mono, sample_rate, 8000)
        self._write_wav(output_path, converted, 8000, subtype="PCM_16")
        return self.inspect(output_path)

    def trim_audio(
        self,
        input_path: Path,
        output_path: Path,
        start_ms: int,
        end_ms: int,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法裁剪。")
        start_idx = max(0, int(sample_rate * start_ms / 1000))
        end_idx = min(len(mono), int(sample_rate * end_ms / 1000))
        trimmed = mono[start_idx:end_idx] if end_idx > start_idx else mono
        if trimmed.size == 0:
            trimmed = mono
        self._write_wav(output_path, trimmed, sample_rate, subtype="PCM_16")
        return self.inspect(output_path)

    def write_standard_segment(
        self,
        input_path: Path,
        output_path: Path,
        start_ms: int,
        end_ms: int,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法写入样本。")

        start_idx = max(0, int(round(sample_rate * max(0, int(start_ms)) / 1000)))
        end_idx = min(len(mono), int(round(sample_rate * max(0, int(end_ms)) / 1000)))
        if end_idx <= start_idx:
            raise RuntimeError("样本切片范围无效。")

        segment = mono[start_idx:end_idx].astype(np.float32, copy=False)
        standardized = self.resample(segment, sample_rate, 8000)
        self._write_wav(output_path, standardized, 8000, subtype="PCM_16")
        return self.inspect(output_path)

    def add_silence(
        self,
        input_path: Path,
        output_path: Path,
        *,
        before_ms: int = 0,
        after_ms: int = 0,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        before_ms = max(0, int(before_ms))
        after_ms = max(0, int(after_ms))
        if before_ms <= 0 and after_ms <= 0:
            raise RuntimeError("段前或段后空白时长至少需要设置一项。")

        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法补空白。")

        lead_count = max(0, int(round(sample_rate * before_ms / 1000)))
        tail_count = max(0, int(round(sample_rate * after_ms / 1000)))
        segments = []
        if lead_count > 0:
            segments.append(np.zeros(lead_count, dtype=np.float32))
        segments.append(mono.astype(np.float32, copy=False))
        if tail_count > 0:
            segments.append(np.zeros(tail_count, dtype=np.float32))
        padded = np.concatenate(segments) if len(segments) > 1 else segments[0]
        self._write_wav(output_path, padded, sample_rate, subtype="PCM_16")
        return self.inspect(output_path)

    def insert_silence_at(
        self,
        input_path: Path,
        output_path: Path,
        *,
        position_ms: int,
        duration_ms: int,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        duration_ms = max(0, int(duration_ms))
        if duration_ms <= 0:
            raise RuntimeError("插入空白时长必须大于 0 ms。")

        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法插入空白。")

        insert_idx = clamp_sample_index(len(mono), int(round(sample_rate * max(0, int(position_ms)) / 1000)))
        insert_count = max(0, int(round(sample_rate * duration_ms / 1000)))
        inserted = np.concatenate(
            [
                mono[:insert_idx].astype(np.float32, copy=False),
                np.zeros(insert_count, dtype=np.float32),
                mono[insert_idx:].astype(np.float32, copy=False),
            ]
        )
        self._write_wav(output_path, inserted, sample_rate, subtype="PCM_16")
        return self.inspect(output_path)

    def delete_segment(
        self,
        input_path: Path,
        output_path: Path,
        *,
        start_ms: int,
        end_ms: int,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if end_ms <= start_ms:
            raise RuntimeError("删除范围结束位置必须大于起点。")

        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法删除片段。")

        start_idx = clamp_sample_index(len(mono), int(round(sample_rate * max(0, int(start_ms)) / 1000)))
        end_idx = clamp_sample_index(len(mono), int(round(sample_rate * max(0, int(end_ms)) / 1000)))
        if end_idx <= start_idx:
            raise RuntimeError("删除范围无效，请重新框选音频片段。")

        kept = np.concatenate(
            [
                mono[:start_idx].astype(np.float32, copy=False),
                mono[end_idx:].astype(np.float32, copy=False),
            ]
        )
        if kept.size == 0:
            raise RuntimeError("删除范围不能覆盖整段音频。")
        self._write_wav(output_path, kept, sample_rate, subtype="PCM_16")
        return self.inspect(output_path)

    def detect_voice_region(
        self,
        audio_path: Path,
        sample_profile: Optional[TrimSampleProfile] = None,
    ) -> tuple[int, int]:
        samples, sample_rate = self.load_audio(audio_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            return 0, 0

        duration_ms = int(len(mono) / sample_rate * 1000)
        precision = self.normalize_trim_model_precision(getattr(self.config, "trim_model_precision", "normal"))
        detection_mode = "speech" if precision == "high" else "sound"
        if detection_mode == "sound":
            coarse_bounds = self._energy_based_region(mono, sample_rate)
            start_ms, end_ms = self._refine_region_with_energy(mono, sample_rate, coarse_bounds)
        else:
            if not self._is_funasr_model_dir_ready(self.config.fsmn_vad_model_dir):
                raise RuntimeError(
                    "高精度裁剪需要本地 FSMN VAD 模型，请放置到 models/speech_fsmn_vad_zh-cn-8k-common-onnx，"
                    "或切换为普通精度。"
                )
            if not self._is_sensevoice_model_dir_ready(self.config.sensevoice_model_dir):
                raise RuntimeError(
                    "高精度裁剪需要本地 SenseVoiceSmall 模型，请放置到 models/SenseVoiceSmall，或切换为普通精度。"
                )
            start_ms, end_ms = self._speech_based_region_with_fsmn_vad(
                mono,
                sample_rate,
                sample_profile=sample_profile,
            )

        if end_ms <= start_ms:
            if detection_mode == "speech":
                raise RuntimeError("人声模式未检测到有效裁剪区间。")
            return 0, duration_ms
        return start_ms, end_ms

    def extract_noise_profile(
        self,
        audio_path: Path,
        start_ms: int,
        end_ms: int,
        *,
        source_task_id: str = "",
    ) -> NoiseProfile:
        samples, sample_rate = self.load_audio(audio_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{audio_path.name} 音频内容为空，无法提取噪声特征。")

        start_idx = max(0, int(sample_rate * start_ms / 1000))
        end_idx = min(len(mono), int(sample_rate * end_ms / 1000))
        if end_idx <= start_idx:
            raise RuntimeError("噪声选区无效，请重新框选一段纯噪声区间。")

        noise_segment = mono[start_idx:end_idx]
        if len(noise_segment) < max(160, int(sample_rate * 0.08)):
            raise RuntimeError("噪声选区过短，请至少选择 80 ms 以上的纯噪声。")

        fft_size, hop_size = self._noise_analysis_params(sample_rate)
        spectrum = self._stft(noise_segment, fft_size, hop_size)
        magnitude = np.abs(spectrum)
        if magnitude.size == 0:
            raise RuntimeError("噪声选区未能提取到有效频谱，请重新选择。")

        noise_mean = magnitude.mean(axis=0).astype(np.float32)
        noise_std = magnitude.std(axis=0).astype(np.float32)

        return NoiseProfile(
            source_task_id=source_task_id,
            source_path=str(audio_path),
            start_ms=int(start_ms),
            end_ms=int(end_ms),
            sample_rate=int(sample_rate),
            fft_size=int(fft_size),
            hop_size=int(hop_size),
            noise_mean=noise_mean.tolist(),
            noise_std=noise_std.tolist(),
        )

    def reduce_noise(self, input_path: Path, output_path: Path, profile: NoiseProfile) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法执行降噪。")

        working_audio = mono
        if sample_rate != profile.sample_rate:
            working_audio = self.resample(mono, sample_rate, profile.sample_rate)
            sample_rate = profile.sample_rate

        fft_size = int(profile.fft_size)
        hop_size = int(profile.hop_size)
        noise_mean = np.asarray(profile.noise_mean, dtype=np.float32)
        noise_std = np.asarray(profile.noise_std, dtype=np.float32)
        if noise_mean.size == 0 or noise_std.size == 0:
            raise RuntimeError("噪声特征为空，无法执行降噪。")

        spectrum = self._stft(working_audio, fft_size, hop_size)
        magnitude = np.abs(spectrum)
        phase = np.angle(spectrum)
        noise_floor = noise_mean + noise_std * 0.8
        noise_floor = np.maximum(noise_floor, 1e-6)

        raw_mask = np.clip((magnitude - noise_floor[None, :] * 1.1) / (magnitude + 1e-6), 0.0, 1.0)
        smoothed_mask = self._smooth_mask(raw_mask)
        gain_floor = 0.10
        gain = gain_floor + (1.0 - gain_floor) * smoothed_mask
        cleaned_spectrum = gain * magnitude * np.exp(1j * phase)

        cleaned_audio = self._istft(cleaned_spectrum, fft_size, hop_size, len(working_audio))
        cleaned_audio = np.clip(cleaned_audio.astype(np.float32, copy=False), -1.0, 1.0)
        self._write_wav(output_path, cleaned_audio, sample_rate, subtype="PCM_16")
        return self.inspect(output_path)

    def smart_reduce_noise(
        self,
        input_path: Path,
        output_path: Path,
        *,
        sample_profile: Optional[TrimSampleProfile] = None,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        samples, sample_rate = self.load_audio(input_path)
        mono = self._to_mono(samples)
        if sample_rate <= 0 or mono.size == 0:
            raise RuntimeError(f"{input_path.name} 音频内容为空，无法执行智能降噪。")

        working_audio = mono.astype(np.float32, copy=False)
        fft_size, hop_size = self._noise_analysis_params(sample_rate)
        spectrum = self._stft(working_audio, fft_size, hop_size)
        if spectrum.size == 0:
            raise RuntimeError("未能提取到有效频谱，无法执行智能降噪。")

        magnitude = np.abs(spectrum)
        phase = np.angle(spectrum)
        noise_frames, protected_frames = self._smart_noise_frame_masks(
            working_audio,
            sample_rate,
            int(magnitude.shape[0]),
            fft_size,
            hop_size,
            sample_profile,
        )
        if not np.any(noise_frames):
            raise RuntimeError("未能自动识别可用噪声片段，请改用手动框选降噪。")

        noise_magnitude = magnitude[noise_frames]
        noise_mean = np.percentile(noise_magnitude, 65, axis=0).astype(np.float32)
        noise_std = noise_magnitude.std(axis=0).astype(np.float32)
        noise_floor = np.maximum(noise_mean + noise_std * 0.65, 1e-6)

        protection = protected_frames[:, None]
        noise_multiplier = np.where(protection, 0.88, 1.22).astype(np.float32)
        raw_mask = np.clip(
            (magnitude - noise_floor[None, :] * noise_multiplier) / (magnitude + 1e-6),
            0.0,
            1.0,
        )
        smoothed_mask = self._smooth_mask(raw_mask)
        gain_floor = np.where(protection, 0.28, 0.08).astype(np.float32)
        gain = gain_floor + (1.0 - gain_floor) * smoothed_mask

        noise_only_frames = noise_frames & ~protected_frames
        if np.any(noise_only_frames):
            gain[noise_only_frames] = np.minimum(gain[noise_only_frames], 0.42)

        freqs = np.fft.rfftfreq(fft_size, d=1.0 / sample_rate)
        speech_band = (freqs >= 250.0) & (freqs <= 3600.0)
        if np.any(protected_frames) and np.any(speech_band):
            protected_gain = gain[protected_frames]
            protected_gain[:, speech_band] = np.maximum(protected_gain[:, speech_band], 0.52)
            gain[protected_frames] = protected_gain

        cleaned_spectrum = gain * magnitude * np.exp(1j * phase)
        cleaned_audio = self._istft(cleaned_spectrum, fft_size, hop_size, len(working_audio))
        cleaned_audio = np.clip(cleaned_audio.astype(np.float32, copy=False), -1.0, 1.0)
        self._write_wav(output_path, cleaned_audio, sample_rate, subtype="PCM_16")
        return self.inspect(output_path)

    def apply_gain(
        self,
        input_path: Path,
        output_path: Path,
        *,
        mode: str,
        gain_db: float = 6.0,
        loudness_preset: str = "recommended",
        dynamic_intensity: str = "medium",
        preserve_dynamics: bool = True,
    ) -> AudioMetadata:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.config.ffmpeg_path or not self.config.ffmpeg_path.exists():
            raise RuntimeError("当前环境缺少 FFmpeg，无法执行音量增幅。")

        filter_expression = self._build_gain_filter(
            mode=mode,
            gain_db=gain_db,
            loudness_preset=loudness_preset,
            dynamic_intensity=dynamic_intensity,
            preserve_dynamics=preserve_dynamics,
        )
        ffmpeg_input = self._prepare_external_tool_input(input_path)
        command = [
            str(self.config.ffmpeg_path),
            "-y",
            "-i",
            str(ffmpeg_input),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-c:a",
            "pcm_s16le",
            "-af",
            filter_expression,
            str(output_path),
        ]
        try:
            run_hidden(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or "").strip()
            if len(detail) > 280:
                detail = detail[:280] + "..."
            raise RuntimeError(f"音量增幅失败：{detail}") from exc
        return self.inspect(output_path)

    def load_audio(self, file_path: Path) -> tuple[np.ndarray, int]:
        try:
            samples, sample_rate = sf.read(str(file_path), dtype="float32", always_2d=True)
            return samples, int(sample_rate)
        except RuntimeError:
            if self.config.ffmpeg_path and self.config.ffmpeg_path.exists():
                return self._load_with_ffmpeg(file_path)
            raise RuntimeError(self._unsupported_format_message(file_path))

    def waveform_points(self, file_path: Path, target_points: int) -> np.ndarray:
        samples, _ = self.load_audio(file_path)
        mono = self._to_mono(samples)
        if mono.size == 0 or target_points <= 0:
            return np.array([], dtype=np.float32)
        if len(mono) <= target_points:
            return mono
        bucket_size = max(1, len(mono) // target_points)
        trimmed_len = (len(mono) // bucket_size) * bucket_size
        mono = mono[:trimmed_len]
        buckets = mono.reshape(-1, bucket_size)
        peaks = np.max(np.abs(buckets), axis=1)
        return peaks

    def resample(self, samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
        if samples.size == 0:
            return np.array([], dtype=np.float32)
        if source_rate <= 0 or target_rate <= 0:
            raise RuntimeError("音频采样率无效，无法重采样。")
        if source_rate == target_rate:
            return samples.astype(np.float32, copy=False)
        duration = len(samples) / float(source_rate)
        target_length = max(1, int(round(duration * target_rate)))
        original_x = np.linspace(0, duration, num=len(samples), endpoint=False)
        target_x = np.linspace(0, duration, num=target_length, endpoint=False)
        return np.interp(target_x, original_x, samples).astype(np.float32)

    def ensure_preview_wav(self, file_path: Path) -> Path:
        if file_path.suffix.lower() == ".wav":
            return file_path
        preview_path = self.config.temp_dir / f"{self._safe_ascii_stem(file_path)}_preview.wav"
        if preview_path.exists() and preview_path.stat().st_mtime >= file_path.stat().st_mtime:
            return preview_path
        self.convert_to_standard(file_path, preview_path)
        return preview_path

    def copy_if_same(self, source_path: Path, target_path: Path) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target_path)

    def temp_wav_path(self, source_path: Path, tag: str) -> Path:
        safe_stem = self._safe_ascii_stem(source_path)
        return self.config.temp_dir / f"{safe_stem}_{tag}.wav"

    def _convert_with_ffmpeg(self, source_path: Path, output_path: Path) -> None:
        ffmpeg_input = self._prepare_external_tool_input(source_path)
        command = [
            str(self.config.ffmpeg_path),
            "-y",
            "-i",
            str(ffmpeg_input),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-c:a",
            "pcm_s16le",
            # 使用 soxr 重采样器提升下采样质量，降低“闷声”感。
            "-af",
            "aresample=resampler=soxr:precision=28",
            str(output_path),
        ]
        try:
            run_hidden(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or "").strip()
            if len(detail) > 280:
                detail = detail[:280] + "..."
            raise RuntimeError(f"FFmpeg 转换失败：{detail}") from exc

    def _inspect_with_ffprobe(self, file_path: Path) -> AudioMetadata:
        ffprobe_input = self._prepare_external_tool_input(file_path)
        command = [
            str(self.config.ffprobe_path),
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(ffprobe_input),
        ]
        result = run_hidden(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=True,
        )
        payload = json.loads(result.stdout or "{}")
        streams = payload.get("streams", [])
        audio_stream = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
        duration = float(audio_stream.get("duration") or payload.get("format", {}).get("duration") or 0.0)
        sample_rate = int(audio_stream.get("sample_rate") or 0)
        channels = int(audio_stream.get("channels") or 0)
        file_format = (payload.get("format", {}).get("format_name") or file_path.suffix.replace(".", "")).upper()
        return AudioMetadata(duration_seconds=duration, sample_rate=sample_rate, channels=channels, file_format=file_format)

    def _load_with_ffmpeg(self, file_path: Path) -> tuple[np.ndarray, int]:
        ffmpeg_input = self._prepare_external_tool_input(file_path)
        safe_stem = self._safe_ascii_stem(file_path)
        temp_path = self.config.temp_dir / f"{safe_stem}_{uuid4().hex[:8]}_decoded.wav"
        command = [
            str(self.config.ffmpeg_path),
            "-y",
            "-i",
            str(ffmpeg_input),
            "-vn",
            "-acodec",
            "pcm_s16le",
            str(temp_path),
        ]
        try:
            run_hidden(command, capture_output=True, check=True)
            samples, sample_rate = sf.read(str(temp_path), dtype="float32", always_2d=True)
            return samples, int(sample_rate)
        finally:
            self._cleanup_temp_file(temp_path)

    def _inspect_by_decoding(self, file_path: Path) -> AudioMetadata:
        samples, sample_rate = self._load_with_ffmpeg(file_path)
        mono = self._to_mono(samples)
        duration_seconds = len(mono) / float(sample_rate) if sample_rate else 0.0
        channels = samples.shape[1] if samples.ndim > 1 else 1
        return AudioMetadata(
            duration_seconds=duration_seconds,
            sample_rate=sample_rate,
            channels=channels,
            file_format=file_path.suffix.replace(".", "").upper(),
        )

    def _build_gain_filter(
        self,
        *,
        mode: str,
        gain_db: float,
        loudness_preset: str,
        dynamic_intensity: str,
        preserve_dynamics: bool,
    ) -> str:
        normalized_mode = (mode or "loudnorm").strip().lower()
        if normalized_mode == "fixed":
            db = max(-12.0, min(24.0, float(gain_db)))
            return f"volume={db:.2f}dB,alimiter=limit=0.97"

        if normalized_mode == "loudnorm":
            presets = {
                "recommended": "I=-16:TP=-1.5:LRA=11",
                "louder": "I=-14:TP=-1.5:LRA=9",
                "conservative": "I=-18:TP=-2.0:LRA=12",
            }
            preset = presets.get((loudness_preset or "recommended").strip().lower(), presets["recommended"])
            return f"loudnorm={preset}:linear=true"

        if normalized_mode == "dynaudnorm":
            strength_map = {
                "low": {"g": 7, "m": 6.0, "s": 8},
                "medium": {"g": 13, "m": 10.0, "s": 10},
                "high": {"g": 20, "m": 15.0, "s": 12},
            }
            params = strength_map.get((dynamic_intensity or "medium").strip().lower(), strength_map["medium"])
            coupling = 1 if preserve_dynamics else 0
            peak = 0.92 if preserve_dynamics else 0.97
            return (
                "dynaudnorm="
                f"f=250:g={params['g']}:m={params['m']}:s={params['s']}:"
                f"p={peak}:n=1:c={coupling}"
            )

        raise RuntimeError(f"不支持的音量增幅模式：{mode}")

    def _unsupported_format_message(self, file_path: Path) -> str:
        suffix = file_path.suffix.lower()
        if suffix in {".m4a", ".aac", ".wma", ".mp3", ".ogg"}:
            return (
                f"无法读取 {file_path.name}，当前环境缺少 FFmpeg 解码支持。"
                " 请安装 ffmpeg/ffprobe 并加入 PATH，或将 ffmpeg.exe 与 ffprobe.exe 放到 tools/ffmpeg/ 目录。"
            )
        return f"无法读取音频文件：{file_path}"

    @staticmethod
    def normalize_trim_detection_mode(raw_mode: object) -> str:
        value = str(raw_mode or "").strip().lower()
        if value in {"sound", "voice", "energy"}:
            return "sound"
        if value in {"speech", "human", "vad"}:
            return "speech"
        return "sound"

    @staticmethod
    def normalize_trim_model_precision(raw_precision: object) -> str:
        value = str(raw_precision or "").strip().lower()
        if value in {"high", "speech", "human", "vad"}:
            return "high"
        return "normal"

    def _speech_based_region_with_fsmn_vad_legacy(
        self,
        samples: np.ndarray,
        sample_rate: int,
    ) -> tuple[int, int]:
        if len(samples) == 0 or sample_rate <= 0:
            return 0, 0

        duration_ms = int(len(samples) / sample_rate * 1000)
        model = self._get_funasr_vad_model()
        if model is None:
            reason = self._fsmn_vad_init_error or "未知错误"
            raise RuntimeError(f"FSMN VAD 模型初始化失败：{reason}")

        try:
            # FSMN VAD 模型为 8k，统一按 8k 单声道波形输入，避免额外依赖 ffmpeg 解码。
            infer_samples = samples.astype(np.float32, copy=False)
            if sample_rate != 8000:
                infer_samples = self.resample(infer_samples, sample_rate, 8000)

            with self._fsmn_vad_lock:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    result = model.generate(input=infer_samples, fs=8000, disable_pbar=True)
            segments = self._parse_funasr_vad_segments(result, duration_ms)
            segments = self._postprocess_funasr_vad_segments(segments)
            if not segments:
                return 0, 0

            start_ms = max(0, min(start for start, _ in segments) - self.config.trim_lead_ms)
            end_ms = min(duration_ms, max(end for _, end in segments) + self.config.trim_tail_ms)
            return start_ms, end_ms
        except Exception as exc:
            raise RuntimeError(f"FSMN VAD 推理失败：{exc}") from exc

    def _get_funasr_vad_model(self):
        self._prepare_funasr_runtime_env()
        if self._fsmn_vad_model is not None:
            return self._fsmn_vad_model
        if self._fsmn_vad_init_error is not None:
            return None

        with self._fsmn_vad_lock:
            if self._fsmn_vad_model is not None:
                return self._fsmn_vad_model
            if self._fsmn_vad_init_error is not None:
                return None
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    from funasr import AutoModel
            except Exception as exc:
                self._fsmn_vad_init_error = str(exc)
                return None

            try:
                model_source = Path(self._resolve_funasr_vad_model_source()).resolve()
                config_path = model_source / "config.yaml"
                if not config_path.exists():
                    raise RuntimeError(f"FSMN VAD 模型缺少 config.yaml：{model_source}")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self._fsmn_vad_model = AutoModel(
                        model=FUNASR_FSMN_VAD_MODEL_ID,
                        model_path=str(model_source),
                        config=str(config_path),
                        disable_update=True,
                        disable_pbar=True,
                        decibel_thres=FUNASR_FSMN_VAD_DECIBEL_THRES,
                    )
                return self._fsmn_vad_model
            except Exception as exc:
                self._fsmn_vad_init_error = str(exc)
                self._fsmn_vad_model = None
                return None

    def _resolve_funasr_vad_model_source(self) -> str:
        return self._ensure_funasr_vad_model_source()

    def _ensure_funasr_vad_model_source(self) -> str:
        local_model_dir = self.config.fsmn_vad_model_dir
        if self._is_funasr_model_dir_ready(local_model_dir):
            return str(local_model_dir)

        candidates = [
            self.config.project_root / "models" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
            self.config.project_root / "models" / "damo" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
            self.config.project_root / "models" / "funasr" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
            self.config.project_root / "models" / "damo___speech_fsmn_vad_zh-cn-8k-common-onnx",
        ]
        for candidate in candidates:
            if self._is_funasr_model_dir_ready(candidate):
                self.config.fsmn_vad_model_dir = candidate
                return str(candidate)

        target_dir = candidates[0]
        cache_dir = self.config.project_root / "models" / ".modelscope_cache"
        target_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            from modelscope import snapshot_download
        except Exception as exc:
            raise RuntimeError("未安装 ModelScope，无法自动下载 FSMN VAD 模型。") from exc

        try:
            downloaded_dir = snapshot_download(
                model_id=FUNASR_FSMN_VAD_MODEL_ID,
                local_dir=str(target_dir),
                cache_dir=str(cache_dir),
                local_files_only=False,
            )
        except Exception as exc:
            raise RuntimeError(f"自动下载 FSMN VAD 模型失败：{exc}") from exc

        resolved_dir = Path(downloaded_dir).resolve()
        if not self._is_funasr_model_dir_ready(resolved_dir):
            raise RuntimeError("FSMN VAD 模型下载不完整，请删除后重试。")
        self.config.fsmn_vad_model_dir = resolved_dir
        return str(resolved_dir)

    def _is_funasr_model_dir_ready(self, model_dir: Optional[Path]) -> bool:
        if model_dir is None:
            return False
        if not model_dir.exists() or not model_dir.is_dir():
            return False
        return any(model_dir.rglob("*.onnx"))

    def _get_sensevoice_model(self):
        self._prepare_funasr_runtime_env()
        if self._sensevoice_model is not None:
            return self._sensevoice_model
        if self._sensevoice_init_error is not None:
            return None

        with self._sensevoice_lock:
            if self._sensevoice_model is not None:
                return self._sensevoice_model
            if self._sensevoice_init_error is not None:
                return None
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    from funasr import AutoModel
            except Exception as exc:
                self._sensevoice_init_error = str(exc)
                return None

            try:
                model_source = Path(self._resolve_sensevoice_model_source()).resolve()
                kwargs = {
                    "model": FUNASR_SENSEVOICE_MODEL_ID,
                    "model_path": str(model_source),
                    "disable_update": True,
                    "disable_pbar": True,
                }
                config_path = model_source / "config.yaml"
                if config_path.exists():
                    kwargs["config"] = str(config_path)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self._sensevoice_model = AutoModel(**kwargs)
                return self._sensevoice_model
            except Exception as exc:
                self._sensevoice_init_error = str(exc)
                self._sensevoice_model = None
                return None

    def _resolve_sensevoice_model_source(self) -> str:
        return self._ensure_sensevoice_model_source()

    def _ensure_sensevoice_model_source(self) -> str:
        local_model_dir = self.config.sensevoice_model_dir
        if self._is_sensevoice_model_dir_ready(local_model_dir):
            return str(local_model_dir)

        candidates = [
            self.config.project_root / "models" / "SenseVoiceSmall",
            self.config.project_root / "models" / "SenseVoice-Small",
            self.config.project_root / "models" / "iic" / "SenseVoiceSmall",
            self.config.project_root / "models" / "funasr" / "SenseVoiceSmall",
            self.config.project_root / "models" / "iic___SenseVoiceSmall",
        ]
        for candidate in candidates:
            if self._is_sensevoice_model_dir_ready(candidate):
                self.config.sensevoice_model_dir = candidate
                return str(candidate)

        target_dir = candidates[0]
        cache_dir = self.config.project_root / "models" / ".modelscope_cache"
        target_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            from modelscope import snapshot_download
        except Exception as exc:
            raise RuntimeError("未安装 ModelScope，无法自动下载 SenseVoice 模型。") from exc

        try:
            downloaded_dir = snapshot_download(
                model_id=FUNASR_SENSEVOICE_MODEL_ID,
                local_dir=str(target_dir),
                cache_dir=str(cache_dir),
                local_files_only=False,
            )
        except Exception as exc:
            raise RuntimeError(f"自动下载 SenseVoice 模型失败：{exc}") from exc

        resolved_dir = Path(downloaded_dir).resolve()
        if not self._is_sensevoice_model_dir_ready(resolved_dir):
            raise RuntimeError("SenseVoice 模型下载不完整，请删除后重试。")
        self.config.sensevoice_model_dir = resolved_dir
        return str(resolved_dir)

    def _is_sensevoice_model_dir_ready(self, model_dir: Optional[Path]) -> bool:
        if model_dir is None:
            return False
        if not model_dir.exists() or not model_dir.is_dir():
            return False
        has_infer_config = (model_dir / "config.yaml").exists()
        has_weight = (
            any(model_dir.rglob("*.pt"))
            or any(model_dir.rglob("*.bin"))
            or any(model_dir.rglob("*.onnx"))
        )
        return has_infer_config or has_weight

    def _parse_funasr_vad_segments(
        self,
        result: object,
        duration_ms: int,
    ) -> list[tuple[int, int]]:
        duration_ms = max(0, int(duration_ms))
        items: list[object]
        if isinstance(result, dict):
            items = [result]
        elif isinstance(result, list):
            items = result
        else:
            return []

        segments: list[tuple[int, int]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            value = item.get("value")
            if not isinstance(value, list):
                continue
            for segment in value:
                if not isinstance(segment, (list, tuple)) or len(segment) < 2:
                    continue
                try:
                    start_ms = int(float(segment[0]))
                    end_ms = int(float(segment[1]))
                except (TypeError, ValueError):
                    continue
                start_ms = max(0, min(start_ms, duration_ms))
                end_ms = max(0, min(end_ms, duration_ms))
                if end_ms > start_ms:
                    segments.append((start_ms, end_ms))
        segments.sort(key=lambda item: (item[0], item[1]))
        return segments

    def _postprocess_funasr_vad_segments(
        self,
        segments: list[tuple[int, int]],
        *,
        min_span_ms: Optional[int] = None,
    ) -> list[tuple[int, int]]:
        if not segments:
            return []
        merge_gap_ms = max(0, int(self.config.vad_merge_gap_ms))
        min_span_ms = max(1, int(min_span_ms if min_span_ms is not None else self.config.vad_min_speech_ms))

        merged: list[tuple[int, int]] = []
        current_start, current_end = segments[0]
        for start_ms, end_ms in segments[1:]:
            if start_ms - current_end <= merge_gap_ms:
                current_end = max(current_end, end_ms)
                continue
            merged.append((current_start, current_end))
            current_start, current_end = start_ms, end_ms
        merged.append((current_start, current_end))

        return [segment for segment in merged if segment[1] - segment[0] >= min_span_ms]

    def _filter_segments_with_sensevoice(
        self,
        segments: list[tuple[int, int]],
        infer_samples_8k: np.ndarray,
        source_samples: np.ndarray,
        source_sample_rate: int,
        frame_db: np.ndarray,
        sample_profile: Optional[TrimSampleProfile] = None,
    ) -> list[tuple[int, int, float]]:
        if not segments:
            return []
        model = self._get_sensevoice_model()
        if model is None:
            reason = self._sensevoice_init_error or "未知错误"
            raise RuntimeError(f"SenseVoice 模型初始化失败：{reason}")

        duration_ms = int(len(infer_samples_8k) / 8000 * 1000)
        source_duration_ms = int(len(source_samples) / source_sample_rate * 1000) if source_sample_rate > 0 else duration_ms
        timeline_scale = source_duration_ms / float(duration_ms) if duration_ms > 0 else 1.0
        noise_floor_db = float(np.percentile(frame_db, 20)) if frame_db.size else -80.0
        keep_segments: list[tuple[int, int, float]] = []
        context_ms = 80
        min_segment_ms = max(HIGH_PRECISION_MIN_SPEECH_MS, int(self.config.vad_min_speech_ms))
        for start_ms, end_ms in segments:
            segment_start_ms = max(0, int(start_ms) - context_ms)
            segment_end_ms = min(duration_ms, int(end_ms) + context_ms)
            if segment_end_ms <= segment_start_ms:
                continue
            if segment_end_ms - segment_start_ms < min_segment_ms:
                segment_end_ms = min(duration_ms, segment_start_ms + min_segment_ms)
                if segment_end_ms <= segment_start_ms:
                    continue
            start_idx = clamp_sample_index(
                len(infer_samples_8k),
                int(round(segment_start_ms * 8000 / 1000)),
            )
            end_idx = clamp_sample_index(
                len(infer_samples_8k),
                int(round(segment_end_ms * 8000 / 1000)),
            )
            if end_idx <= start_idx:
                continue
            segment_samples_8k = infer_samples_8k[start_idx:end_idx]
            segment_db = self._rms_db(segment_samples_8k)
            snr_db = segment_db - noise_floor_db
            sample_match = None
            if snr_db < HIGH_PRECISION_MIN_SNR_DB:
                if sample_profile and sample_profile.enabled:
                    sample_match = score_trim_sample_audio(segment_samples_8k, 8000, sample_profile)
                    low_volume_protected = (
                        snr_db >= 2.0
                        and sample_match["positive_similarity"] >= 0.45
                        and sample_match["sample_score"] > 0.15
                    )
                    if not low_volume_protected:
                        continue
                else:
                    continue

            source_start_ms = max(0, int(round(segment_start_ms * timeline_scale)))
            source_end_ms = min(source_duration_ms, int(round(segment_end_ms * timeline_scale)))
            source_start_idx = clamp_sample_index(
                len(source_samples),
                int(round(source_start_ms * source_sample_rate / 1000)),
            )
            source_end_idx = clamp_sample_index(
                len(source_samples),
                int(round(source_end_ms * source_sample_rate / 1000)),
            )
            if source_end_idx <= source_start_idx:
                continue
            segment_samples = source_samples[source_start_idx:source_end_idx]
            text = self._sensevoice_decode_text(model, segment_samples, source_sample_rate)
            segment_duration_ms = max(0, int(end_ms) - int(start_ms))
            chinese_count = self._chinese_character_count(text)
            base_score = self._speech_segment_score(chinese_count, snr_db, segment_duration_ms)
            if sample_profile and sample_profile.enabled:
                if sample_match is None:
                    sample_match = score_trim_sample_audio(segment_samples_8k, 8000, sample_profile)
                if (
                    sample_profile.negative_veto
                    and sample_match["negative_similarity"] - sample_match["positive_similarity"]
                    >= sample_profile.negative_veto_margin
                ):
                    continue
                base_score += sample_profile.sample_weight * sample_match["sample_score"]
            if chinese_count >= 2:
                keep_segments.append((start_ms, end_ms, float(base_score)))
                continue
            if (
                chinese_count == 1
                and segment_duration_ms <= SINGLE_CHAR_MAX_SEGMENT_MS
                and snr_db >= HIGH_PRECISION_STRICT_SNR_DB
                and self._has_strict_vad_confirmation(segment_samples_8k)
            ):
                keep_segments.append((start_ms, end_ms, float(base_score)))
        return keep_segments

    @staticmethod
    def _rms_db(samples: np.ndarray) -> float:
        if samples.size == 0:
            return -80.0
        values = samples.astype(np.float32, copy=False)
        rms = math.sqrt(float(np.mean(values * values)) + 1e-12)
        return 20.0 * math.log10(max(rms, 1e-8))

    @staticmethod
    def _speech_segment_score(chinese_count: int, snr_db: float, duration_ms: int) -> float:
        duration_score = min(3.0, max(0.0, duration_ms / 1000.0))
        return float(max(0, chinese_count) * 4.0 + max(0.0, snr_db) + duration_score)

    @staticmethod
    def _select_primary_speech_segments(
        scored_segments: list[tuple[int, int, float]]
    ) -> list[tuple[int, int]]:
        if not scored_segments:
            return []

        ordered = sorted(scored_segments, key=lambda item: (item[0], item[1]))
        max_score = max(score for _start, _end, score in ordered)
        strong_cutoff = max(12.0, max_score * 0.65)
        weak_cutoff = max(8.0, max_score * 0.45)
        strong_indices = [
            index
            for index, (_start, _end, score) in enumerate(ordered)
            if score >= strong_cutoff
        ]
        if not strong_indices:
            strong_indices = [max(range(len(ordered)), key=lambda index: ordered[index][2])]

        left = min(strong_indices)
        right = max(strong_indices)

        while left > 0:
            previous = ordered[left - 1]
            current = ordered[left]
            gap_ms = current[0] - previous[1]
            if gap_ms > HIGH_PRECISION_EDGE_GAP_MS or previous[2] < weak_cutoff:
                break
            left -= 1

        while right + 1 < len(ordered):
            current = ordered[right]
            following = ordered[right + 1]
            gap_ms = following[0] - current[1]
            if gap_ms > HIGH_PRECISION_EDGE_GAP_MS or following[2] < weak_cutoff:
                break
            right += 1

        return [(start, end) for start, end, _score in ordered[left : right + 1]]

    def _sensevoice_decode_text(
        self,
        model,
        samples: np.ndarray,
        sample_rate: int,
    ) -> str:
        infer_samples = samples.astype(np.float32, copy=False)
        if sample_rate != SENSEVOICE_SAMPLE_RATE:
            infer_samples = self.resample(infer_samples, sample_rate, SENSEVOICE_SAMPLE_RATE)
        if infer_samples.size == 0:
            return ""
        with self._sensevoice_lock:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    result = model.generate(
                        input=infer_samples,
                        fs=SENSEVOICE_SAMPLE_RATE,
                        language="zh",
                        use_itn=True,
                        disable_pbar=True,
                    )
                except TypeError:
                    result = model.generate(
                        input=infer_samples,
                        fs=SENSEVOICE_SAMPLE_RATE,
                        disable_pbar=True,
                    )
        return self._extract_funasr_text(result)

    @staticmethod
    def _extract_funasr_text(result: object) -> str:
        queue: list[object]
        if isinstance(result, list):
            queue = list(result)
        else:
            queue = [result]

        texts: list[str] = []
        while queue:
            item = queue.pop(0)
            if isinstance(item, dict):
                for key in ("text", "sentence", "preds", "value"):
                    if key in item:
                        queue.append(item[key])
                continue
            if isinstance(item, str):
                content = item.strip()
                if content:
                    texts.append(content)
                continue
            if isinstance(item, (list, tuple)):
                queue.extend(item)

        return " ".join(texts).strip()

    @staticmethod
    def _chinese_character_count(text: str) -> int:
        content = AudioService._normalize_sensevoice_text(text)
        if not content:
            return 0
        chinese_count = 0
        for char in content:
            code = ord(char)
            if 0x4E00 <= code <= 0x9FFF:
                chinese_count += 1
        return chinese_count

    def _has_strict_vad_confirmation(self, infer_samples_8k: np.ndarray) -> bool:
        vad_model = self._get_funasr_vad_model()
        if vad_model is None:
            return False
        strict_segments = self._run_fsmn_vad_segments_robust(vad_model, infer_samples_8k, -30.0)
        strict_segments = self._postprocess_funasr_vad_segments(
            strict_segments,
            min_span_ms=max(HIGH_PRECISION_MIN_SPEECH_MS, int(self.config.vad_min_speech_ms)),
        )
        if not strict_segments:
            return False
        minimum_span_ms = max(HIGH_PRECISION_MIN_SPEECH_MS, int(self.config.vad_min_speech_ms))
        return any(end_ms - start_ms >= minimum_span_ms for start_ms, end_ms in strict_segments)

    @staticmethod
    def _normalize_sensevoice_text(text: str) -> str:
        content = str(text or "").strip()
        if not content:
            return ""
        # 移除 SenseVoice 的控制标签，避免把 <|zh|><|Speech|> 判定为有效文本。
        content = re.sub(r"<\|[^|>]+\|>", "", content)
        content = re.sub(r"\s+", "", content)
        return content.strip()

    def _speech_based_region_with_fsmn_vad(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        sample_profile: Optional[TrimSampleProfile] = None,
    ) -> tuple[int, int]:
        if len(samples) == 0 or sample_rate <= 0:
            return 0, 0

        duration_ms = int(len(samples) / sample_rate * 1000)
        model = self._get_funasr_vad_model()
        if model is None:
            reason = self._fsmn_vad_init_error or "未知错误"
            raise RuntimeError(f"FSMN VAD 模型初始化失败：{reason}")

        try:
            source_samples = samples.astype(np.float32, copy=False)
            infer_samples = source_samples
            if sample_rate != 8000:
                infer_samples = self.resample(infer_samples, sample_rate, 8000)

            infer_duration_ms = int(len(infer_samples) / 8000 * 1000)
            frame_db, frame_size, hop_size = self._compute_short_time_db(infer_samples, 8000)
            auto_decibel_thres = self._estimate_speech_decibel_threshold(frame_db)
            segments = self._run_fsmn_vad_segments_robust(model, infer_samples, auto_decibel_thres)
            segments = self._postprocess_funasr_vad_segments(
                segments,
                min_span_ms=max(HIGH_PRECISION_MIN_SPEECH_MS, int(self.config.vad_min_speech_ms)),
            )
            scored_segments = self._filter_segments_with_sensevoice(
                segments,
                infer_samples,
                source_samples,
                sample_rate,
                frame_db,
                sample_profile=sample_profile,
            )
            selected_segments = self._select_primary_speech_segments(scored_segments)
            if not selected_segments:
                raise RuntimeError("未检测到有效中文人声片段。")

            raw_start_ms = min(start for start, _ in selected_segments)
            raw_end_ms = max(end for _, end in selected_segments)
            refined_start_ms, refined_end_ms = self._refine_speech_boundaries(
                infer_samples,
                8000,
                (raw_start_ms, raw_end_ms),
                frame_db,
                frame_size,
                hop_size,
            )
            if sample_profile and sample_profile.enabled:
                refined_start_ms, refined_end_ms = self._refine_speech_boundaries_with_trim_samples(
                    infer_samples,
                    8000,
                    (refined_start_ms, refined_end_ms),
                    sample_profile,
                )
            refined_start_ms = max(0, refined_start_ms - self.config.trim_lead_ms)
            refined_end_ms = min(infer_duration_ms, refined_end_ms + self.config.trim_tail_ms)
            if refined_end_ms <= refined_start_ms:
                raise RuntimeError("人声边界计算失败，未得到有效裁剪区间。")

            if infer_duration_ms <= 0:
                return 0, duration_ms
            timeline_scale = duration_ms / float(infer_duration_ms)
            start_ms = int(round(refined_start_ms * timeline_scale))
            end_ms = int(round(refined_end_ms * timeline_scale))
            start_ms = max(0, min(start_ms, duration_ms))
            end_ms = max(0, min(end_ms, duration_ms))
            return start_ms, end_ms
        except Exception as exc:
            raise RuntimeError(f"人声检测链路推理失败（SenseVoice + FSMN VAD）：{exc}") from exc

    @staticmethod
    def _compute_short_time_db(
        samples: np.ndarray,
        sample_rate: int,
    ) -> tuple[np.ndarray, int, int]:
        frame_size = max(1, int(sample_rate * 0.025))
        hop_size = max(1, int(sample_rate * 0.01))

        source = samples.astype(np.float32, copy=False)
        if source.size < frame_size:
            source = np.pad(source, (0, frame_size - source.size))

        frame_db: list[float] = []
        max_start = max(1, len(source) - frame_size + 1)
        for start in range(0, max_start, hop_size):
            frame = source[start : start + frame_size]
            if frame.size == 0:
                continue
            rms = math.sqrt(float(np.mean(frame * frame)) + 1e-12)
            frame_db.append(20.0 * math.log10(max(rms, 1e-8)))
        if not frame_db:
            frame_db = [-80.0]
        return np.asarray(frame_db, dtype=np.float32), frame_size, hop_size

    @staticmethod
    def _estimate_speech_decibel_threshold(frame_db: np.ndarray) -> float:
        if frame_db.size == 0:
            return FUNASR_FSMN_VAD_DECIBEL_THRES

        noise_floor = float(np.percentile(frame_db, 20))
        speech_peak = float(np.percentile(frame_db, 95))
        dynamic_range = max(0.0, speech_peak - noise_floor)

        threshold = noise_floor + dynamic_range * 0.62
        threshold = max(threshold, noise_floor + 8.0)
        threshold = min(threshold, noise_floor + 22.0)
        return float(np.clip(threshold, -32.0, -29.0))

    def _run_fsmn_vad_segments_robust(
        self,
        model,
        infer_samples: np.ndarray,
        initial_threshold: float,
    ) -> list[tuple[int, int]]:
        duration_ms = int(len(infer_samples) / 8000 * 1000)
        if duration_ms <= 0:
            return []

        all_segments: list[tuple[int, int]] = []
        chunk_ms = max(VAD_MIN_CHUNK_MS, int(VAD_CHUNK_MS))
        overlap_ms = max(0, min(int(VAD_CHUNK_OVERLAP_MS), chunk_ms // 4))
        step_ms = max(VAD_MIN_CHUNK_MS, chunk_ms - overlap_ms)

        start_ms = 0
        while start_ms < duration_ms:
            end_ms = min(duration_ms, start_ms + chunk_ms)
            start_idx = int(round(start_ms * 8000 / 1000))
            end_idx = int(round(end_ms * 8000 / 1000))
            window = infer_samples[start_idx:end_idx]
            if window.size < 160:
                break
            window_segments = self._run_fsmn_vad_window_robust(
                model=model,
                window_samples=window,
                window_offset_ms=start_ms,
                initial_threshold=initial_threshold,
            )
            all_segments.extend(window_segments)
            if end_ms >= duration_ms:
                break
            start_ms += step_ms

        all_segments.sort(key=lambda item: (item[0], item[1]))
        return all_segments

    def _run_fsmn_vad_window_robust(
        self,
        *,
        model,
        window_samples: np.ndarray,
        window_offset_ms: int,
        initial_threshold: float,
    ) -> list[tuple[int, int]]:
        window_duration_ms = int(len(window_samples) / 8000 * 1000)
        if window_duration_ms <= 0:
            return []

        try:
            result = self._run_fsmn_vad_with_retry_thresholds(model, window_samples, initial_threshold)
            local_segments = self._parse_funasr_vad_segments(result, window_duration_ms)
            return [
                (window_offset_ms + start_ms, window_offset_ms + end_ms)
                for start_ms, end_ms in local_segments
                if end_ms > start_ms
            ]
        except Exception:
            if window_duration_ms <= VAD_MIN_CHUNK_MS:
                return []

        # 对异常窗口递归二分，规避 FunASR 在特定窗口长度/内容下的内部越界问题。
        split_ms = max(VAD_MIN_CHUNK_MS, window_duration_ms // 2)
        split_idx = int(round(split_ms * 8000 / 1000))
        left = window_samples[:split_idx]
        right = window_samples[split_idx:]
        segments: list[tuple[int, int]] = []
        if left.size >= 160:
            segments.extend(
                self._run_fsmn_vad_window_robust(
                    model=model,
                    window_samples=left,
                    window_offset_ms=window_offset_ms,
                    initial_threshold=initial_threshold,
                )
            )
        if right.size >= 160:
            segments.extend(
                self._run_fsmn_vad_window_robust(
                    model=model,
                    window_samples=right,
                    window_offset_ms=window_offset_ms + split_ms,
                    initial_threshold=initial_threshold,
                )
            )
        return segments

    def _run_fsmn_vad_with_retry_thresholds(
        self,
        model,
        samples: np.ndarray,
        initial_threshold: float,
    ) -> object:
        candidates = [float(initial_threshold), -30.0, -28.0, -25.0, -22.0, -20.0]
        thresholds: list[float] = []
        for value in candidates:
            normalized = round(float(np.clip(value, -45.0, -15.0)), 2)
            if normalized not in thresholds:
                thresholds.append(normalized)

        last_exc: Optional[Exception] = None
        for threshold in thresholds:
            try:
                return self._run_fsmn_vad_with_threshold(model, samples, threshold)
            except Exception as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("FSMN VAD 推理失败：阈值重试未执行。")

    def _run_fsmn_vad_with_threshold(
        self,
        model,
        samples: np.ndarray,
        decibel_thres: float,
    ) -> object:
        with self._fsmn_vad_lock:
            vad_opts = None
            previous_threshold = None
            model_impl = getattr(model, "model", None)
            if model_impl is not None:
                vad_opts = getattr(model_impl, "vad_opts", None)
            if vad_opts is not None and hasattr(vad_opts, "decibel_thres"):
                previous_threshold = float(vad_opts.decibel_thres)
                vad_opts.decibel_thres = float(decibel_thres)
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    return model.generate(input=samples, fs=8000, disable_pbar=True)
            finally:
                if vad_opts is not None and previous_threshold is not None:
                    vad_opts.decibel_thres = previous_threshold

    def _refine_speech_boundaries(
        self,
        samples: np.ndarray,
        sample_rate: int,
        region: tuple[int, int],
        frame_db: np.ndarray,
        frame_size: int,
        hop_size: int,
    ) -> tuple[int, int]:
        start_ms, end_ms = region
        if sample_rate <= 0 or len(samples) == 0 or frame_db.size == 0:
            return region
        if end_ms <= start_ms:
            return region

        frame_count = int(frame_db.size)
        duration_ms = int(len(samples) / sample_rate * 1000)
        hop_ms = (hop_size / float(sample_rate)) * 1000.0
        if frame_count <= 1 or hop_ms <= 0:
            return region

        def ms_to_frame(ms: int) -> int:
            index = int(round(ms / max(hop_ms, 1e-6)))
            return max(0, min(frame_count - 1, index))

        start_frame = ms_to_frame(start_ms)
        end_frame = ms_to_frame(end_ms)
        if end_frame <= start_frame:
            end_frame = min(frame_count - 1, start_frame + 1)

        refine_window_ms = max(120, int(self.config.vad_refine_window_ms))
        refine_window_frames = max(1, int(round(refine_window_ms / max(hop_ms, 1e-6))))
        min_run_frames = max(2, int(round(40.0 / max(hop_ms, 1e-6))))

        speech_lo = max(0, start_frame)
        speech_hi = min(frame_count, end_frame + 1)
        speech_slice = frame_db[speech_lo:speech_hi] if speech_hi > speech_lo else frame_db
        noise_floor = float(np.percentile(frame_db, 20))
        speech_core = float(np.percentile(speech_slice, 65))
        active_db = max(noise_floor + 5.0, speech_core - 10.0)
        active_db = float(np.clip(active_db, -45.0, -20.0))

        active = frame_db >= active_db
        if active.size >= 3:
            bridge = (~active) & np.roll(active, 1) & np.roll(active, -1)
            bridge[0] = False
            bridge[-1] = False
            active = active | bridge

        def run_active(start_index: int) -> bool:
            window = active[start_index : start_index + min_run_frames]
            if window.size < min_run_frames:
                return False
            return int(np.count_nonzero(window)) >= (min_run_frames - 1)

        def find_first_run(window_start: int, window_end: int) -> Optional[int]:
            if window_end - window_start + 1 < min_run_frames:
                return None
            last_start = window_end - min_run_frames + 1
            for index in range(window_start, last_start + 1):
                if run_active(index):
                    return index
            return None

        def find_last_run(window_start: int, window_end: int) -> Optional[int]:
            if window_end - window_start + 1 < min_run_frames:
                return None
            last_start = window_end - min_run_frames + 1
            for index in range(last_start, window_start - 1, -1):
                if run_active(index):
                    return index + min_run_frames - 1
            return None

        start_window_lo = max(0, start_frame - refine_window_frames)
        start_window_hi = min(frame_count - 1, start_frame + refine_window_frames)
        end_window_lo = max(0, end_frame - refine_window_frames)
        end_window_hi = min(frame_count - 1, end_frame + refine_window_frames)

        refined_start_frame = find_first_run(start_window_lo, start_window_hi)
        refined_end_frame = find_last_run(end_window_lo, end_window_hi)

        if refined_start_frame is None:
            refined_start_ms = int(start_ms)
        else:
            refined_start_ms = int(round((refined_start_frame * hop_size) / sample_rate * 1000))

        if refined_end_frame is None:
            refined_end_ms = int(end_ms)
        else:
            refined_end_ms = int(round(((refined_end_frame * hop_size) + frame_size) / sample_rate * 1000))

        refined_start_ms = max(0, min(refined_start_ms, duration_ms))
        refined_end_ms = max(0, min(refined_end_ms, duration_ms))
        if refined_end_ms <= refined_start_ms:
            return region

        minimum_span = max(30, int(self.config.vad_min_speech_ms))
        if refined_end_ms - refined_start_ms < minimum_span:
            return region
        return refined_start_ms, refined_end_ms

    def _refine_speech_boundaries_with_trim_samples(
        self,
        samples: np.ndarray,
        sample_rate: int,
        region: tuple[int, int],
        sample_profile: TrimSampleProfile,
    ) -> tuple[int, int]:
        start_ms, end_ms = int(region[0]), int(region[1])
        if (
            not sample_profile.enabled
            or sample_rate <= 0
            or samples.size == 0
            or end_ms <= start_ms
        ):
            return region

        duration_ms = int(len(samples) / sample_rate * 1000)
        start_ms = max(0, min(start_ms, duration_ms))
        end_ms = max(0, min(end_ms, duration_ms))
        span_ms = end_ms - start_ms
        if span_ms < 500:
            return region

        window_ms = min(300, max(160, span_ms // 3))
        hop_ms = 80
        if span_ms <= window_ms:
            return region

        window_starts = list(range(start_ms, max(start_ms, end_ms - window_ms) + 1, hop_ms))
        final_start = end_ms - window_ms
        if not window_starts or window_starts[-1] != final_start:
            window_starts.append(final_start)

        margin = max(0.05, float(sample_profile.negative_veto_margin))
        negative_like: list[bool] = []
        for window_start_ms in window_starts:
            window_end_ms = min(end_ms, window_start_ms + window_ms)
            start_idx = clamp_sample_index(len(samples), int(round(window_start_ms * sample_rate / 1000)))
            end_idx = clamp_sample_index(len(samples), int(round(window_end_ms * sample_rate / 1000)))
            if end_idx <= start_idx:
                negative_like.append(False)
                continue
            match = score_trim_sample_audio(samples[start_idx:end_idx], sample_rate, sample_profile)
            negative_like.append(
                (match["negative_similarity"] - match["positive_similarity"]) >= margin
            )

        left = 0
        while left < len(negative_like) and negative_like[left]:
            left += 1
        right = len(negative_like) - 1
        while right >= left and negative_like[right]:
            right -= 1

        if left > right:
            return region

        refined_start_ms = max(start_ms, int(window_starts[left]))
        refined_end_ms = min(end_ms, int(window_starts[right] + window_ms))
        minimum_span = max(300, int(self.config.vad_min_speech_ms))
        if refined_end_ms - refined_start_ms < minimum_span:
            return region
        return refined_start_ms, refined_end_ms

    def _energy_based_region(self, samples: np.ndarray, sample_rate: int) -> tuple[int, int]:
        if len(samples) == 0 or sample_rate <= 0:
            return 0, 0

        frame_size = max(1, int(sample_rate * 0.03))
        hop = max(1, int(sample_rate * 0.01))
        energies: list[float] = []
        for start in range(0, max(1, len(samples) - frame_size + 1), hop):
            frame = samples[start : start + frame_size]
            if len(frame) == 0:
                continue
            energies.append(float(np.mean(frame * frame)))

        duration_ms = int(len(samples) / sample_rate * 1000)
        if not energies:
            return 0, duration_ms

        energy_array = np.asarray(energies, dtype=np.float32)
        base_threshold = max(
            1e-6,
            float(np.percentile(energy_array, 20)) * 2.2,
            float(np.mean(energy_array)) * 0.45,
        )
        active_frames = [index for index, value in enumerate(energies) if value >= base_threshold]
        if not active_frames:
            return 0, duration_ms

        start_ms = max(0, int(active_frames[0] * hop / sample_rate * 1000) - self.config.trim_lead_ms)
        end_ms = int((active_frames[-1] * hop + frame_size) / sample_rate * 1000) + self.config.trim_tail_ms
        return start_ms, min(end_ms, duration_ms)

    def _refine_region_with_energy(
        self,
        samples: np.ndarray,
        sample_rate: int,
        region: tuple[int, int],
    ) -> tuple[int, int]:
        start_ms, end_ms = region
        if len(samples) == 0 or sample_rate <= 0:
            return region

        frame_ms = 10
        frame_size = max(1, int(sample_rate * frame_ms / 1000))
        refine_window = max(frame_size, int(sample_rate * self.config.vad_refine_window_ms / 1000))
        abs_samples = np.abs(samples.astype(np.float32, copy=False))

        rough_start = max(0, int(start_ms * sample_rate / 1000))
        rough_end = min(len(samples), int(end_ms * sample_rate / 1000))
        if rough_end <= rough_start:
            return region

        def find_first_active(sample_from: int, sample_to: int) -> Optional[int]:
            segment = abs_samples[sample_from:sample_to]
            if len(segment) == 0:
                return None
            energies = []
            for pos in range(0, max(1, len(segment) - frame_size + 1), frame_size):
                frame = segment[pos:pos + frame_size]
                if len(frame) == 0:
                    continue
                energies.append(float(np.mean(frame * frame)))
            if not energies:
                return None
            threshold = max(1e-6, float(np.percentile(np.asarray(energies), 35)) * 1.4)
            for pos in range(0, max(1, len(segment) - frame_size + 1), frame_size):
                frame = segment[pos:pos + frame_size]
                if len(frame) and float(np.mean(frame * frame)) >= threshold:
                    return sample_from + pos
            return None

        def find_last_active(sample_from: int, sample_to: int) -> Optional[int]:
            segment = abs_samples[sample_from:sample_to]
            if len(segment) == 0:
                return None
            energies = []
            for pos in range(0, max(1, len(segment) - frame_size + 1), frame_size):
                frame = segment[pos:pos + frame_size]
                if len(frame) == 0:
                    continue
                energies.append(float(np.mean(frame * frame)))
            if not energies:
                return None
            threshold = max(1e-6, float(np.percentile(np.asarray(energies), 35)) * 1.4)
            last_index = None
            for pos in range(0, max(1, len(segment) - frame_size + 1), frame_size):
                frame = segment[pos:pos + frame_size]
                if len(frame) and float(np.mean(frame * frame)) >= threshold:
                    last_index = sample_from + pos + len(frame)
            return last_index

        start_search_from = max(0, rough_start - refine_window)
        start_search_to = min(len(samples), rough_start + refine_window)
        end_search_from = max(0, rough_end - refine_window)
        end_search_to = min(len(samples), rough_end + refine_window)

        refined_start = find_first_active(start_search_from, start_search_to)
        refined_end = find_last_active(end_search_from, end_search_to)

        final_start = int((refined_start or rough_start) / sample_rate * 1000)
        final_end = int((refined_end or rough_end) / sample_rate * 1000)
        final_start = max(0, final_start - self.config.trim_lead_ms)
        final_end = min(int(len(samples) / sample_rate * 1000), final_end + self.config.trim_tail_ms)
        if final_end - final_start < self.config.vad_min_speech_ms:
            return region
        return final_start, final_end

    def _smart_noise_frame_masks(
        self,
        samples: np.ndarray,
        sample_rate: int,
        frame_count: int,
        fft_size: int,
        hop_size: int,
        sample_profile: Optional[TrimSampleProfile],
    ) -> tuple[np.ndarray, np.ndarray]:
        if frame_count <= 0:
            return np.zeros(0, dtype=bool), np.zeros(0, dtype=bool)

        frame_db = np.empty(frame_count, dtype=np.float32)
        for frame_index in range(frame_count):
            start = frame_index * hop_size
            end = min(len(samples), start + fft_size)
            frame = samples[start:end]
            frame_db[frame_index] = self._rms_db(frame) if frame.size else -80.0

        low_cutoff = float(np.percentile(frame_db, 30)) + 2.0
        speech_cutoff = float(np.percentile(frame_db, 62))
        noise_frames = frame_db <= low_cutoff
        protected_frames = frame_db >= speech_cutoff

        if sample_profile and sample_profile.enabled:
            positive_like, negative_like = self._sample_guided_noise_masks(
                samples,
                sample_rate,
                frame_count,
                fft_size,
                hop_size,
                sample_profile,
            )
            protected_frames = protected_frames | positive_like
            noise_frames = ((noise_frames | negative_like) & ~positive_like)

        minimum_noise_frames = max(3, int(math.ceil(frame_count * 0.04)))
        if int(np.count_nonzero(noise_frames)) < minimum_noise_frames:
            available_indices = np.flatnonzero(~protected_frames)
            if available_indices.size == 0:
                available_indices = np.arange(frame_count)
            order = available_indices[np.argsort(frame_db[available_indices])]
            selected = order[: max(minimum_noise_frames, int(math.ceil(frame_count * 0.12)))]
            noise_frames = np.zeros(frame_count, dtype=bool)
            noise_frames[selected] = True

        if int(np.count_nonzero(noise_frames)) > int(frame_count * 0.72):
            order = np.argsort(frame_db)
            keep_count = max(minimum_noise_frames, int(math.ceil(frame_count * 0.45)))
            limited = np.zeros(frame_count, dtype=bool)
            limited[order[:keep_count]] = True
            noise_frames = limited & ~protected_frames
            if int(np.count_nonzero(noise_frames)) < minimum_noise_frames:
                noise_frames = limited

        return noise_frames.astype(bool), protected_frames.astype(bool)

    def _sample_guided_noise_masks(
        self,
        samples: np.ndarray,
        sample_rate: int,
        frame_count: int,
        fft_size: int,
        hop_size: int,
        sample_profile: TrimSampleProfile,
    ) -> tuple[np.ndarray, np.ndarray]:
        positive_like = np.zeros(frame_count, dtype=bool)
        negative_like = np.zeros(frame_count, dtype=bool)
        if frame_count <= 0 or sample_rate <= 0 or samples.size == 0:
            return positive_like, negative_like

        window_size = max(160, int(round(sample_rate * 0.24)))
        step_frames = max(1, int(round((sample_rate * 0.08) / max(1, hop_size))))
        negative_margin = max(0.10, min(0.22, float(sample_profile.negative_veto_margin) * 0.60))
        positive_margin = 0.16

        for frame_index in range(0, frame_count, step_frames):
            center = (frame_index * hop_size) + (fft_size // 2)
            start = clamp_sample_index(len(samples), center - window_size // 2)
            end = clamp_sample_index(len(samples), start + window_size)
            if end <= start:
                continue
            match = score_trim_sample_audio(samples[start:end], sample_rate, sample_profile)
            sample_score = float(match["sample_score"])
            positive_similarity = float(match["positive_similarity"])
            negative_similarity = float(match["negative_similarity"])
            fill_end = min(frame_count, frame_index + step_frames)
            if sample_score >= positive_margin and positive_similarity >= 0.24:
                positive_like[frame_index:fill_end] = True
            if (negative_similarity - positive_similarity) >= negative_margin:
                negative_like[frame_index:fill_end] = True

        return positive_like, negative_like & ~positive_like

    @staticmethod
    def _noise_analysis_params(sample_rate: int) -> tuple[int, int]:
        fft_size = 512 if sample_rate <= 12000 else 1024
        hop_size = max(64, fft_size // 4)
        return fft_size, hop_size

    @staticmethod
    def _stft(samples: np.ndarray, fft_size: int, hop_size: int) -> np.ndarray:
        samples = np.asarray(samples, dtype=np.float32)
        if samples.size == 0:
            return np.empty((0, fft_size // 2 + 1), dtype=np.complex64)

        if samples.size < fft_size:
            samples = np.pad(samples, (0, fft_size - samples.size))
        remainder = (samples.size - fft_size) % hop_size
        if remainder:
            samples = np.pad(samples, (0, hop_size - remainder))

        window = np.hanning(fft_size).astype(np.float32)
        frame_count = 1 + (samples.size - fft_size) // hop_size
        frames = np.empty((frame_count, fft_size), dtype=np.float32)
        for index in range(frame_count):
            start = index * hop_size
            frames[index] = samples[start : start + fft_size] * window
        return np.fft.rfft(frames, n=fft_size, axis=1).astype(np.complex64)

    @staticmethod
    def _istft(spectrum: np.ndarray, fft_size: int, hop_size: int, expected_length: int) -> np.ndarray:
        if spectrum.size == 0:
            return np.array([], dtype=np.float32)

        window = np.hanning(fft_size).astype(np.float32)
        frame_count = int(spectrum.shape[0])
        output_length = fft_size + hop_size * max(0, frame_count - 1)
        output = np.zeros(output_length, dtype=np.float32)
        window_sum = np.zeros(output_length, dtype=np.float32)

        frames = np.fft.irfft(spectrum, n=fft_size, axis=1).astype(np.float32)
        for index in range(frame_count):
            start = index * hop_size
            frame = frames[index] * window
            output[start : start + fft_size] += frame
            window_sum[start : start + fft_size] += window * window

        valid = window_sum > 1e-6
        output[valid] /= window_sum[valid]
        return output[:expected_length]

    @staticmethod
    def _smooth_mask(mask: np.ndarray) -> np.ndarray:
        if mask.size == 0:
            return mask
        smoothed = AudioService._moving_average(mask, axis=0, window_size=3)
        smoothed = AudioService._moving_average(smoothed, axis=1, window_size=5)
        return np.clip(smoothed, 0.0, 1.0)

    @staticmethod
    def _moving_average(values: np.ndarray, *, axis: int, window_size: int) -> np.ndarray:
        if window_size <= 1:
            return values
        kernel = np.ones(window_size, dtype=np.float32) / float(window_size)
        return np.apply_along_axis(lambda row: np.convolve(row, kernel, mode="same"), axis, values)

    def _prepare_external_tool_input(self, file_path: Path) -> Path:
        path_string = str(file_path)
        if path_string.isascii():
            return file_path
        suffix = file_path.suffix.lower()
        safe_stem = self._safe_ascii_stem(file_path)
        safe_path = self.config.temp_dir / f"{safe_stem}{suffix}"
        if not safe_path.exists() or safe_path.stat().st_mtime < file_path.stat().st_mtime:
            shutil.copy2(file_path, safe_path)
        return safe_path

    @staticmethod
    def _safe_ascii_stem(file_path: Path) -> str:
        digest = hashlib.md5(str(file_path).encode("utf-8")).hexdigest()[:10]
        ascii_stem = "".join(ch for ch in file_path.stem if ch.isascii() and ch.isalnum())
        ascii_stem = ascii_stem[:24] or "audio"
        return f"{ascii_stem}_{digest}"

    @staticmethod
    def _cleanup_temp_file(file_path: Path) -> None:
        for _ in range(3):
            try:
                file_path.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.05)
        try:
            file_path.unlink(missing_ok=True)
        except PermissionError:
            # Windows 上偶发会短时间锁住解码临时文件，忽略即可。
            pass

    def _write_wav(
        self,
        output_path: Path,
        samples: np.ndarray,
        sample_rate: int,
        subtype: str = "PCM_16",
    ) -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if str(output_path).isascii():
            sf.write(str(output_path), samples, sample_rate, subtype=subtype)
            return

        temp_path = self.temp_wav_path(output_path, "write_tmp")
        try:
            sf.write(str(temp_path), samples, sample_rate, subtype=subtype)
            shutil.copyfile(temp_path, output_path)
        finally:
            self._cleanup_temp_file(temp_path)

    @staticmethod
    def _to_mono(samples: np.ndarray) -> np.ndarray:
        if samples.ndim == 1:
            return samples.astype(np.float32)
        if samples.shape[1] == 1:
            return samples[:, 0].astype(np.float32)
        return np.mean(samples, axis=1, dtype=np.float32)

    @staticmethod
    def format_duration(seconds: float) -> str:
        total_seconds = max(0, int(math.floor(seconds)))
        minutes, seconds = divmod(total_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"


def clamp_sample_index(length: int, index: int) -> int:
    return max(0, min(int(length), int(index)))
